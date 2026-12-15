"""Relay Service API (S2-5)."""

from __future__ import annotations

import base64
import binascii
import hashlib

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from database import get_db
from auth import require_role
from models.db_models import Relay, UserRole

# Until authenticated relay identities and tenant ownership are implemented,
# restrict this experimental controller cache to administrators.
router = APIRouter(prefix="/api/relays", tags=["relays"],
                   dependencies=[Depends(require_role(UserRole.admin))])

# in-memory cache: {relay_id: {patch_id: {"data": bytes, "checksum": str}}}
_RELAY_CACHE: dict[int, dict[str, dict]] = {}
_MAX_ENTRY_BYTES = 8 * 1024 * 1024
_MAX_CACHE_BYTES = 64 * 1024 * 1024
_MAX_CACHE_ENTRIES = 1024


def cache_put(relay_id, patch_id, data: bytes, checksum: str) -> None:
    if len(data) > _MAX_ENTRY_BYTES:
        raise HTTPException(status_code=413, detail="relay cache entry too large")
    if not data or hashlib.sha256(data).hexdigest() != checksum:
        raise HTTPException(status_code=422, detail="relay payload checksum mismatch")
    previous = _RELAY_CACHE.get(relay_id, {}).get(patch_id)
    entries = sum(len(items) for items in _RELAY_CACHE.values())
    used = sum(len(entry["data"]) for items in _RELAY_CACHE.values()
               for entry in items.values())
    if previous is not None:
        used -= len(previous["data"])
        entries -= 1
    if used + len(data) > _MAX_CACHE_BYTES or entries >= _MAX_CACHE_ENTRIES:
        raise HTTPException(status_code=507, detail="relay cache capacity exceeded")
    _RELAY_CACHE.setdefault(relay_id, {})[patch_id] = {"data": data, "checksum": checksum}


def cache_get(relay_id, patch_id):
    entry = _RELAY_CACHE.get(relay_id, {}).get(patch_id)
    if entry is None:
        return None
    # verify checksum
    if hashlib.sha256(entry["data"]).hexdigest() != entry["checksum"]:
        return None
    return entry["data"]


@router.post("/register")
async def register_relay(name: str, mode: str = "jump", db: AsyncSession = Depends(get_db)):
    r = Relay(name=name, mode=mode, status="registered")
    db.add(r)
    await db.commit()
    await db.refresh(r)
    return {"id": r.id, "name": r.name, "mode": r.mode, "status": r.status}


@router.get("/")
async def list_relays(db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(select(Relay))).scalars().all()
    return [{"id": r.id, "name": r.name, "mode": r.mode, "status": r.status} for r in rows]


@router.post("/{relay_id}/cache/{patch_id}")
async def relay_cache_put(relay_id: int, patch_id: str, checksum: str, data: str = "",
                          db: AsyncSession = Depends(get_db)):
    if await db.get(Relay, relay_id) is None:
        raise HTTPException(status_code=404, detail="relay not found")
    if len(data) > 4 * ((_MAX_ENTRY_BYTES + 2) // 3):
        raise HTTPException(status_code=413, detail="relay cache entry too large")
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(status_code=422, detail="invalid relay payload encoding") from None
    cache_put(relay_id, patch_id, raw, checksum)
    return {"cached": True, "patch_id": patch_id}


@router.get("/{relay_id}/cache/{patch_id}")
async def relay_cache_get(relay_id: int, patch_id: str):
    data = cache_get(relay_id, patch_id)
    if data is None:
        return {"hit": False}
    return {"hit": True, "data": base64.b64encode(data).decode()}


@router.get("/{relay_id}/distribution/{patch_id}")
async def relay_distribution_download(relay_id: int, patch_id: str):
    data = cache_get(relay_id, patch_id)
    if data is None:
        return {"hit": False, "mode": "distribution", "reason": "not_cached"}
    return {"hit": True, "mode": "distribution", "patch_id": patch_id,
            "checksum": hashlib.sha256(data).hexdigest(),
            "data": base64.b64encode(data).decode()}


@router.get("/{relay_id}/health")
async def relay_health(relay_id: int, db: AsyncSession = Depends(get_db)):
    r = await db.get(Relay, relay_id)
    if r is None:
        raise HTTPException(status_code=404, detail="relay not found")
    return {"id": r.id, "status": r.status, "last_seen": r.last_seen.isoformat() if r.last_seen else None,
            "cache_quota_gb": r.cache_quota_gb, "bandwidth_cap_mbps": r.bandwidth_cap_mbps}