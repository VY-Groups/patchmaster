"""Bounded vulnerability feed collection and transactional persistence."""
from __future__ import annotations

import asyncio
import json
import math
import os
import re
from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from models.db_models import VulnSource, Vulnerability, ExploitSignal

MAX_BYTES = 32 * 1024 * 1024
MAX_RECORDS = 10000
CVE_PATTERN = re.compile(r"CVE-\d{4}-\d{4,12}")


class FeedError(ValueError):
    """Upstream response or feed input cannot be trusted."""


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _date(value: str) -> datetime:
    if not isinstance(value, str):
        raise FeedError("Invalid feed timestamp")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return result.astimezone(timezone.utc).replace(tzinfo=None) if result.tzinfo else result
    except ValueError:
        raise FeedError("Invalid feed timestamp") from None


def _cve(value) -> str:
    if not isinstance(value, str) or not CVE_PATTERN.fullmatch(value):
        raise FeedError("Invalid CVE identifier")
    return value


def _probability(value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise FeedError("Invalid exploit likelihood")
    try:
        score = float(value)
    except ValueError:
        raise FeedError("Invalid exploit likelihood") from None
    if not math.isfinite(score) or not 0 <= score <= 1:
        raise FeedError("Invalid exploit likelihood")
    return score


async def _get_json(client: httpx.AsyncClient, url: str, *, params=None, headers=None) -> dict:
    async with client.stream("GET", url, params=params, headers=headers) as response:
        if response.status_code != 200:
            raise FeedError(f"Feed HTTP status {response.status_code}")
        body = bytearray()
        async for chunk in response.aiter_bytes():
            if len(body) + len(chunk) > MAX_BYTES:
                raise FeedError("Feed response exceeds size limit")
            body.extend(chunk)
    try:
        data = json.loads(body)
    except (ValueError, UnicodeError):
        raise FeedError("Invalid feed JSON") from None
    if not isinstance(data, dict):
        raise FeedError("Invalid feed document")
    return data


class VulnSourcePlugin(ABC):
    name: str = "base"

    @abstractmethod
    async def fetch(self, since: Optional[str] = None) -> list[dict]:
        ...

    @abstractmethod
    def normalize(self, raw: dict) -> dict:
        ...


class NVDSource(VulnSourcePlugin):
    name = "nvd"
    url = "https://services.nvd.nist.gov/rest/json/cves/2.0"

    async def fetch(self, since=None) -> list[dict]:
        end = utcnow()
        start = _date(since) if since else end - timedelta(days=2)
        if start >= end or end - start > timedelta(days=30):
            raise FeedError("NVD window must be between now and 30 days ago")
        key = os.environ.get("NVD_API_KEY")
        headers = {"apiKey": key} if key else {}
        rows: list[dict] = []
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=False, trust_env=False) as client:
            for page in range(10):
                data = await _get_json(client, self.url, headers=headers, params={
                    "resultsPerPage": 1000, "startIndex": len(rows),
                    "lastModStartDate": start.isoformat() + "Z",
                    "lastModEndDate": end.isoformat() + "Z",
                })
                batch, total = data.get("vulnerabilities"), data.get("totalResults")
                if (not isinstance(batch, list) or type(total) is not int
                        or total < 0 or total > MAX_RECORDS or len(batch) > 1000
                        or data.get("startIndex") != len(rows)):
                    raise FeedError("Invalid or oversized NVD page")
                rows.extend(batch)
                if len(rows) == total:
                    return rows
                if not batch or len(rows) > total:
                    raise FeedError("Incomplete NVD pagination")
                if page < 9:
                    await asyncio.sleep(0.7 if key else 6.1)
        raise FeedError("NVD pagination limit exceeded; narrow the time window")

    def normalize(self, raw: dict) -> dict:
        cve = raw.get("cve")
        if not isinstance(cve, dict):
            raise FeedError("Invalid NVD entry")
        descriptions = cve.get("descriptions", [])
        summary = next((d.get("value", "") for d in descriptions if d.get("lang") == "en"), "")
        fields = {"summary": str(summary)[:65536], "modified_at": _date(cve["lastModified"]),
                  "published_at": _date(cve["published"])}
        metrics = cve.get("metrics", {})
        for metric in ("cvssMetricV40", "cvssMetricV31", "cvssMetricV30", "cvssMetricV2"):
            if metrics.get(metric):
                cvss = metrics[metric][0]["cvssData"]
                score = cvss["baseScore"]
                if isinstance(score, bool) or not isinstance(score, (int, float)) or not math.isfinite(score) or not 0 <= score <= 10:
                    raise FeedError("Invalid CVSS score")
                fields.update(cvss_score=float(score), cvss_vector=str(cvss.get("vectorString", ""))[:120])
                break
        return {"cve_id": _cve(cve.get("id")), "fields": fields}


