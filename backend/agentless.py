"""Agentless patch operations (S2-3): reuse connector + templates."""

from __future__ import annotations

import json
from typing import Any, Optional

from connectors import connector_for
from command_templates import get_template


async def _connector(host, mode, credentials, session, credential_id):
    if credential_id is None:
        return connector_for(host, mode=mode, credentials=credentials or {})
    if credentials or session is None or mode not in ('ssh', 'winrm'):
        raise ValueError('Invalid vault credential selection')
    from vault import CredentialVault
    kind = 'ssh_password' if mode == 'ssh' else 'winrm'
    secret = await CredentialVault().retrieve_for_host(session, credential_id, kind, host)
    if secret is None:
        raise ValueError('Host credential unavailable')
    try:
        data = json.loads(secret)
        allowed = {'username', 'password'} if mode == 'ssh' else {'username', 'password', 'transport'}
        if not isinstance(data, dict) or set(data) - allowed:
            raise ValueError()
        if not all(isinstance(data.get(key), str) and data[key] for key in ('username', 'password')):
            raise ValueError()
        if mode == 'winrm' and data.get('transport', 'negotiate') not in ('negotiate', 'ntlm', 'kerberos'):
            raise ValueError()
    except (ValueError, TypeError):
        raise ValueError('Invalid host credential format') from None
    return connector_for(host, mode=mode, credentials=data)


async def inventory(host, mode: str = "ssh", credentials: dict = None, *, session=None, credential_id: int | None = None) -> dict:
    conn = await _connector(host, mode, credentials, session, credential_id)
    try:
        if not await conn.connect():
            return {"transport": mode, "output": "", "ok": False}
        os_family = getattr(host, "os_family", None) or getattr(host, "os", "linux")
        cmd = get_template(str(os_family), "list_packages")
        r = await conn.run(cmd, {})
        return {"transport": mode, "output": r.stdout, "ok": r.ok}
    finally:
        await conn.close()


async def apply_updates(host, mode: str = "ssh", credentials: dict = None, *, session=None, credential_id: int | None = None) -> dict:
    conn = await _connector(host, mode, credentials, session, credential_id)
    try:
        if not await conn.connect():
            return {"transport": mode, "output": "", "ok": False}
        os_family = getattr(host, "os_family", None) or getattr(host, "os", "linux")
        cmd = get_template(str(os_family), "apply_updates")
        r = await conn.run(cmd, {})
        return {"transport": mode, "output": r.stdout, "ok": r.ok}
    finally:
        await conn.close()


async def reboot_required(host, mode: str = "ssh", credentials: dict = None, *, session=None, credential_id: int | None = None) -> bool:
    conn = await _connector(host, mode, credentials, session, credential_id)
    try:
        if not await conn.connect():
            raise RuntimeError("Unable to connect for reboot check")
        os_family = getattr(host, "os_family", None) or getattr(host, "os", "linux")
        cmd = get_template(str(os_family), "reboot_required")
        r = await conn.run(cmd, {})
        if not r.ok:
            raise RuntimeError("Reboot check failed")
        return "yes" in (r.stdout or "").lower()
    finally:
        await conn.close()