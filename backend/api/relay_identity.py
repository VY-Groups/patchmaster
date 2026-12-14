"""Persistent relay enrollment and read-only distribution.

The transport must be exposed behind the controller's trusted HTTPS listener.
A relay token is not a user token, cannot mutate patch state, and grants access
only to artifacts explicitly staged for its own enrolled host.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import re
import secrets
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from auth import require_role
from database import get_db
from models.db_models import Host, Relay, UserRole
from models.db_models.relay import RelayArtifact

router = APIRouter(prefix="/api/relay-distribution", tags=["relay-distribution"])
admin = Depends(require_role(UserRole.admin))
bearer = HTTPBearer(auto_error=False)
MAX_ENTRY = 8 * 1024 * 1024
MAX_BYTES = 64 * 1024 * 1024
MAX_ENTRIES = 1024
TOKEN_TTL = timedelta(days=30)


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _valid_token(relay, token: str) -> bool:
    return bool(relay and relay.status == "enrolled" and relay.token_digest
                and relay.token_expires_at and relay.token_expires_at > _now()
                and re.fullmatch(r"[A-Za-z0-9_-]{43}", token)
                and hmac.compare_digest(relay.token_digest, _digest(token)))


def _checksum(value: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{64}", value):
        raise HTTPException(422, "Invalid artifact digest")
    return value


async def _bound_host(db, relay):
    if relay.host_id is None:
        raise HTTPException(409, "Relay has no enrolled host")
    host = await db.get(Host, relay.host_id)
    if host is None or host.tenant_id != relay.tenant_id:
        raise HTTPException(409, "Relay host binding changed")
    return host


async def _authorized_relay(
    relay_id: int,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    db: AsyncSession = Depends(get_db),
):
    relay = await db.get(Relay, relay_id, with_for_update=True)
    if not credentials or not _valid_token(relay, credentials.credentials):
        raise HTTPException(401, "Relay authentication required",
                            headers={"WWW-Authenticate": "Bearer"})
    try:
        await _bound_host(db, relay)
    except HTTPException:
        raise HTTPException(401, "Relay authentication required") from None
    return relay


@router.post("/{relay_id}/enroll/{host_id}", dependencies=[admin])
async def enroll(relay_id: int, host_id: int, response: Response,
                 db: AsyncSession = Depends(get_db)):
    relay = await db.get(Relay, relay_id, with_for_update=True)
    host = await db.get(Host, host_id)
    if relay is None or host is None:
        raise HTTPException(404, "Relay or host not found")
    if relay.host_id is not None and (relay.host_id != host.id or relay.tenant_id != host.tenant_id):
        raise HTTPException(409, "Existing relay binding cannot be reassigned")
    if relay.mode != "distribution":
        raise HTTPException(409, "Only distribution relays may enroll")
    token = secrets.token_urlsafe(32)
    relay.host_id = host.id
    relay.tenant_id = host.tenant_id
    relay.token_digest = _digest(token)
    relay.token_expires_at = _now() + TOKEN_TTL
    relay.status = "enrolled"
    await db.commit()
    response.headers["Cache-Control"] = "no-store"
    return {"relay_id": relay_id, "token": token,
            "expires_at": relay.token_expires_at.isoformat() + "Z"}


@router.post("/{relay_id}/revoke", dependencies=[admin])
async def revoke(relay_id: int, db: AsyncSession = Depends(get_db)):
    relay = await db.get(Relay, relay_id, with_for_update=True)
    if relay is None:
        raise HTTPException(404, "Relay not found")
    relay.token_digest = None
    relay.token_expires_at = None
    relay.status = "revoked"
    await db.commit()
    return {"revoked": True}


@router.put("/{relay_id}/artifacts/{checksum}", dependencies=[admin])
async def stage_artifact(relay_id: int, checksum: str, request: Request,
                         db: AsyncSession = Depends(get_db)):
    _checksum(checksum)
    # Read a bounded binary body before acquiring database locks.
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_ENTRY:
            raise HTTPException(413, "Artifact too large")
        data.extend(chunk)
    if not data or hashlib.sha256(data).hexdigest() != checksum:
        raise HTTPException(422, "Artifact integrity mismatch")
    relay = await db.get(Relay, relay_id, with_for_update=True)
    if relay is None or relay.status != "enrolled":
        raise HTTPException(404, "Enrolled relay not found")
    await _bound_host(db, relay)
    existing = await db.get(RelayArtifact, (relay_id, checksum))
    if existing is not None:
        if (existing.size_bytes != len(data) or
                hashlib.sha256(existing.payload).hexdigest() != checksum):
            raise HTTPException(409, "Stored artifact integrity failure")
        return {"stored": True, "deduplicated": True, "checksum": checksum}
    count, used = (await db.execute(select(
        func.count(RelayArtifact.checksum), func.coalesce(func.sum(RelayArtifact.size_bytes), 0)
    ).where(RelayArtifact.relay_id == relay_id))).one()
    if count >= MAX_ENTRIES or used + len(data) > MAX_BYTES:
        raise HTTPException(507, "Relay artifact quota exceeded")
    db.add(RelayArtifact(relay_id=relay_id, checksum=checksum,
                         payload=bytes(data), size_bytes=len(data)))
    await db.commit()
    return {"stored": True, "deduplicated": False, "checksum": checksum}


@router.delete("/{relay_id}/artifacts/{checksum}", dependencies=[admin])
async def delete_artifact(relay_id: int, checksum: str, db: AsyncSession = Depends(get_db)):
    _checksum(checksum)
    relay = await db.get(Relay, relay_id, with_for_update=True)
    if relay is None:
        raise HTTPException(404, "Relay not found")
    row = await db.get(RelayArtifact, (relay_id, checksum))
    if row is None:
        raise HTTPException(404, "Artifact not found")
    await db.delete(row)
    await db.commit()
    return {"deleted": True}


@router.get("/{relay_id}/artifacts")
async def list_artifacts(relay: Annotated[Relay, Depends(_authorized_relay)],
                         db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(select(RelayArtifact.checksum, RelayArtifact.size_bytes)
                             .where(RelayArtifact.relay_id == relay.id)
                             .order_by(RelayArtifact.checksum).limit(MAX_ENTRIES))).all()
    return [{"checksum": digest, "size_bytes": size} for digest, size in rows]


@router.get("/{relay_id}/artifacts/{checksum}")
async def download_artifact(checksum: str, relay: Annotated[Relay, Depends(_authorized_relay)],
                            db: AsyncSession = Depends(get_db)):
    _checksum(checksum)
    row = await db.get(RelayArtifact, (relay.id, checksum))
    if row is None:
        raise HTTPException(404, "Artifact not found")
    if row.size_bytes != len(row.payload) or hashlib.sha256(row.payload).hexdigest() != checksum:
        raise HTTPException(409, "Stored artifact integrity failure")
    return Response(content=row.payload, media_type="application/octet-stream",
                    headers={"Cache-Control": "no-store", "X-Content-SHA256": checksum})


@router.post("/{relay_id}/heartbeat")
async def heartbeat(relay: Annotated[Relay, Depends(_authorized_relay)],
                    db: AsyncSession = Depends(get_db)):
    relay.last_seen = _now()
    await db.commit()
    return {"ok": True, "relay_id": relay.id}