class KEVSource(VulnSourcePlugin):
    name = "kev"
    url = "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json"

    async def fetch(self, since=None) -> list[dict]:
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=False, trust_env=False) as client:
            data = await _get_json(client, self.url)
        rows = data.get("vulnerabilities")
        if not isinstance(rows, list) or not rows or len(rows) > MAX_RECORDS or data.get("count") != len(rows):
            raise FeedError("Incomplete KEV catalog")
        return rows

    def normalize(self, raw: dict) -> dict:
        return {"cve_id": _cve(raw.get("cveID")),
                "fields": {"title": str(raw.get("vulnerabilityName", ""))[:300]},
                "signal": {"known_exploited": "true", "as_of": _date(raw["dateAdded"])}}


class EPSSSource(VulnSourcePlugin):
    name = "epss"
    url = "https://api.first.org/data/v1/epss"

    def __init__(self, cve_ids: list[str]):
        if not isinstance(cve_ids, list) or not 1 <= len(cve_ids) <= 100:
            raise FeedError("Specify 1 to 100 CVEs for EPSS")
        self.cve_ids = sorted({_cve(cve_id) for cve_id in cve_ids})

    async def fetch(self, since=None) -> list[dict]:
        rows: list[dict] = []
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=False, trust_env=False) as client:
            for index in range(0, len(self.cve_ids), 50):
                ids = self.cve_ids[index:index + 50]
                data = await _get_json(client, self.url, params={"cve": ",".join(ids), "limit": 50})
                batch = data.get("data")
                if not isinstance(batch, list) or len(batch) > len(ids):
                    raise FeedError("Invalid EPSS response")
                if any(not isinstance(row, dict) or row.get("cve") not in ids for row in batch):
                    raise FeedError("Unexpected EPSS CVE")
                rows.extend(batch)
        return rows

    def normalize(self, raw: dict) -> dict:
        return {"cve_id": _cve(raw.get("cve")), "fields": {},
                "signal": {"exploit_likelihood": _probability(raw.get("epss")), "as_of": _date(raw["date"])}}


class OSVSource(VulnSourcePlugin):
    """Legacy interface; never fetch a hard-coded package as a global feed."""
    name = "osv"

    async def fetch(self, since=None) -> list[dict]:
        raise FeedError("OSV requires a separately scoped ecosystem/package/version query")

    def normalize(self, raw: dict) -> dict:
        raise FeedError("OSV identity and affected-range mapping is not configured")


async def sync_source(plugin: VulnSourcePlugin, session: AsyncSession, since=None) -> dict:
    """Prepare one complete validated batch; caller owns commit/rollback."""
    if session is None:
        raise FeedError("Database session required")
    if plugin.name not in {"nvd", "kev", "epss"}:
        raise FeedError("Unsupported source")
    raw = await plugin.fetch(since)
    if not isinstance(raw, list) or len(raw) > MAX_RECORDS:
        raise FeedError("Invalid feed batch")
    try:
        records = [plugin.normalize(row) for row in raw]
    except (TypeError, AttributeError, KeyError, IndexError, OverflowError):
        raise FeedError("Malformed feed record") from None
    ids = [row["cve_id"] for row in records]
    if len(set(ids)) != len(ids):
        raise FeedError("Duplicate CVE identifiers in feed batch")
    # Serialize the shared catalog and signal writer across controller replicas.
    await session.execute(select(func.pg_advisory_xact_lock(780154323)))
    await session.execute(insert(VulnSource).values(name=plugin.name, kind="feed")
                          .on_conflict_do_nothing(index_elements=[VulnSource.name]))
    source = (await session.execute(select(VulnSource).where(VulnSource.name == plugin.name))).scalar_one()
    for record in records:
        cve_id = record["cve_id"]
        fields = record["fields"]
        await session.execute(insert(Vulnerability).values(cve_id=cve_id, **fields)
                              .on_conflict_do_nothing(index_elements=[Vulnerability.cve_id]))
        vuln = (await session.execute(select(Vulnerability).where(Vulnerability.cve_id == cve_id))).scalar_one()
        if plugin.name == "nvd" and (vuln.modified_at is None or fields["modified_at"] >= vuln.modified_at):
            for key, value in fields.items():
                setattr(vuln, key, value)
        signal = record.get("signal")
        if signal is not None:
            existing = (await session.execute(select(ExploitSignal).where(
                ExploitSignal.vulnerability_id == vuln.id, ExploitSignal.source == plugin.name
            ))).scalar_one_or_none()
            if existing is None:
                session.add(ExploitSignal(vulnerability_id=vuln.id, source=plugin.name, **signal))
            elif existing.as_of is None or signal["as_of"] >= existing.as_of:
                for key, value in signal.items():
                    setattr(existing, key, value)
    source.last_sync = utcnow()
    source.record_count = len(records)
    source.status = "success"
    await session.flush()
    result = {"source": plugin.name, "ingested": len(records), "idempotent": True}
    if isinstance(plugin, EPSSSource):
        result["missing_cves"] = sorted(set(plugin.cve_ids) - set(ids))
    return result
