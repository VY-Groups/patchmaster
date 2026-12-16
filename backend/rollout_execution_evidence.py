"""A job's success status is not independent execution evidence.

External verifiers must observe the actual host operation and post-patch
health. The controller only verifies and persists their signed observations.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import time
from datetime import datetime, timezone

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from sqlalchemy.dialects.postgresql import insert

from evidence import _signing_key
from models.db_models import Host, JobStatus, PatchJob, RingRolloutRun, RingRolloutStatus
from models.db_models.evidence import RolloutExecutionAttestation
from rollout_authorization import verify_receipt as verify_approval

DOMAIN = b"PatchMaster/rollout-execution-evidence/v1\x00"
CHECKS = {"execution_observed", "operation_matches", "result_verified", "post_patch_health"}
HASH = re.compile(r"[0-9a-f]{64}")


def canonical(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def digest(value: dict) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def verifier_key() -> Ed25519PublicKey:
    try:
        raw = base64.b64decode(os.environ.get("PM_ROLLOUT_EXECUTION_VERIFIER_PUBLIC_KEY", ""), validate=True)
        key = Ed25519PublicKey.from_public_bytes(raw)
        local = _signing_key()
        if local is None or local.public_key().public_bytes(
                serialization.Encoding.Raw, serialization.PublicFormat.Raw) == raw:
            raise ValueError("Independent verifier must differ from approval authority")
        return key
    except (ValueError, TypeError):
        raise ValueError("Independent execution verifier unavailable") from None


def _epoch(value):
    if not isinstance(value, datetime):
        raise ValueError("Job timing unavailable")
    return int((value if value.tzinfo else value.replace(tzinfo=timezone.utc)).timestamp())


def build_challenge(run, job, host) -> dict:
    if (run is None or job is None or host is None or run.dry_run is not False
            or run.status != RingRolloutStatus.running or run.dispatch_state != "active"
            or not isinstance(run.queue_job_id, str) or not run.queue_job_id):
        raise ValueError("Active real rollout required")
    summary = run.summary or {}
    inflight = summary.get("inflight_ring")
    if not isinstance(inflight, dict):
        raise ValueError("No admitted ring")
    idx, admitted = inflight.get("index"), inflight.get("admitted_at")
    mapping, job_ids = inflight.get("host_job_ids"), inflight.get("job_ids")
    if (type(idx) is not int or type(admitted) is not int or not isinstance(mapping, dict)
            or not isinstance(job_ids, list) or mapping.get(str(host.id)) != job.id
            or job.host_id != host.id or len(set(mapping.values())) != len(mapping)
            or set(mapping.values()) != set(job_ids)):
        raise ValueError("Job not admitted in active ring")
    approved = (summary.get("approved_scopes") or {}).get(str(idx))
    if not isinstance(approved, dict) or not isinstance(approved.get("scope"), dict):
        raise ValueError("Approved scope unavailable")
    scope = approved["scope"]
    if (digest(scope) != approved.get("digest") or scope.get("run_id") != run.id
            or scope.get("ring_index") != idx or scope.get("policy_id") != run.policy_id
            or not verify_approval(approved.get("receipt"), run.id, idx, approved["digest"], now=admitted)):
        raise ValueError("Invalid approval receipt")
    identity = {"id": host.id, "ip": host.ip, "tenant_id": host.tenant_id,
                "agent_id": host.agent_id, "os": host.os, "management_mode": host.management_mode}
    if (not isinstance(host.agent_id, str) or not host.agent_id
            or not isinstance(scope.get("hosts"), list) or identity not in scope["hosts"]
            or scope.get("dry_run") is not False or job.dry_run is not False
            or job.status != JobStatus.success or job.action.value != scope.get("action")
            or list(job.packages or []) != scope.get("packages")
            or list(job.hold_packages or []) != scope.get("hold_packages")
            or not isinstance(job.result, dict)):
        raise ValueError("Completed job does not match approved operation")
    started, completed = _epoch(job.started_at), _epoch(job.completed_at)
    if not 0 < admitted <= started <= completed <= int(time.time()):
        raise ValueError("Job timing does not match admission")
    return {"version": 1, "run_id": run.id, "ring_index": idx, "claim_id": run.queue_job_id,
            "scope_digest": approved["digest"], "job_id": job.id, "host": identity,
            "action": job.action.value, "packages": list(job.packages or []),
            "hold_packages": list(job.hold_packages or []), "admitted_at": admitted,
            "started_at": started, "completed_at": completed,
            "result_sha256": digest({"result": job.result, "output": job.output, "status": "success"})}


def verify_execution_receipt(challenge, receipt, *, now=None) -> bool:
    try:
        if not isinstance(challenge, dict) or not isinstance(receipt, dict) or set(receipt) != {"body", "signature"}:
            return False
        body = receipt["body"]
        if (not isinstance(body, dict) or set(body) != {"challenge", "observed_at", "expires_at", "report_sha256", "checks"}
                or body["challenge"] != challenge or len(canonical(receipt)) > 65536):
            return False
        observed, expires = body["observed_at"], body["expires_at"]
        clock = int(time.time()) if now is None else now
        if (type(observed) is not int or type(expires) is not int
                or not challenge["completed_at"] <= observed <= clock < expires
                or not 0 < expires - observed <= 3600):
            return False
        checks = body["checks"]
        if (not isinstance(checks, dict) or set(checks) != CHECKS or any(v is not True for v in checks.values())
                or not isinstance(body["report_sha256"], str) or not HASH.fullmatch(body["report_sha256"])):
            return False
        verifier_key().verify(base64.b64decode(receipt["signature"], validate=True), DOMAIN + canonical(body))
        return True
    except (KeyError, ValueError, TypeError, InvalidSignature, AttributeError, OverflowError):
        return False


async def load_challenge(session, run_id, job_id):
    run = await session.get(RingRolloutRun, run_id, populate_existing=True)
    job = await session.get(PatchJob, job_id, populate_existing=True)
    host = None if job is None else await session.get(Host, job.host_id, populate_existing=True)
    return build_challenge(run, job, host)


async def persist_receipt(session, run_id, job_id, receipt):
    challenge = await load_challenge(session, run_id, job_id)
    if not verify_execution_receipt(challenge, receipt):
        raise ValueError("Independent execution evidence invalid")
    stmt = insert(RolloutExecutionAttestation).values(
        job_id=job_id, record=canonical(receipt).decode("utf-8")
    ).on_conflict_do_nothing(index_elements=["job_id"]).returning(RolloutExecutionAttestation.job_id)
    return (await session.execute(stmt)).scalar_one_or_none() is not None


async def receipt_status(session, run_id, job_id):
    """None means missing, False means invalid, True means freshly verified."""
    row = await session.get(RolloutExecutionAttestation, job_id, populate_existing=True)
    if row is None:
        return None
    try:
        challenge = await load_challenge(session, run_id, job_id)
        return verify_execution_receipt(challenge, json.loads(row.record))
    except (ValueError, TypeError, KeyError, AttributeError):
        return False
