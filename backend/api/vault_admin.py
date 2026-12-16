"""Host-scoped vault administration; no plaintext read endpoint.

This initial API is restricted to system administrators. Tenant-specific
administrator roles are not implemented. Remote mutation remains disabled.
"""
from datetime import datetime, timezone
import json
import logging
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from auth import require_role
from database import get_db
from models.db_models import Credential, Host, UserRole
from vault import CredentialVault
from agentless import inventory, reboot_required
from connectors import TransportBusyError

router = APIRouter(prefix="/api/vault", tags=["vault"],
                   dependencies=[Depends(require_role(UserRole.admin))])
logger = logging.getLogger("patchmaster.vault")


class HostCredentialInput(BaseModel):
    name: str = Field(min_length=1, max_length=150)
    mode: Literal["ssh", "winrm"]
    username: str = Field(min_length=1, max_length=256)
    password: SecretStr = Field(min_length=1, max_length=4096)
    transport: Literal["negotiate", "ntlm", "kerberos"] = "negotiate"
    expires_at: datetime | None = None


class InventoryInput(BaseModel):
    mode: Literal["agent", "ssh", "winrm"]
    credential_id: int | None = Field(default=None, gt=0)


def _vault():
    try:
        return CredentialVault()
    except ValueError:
        raise HTTPException(503, "Vault key is not configured") from None


async def _host(db, host_id):
    host = await db.get(Host, host_id)
    if host is None:
        raise HTTPException(404, "Host not found")
    return host


def _kind(mode):
    return "ssh_password" if mode == "ssh" else "winrm"


def _secret(body):
    data = {"username": body.username, "password": body.password.get_secret_value()}
    if body.mode == "winrm":
        data["transport"] = body.transport
    return json.dumps(data)


def _expiry(value):
    if value is None:
        return None
    if value.tzinfo is None or value <= datetime.now(timezone.utc):
        raise HTTPException(422, "Expiry must be a future timezone-aware datetime")
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _out(row):
    return {"id": row.id, "name": row.name, "credential_type": row.credential_type,
            "scope": row.scope, "scope_id": row.scope_id, "tenant_id": row.tenant_id,
            "expires_at": row.expires_at, "rotated_at": row.rotated_at}


async def _credential(db, host, credential_id):
    row = await db.get(Credential, credential_id, with_for_update=True)
    if (row is None or row.scope != "host" or row.scope_id != str(host.id)
            or row.tenant_id != host.tenant_id):
        raise HTTPException(404, "Host credential not found")
    return row


@router.get("/hosts/{host_id}/credentials")
async def list_credentials(host_id: int, db: AsyncSession = Depends(get_db)):
    host = await _host(db, host_id)
    result = await db.execute(select(Credential).where(
        Credential.scope == "host", Credential.scope_id == str(host.id),
        Credential.tenant_id == host.tenant_id).order_by(Credential.id).limit(200))
    return [_out(row) for row in result.scalars().all()]


@router.post("/hosts/{host_id}/credentials", status_code=201)
async def create_credential(host_id: int, body: HostCredentialInput,
                            db: AsyncSession = Depends(get_db),
                            actor=Depends(require_role(UserRole.admin))):
    host = await _host(db, host_id)
    row = await _vault().store(db, body.name, _kind(body.mode), scope="host",
                               scope_id=str(host.id), tenant_id=host.tenant_id,
                               value=_secret(body), expires_at=_expiry(body.expires_at))
    await db.commit()
    await db.refresh(row)
    logger.info("vault credential created host=%s id=%s actor=%s", host_id, row.id, actor.username)
    return _out(row)


@router.put("/hosts/{host_id}/credentials/{credential_id}")
async def rotate_credential(host_id: int, credential_id: int, body: HostCredentialInput,
                            db: AsyncSession = Depends(get_db),
                            actor=Depends(require_role(UserRole.admin))):
    host = await _host(db, host_id)
    row = await _credential(db, host, credential_id)
    if row.credential_type != _kind(body.mode):
        raise HTTPException(422, "Credential type cannot change")
    expiry = _expiry(body.expires_at)
    wrapped, ciphertext = _vault().encrypt(_secret(body))
    row.name = body.name
    row.wrapped_dek = wrapped.decode()
    row.ciphertext = ciphertext.decode()
    row.expires_at = expiry
    row.rotated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    await db.commit()
    await db.refresh(row)
    logger.info("vault credential rotated host=%s id=%s actor=%s", host_id, credential_id, actor.username)
    return _out(row)


@router.delete("/hosts/{host_id}/credentials/{credential_id}")
async def revoke_credential(host_id: int, credential_id: int,
                            db: AsyncSession = Depends(get_db),
                            actor=Depends(require_role(UserRole.admin))):
    host = await _host(db, host_id)
    row = await _credential(db, host, credential_id)
    await db.delete(row)
    await db.commit()
    logger.info("vault credential deleted host=%s id=%s actor=%s", host_id, credential_id, actor.username)
    return {"revoked": True}


@router.post("/hosts/{host_id}/inventory")
async def host_inventory(host_id: int, body: InventoryInput, db: AsyncSession = Depends(get_db)):
    host = await _host(db, host_id)
    if (body.mode == "agent") != (body.credential_id is None):
        raise HTTPException(422, "Select exactly one host credential for agentless inventory")
    try:
        result = await inventory(host, mode=body.mode, session=db, credential_id=body.credential_id)
    except TransportBusyError:
        raise HTTPException(503, "Remote transport capacity exhausted", headers={"Retry-After": "5"}) from None
    except (ValueError, RuntimeError):
        raise HTTPException(422, "Inventory operation refused") from None
    if not result["ok"]:
        raise HTTPException(502, "Inventory transport failed")
    return result
