"""S2-1 Credential Vault tests."""

import asyncio
import os

import pytest

os.environ.setdefault("JWT_SECRET", "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef")

from vault import CredentialVault, EnvMasterKeyProvider, CredentialType


@pytest.fixture(autouse=True)
def _isolated_master_key(monkeypatch):
    monkeypatch.setenv("PM_MASTER_KEY", "test-master-key")
    monkeypatch.delenv("PM_MASTER_KEY_FILE", raising=False)


def _run(coro):
    return asyncio.run(coro)


def test_roundtrip_encrypt_decrypt():
    v = CredentialVault()
    wrapped, ct = v.encrypt("secret-value")
    assert v.decrypt(wrapped, ct) == "secret-value"


def test_different_keys_fail():
    v1 = CredentialVault(EnvMasterKeyProvider(master_key="key-a"))
    v2 = CredentialVault(EnvMasterKeyProvider(master_key="key-b"))
    wrapped, ct = v1.encrypt("x")
    from cryptography.fernet import InvalidToken
    with pytest.raises(InvalidToken):
        v2.decrypt(wrapped, ct)


def test_store_and_retrieve_scope():
    async def main():
        from unittest.mock import AsyncMock, MagicMock
        session = AsyncMock()
        session.add = lambda x: None
        session.flush = AsyncMock()
        # store
        v = CredentialVault()
        cred = await v.store(session, "db", "ssh_password", scope="host", scope_id="h1", value="pw")
        assert cred.name == "db"
        # retrieve: mock session.execute to return the cred
        res = MagicMock()
        res.scalars.return_value.all.return_value = [cred]
        session.execute.return_value = res
        got = await v.retrieve(session, "ssh_password", scope="host", scope_id="h1")
        assert got == "pw"
    _run(main())


def test_test_credential_empty():
    v = CredentialVault()
    assert v.test_credential("ssh_password", "")["ok"] is False
    assert v.test_credential("ssh_password", "x")["ok"] is True

def test_missing_vault_key_refused(monkeypatch):
    monkeypatch.delenv("PM_MASTER_KEY", raising=False)
    monkeypatch.delenv("PM_MASTER_KEY_FILE", raising=False)
    with pytest.raises(ValueError, match="not configured"):
        EnvMasterKeyProvider()


def test_vault_host_scope_and_expiry():
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    async def main():
        v = CredentialVault(EnvMasterKeyProvider(master_key="unit-test-key"))
        wrapped, ct = v.encrypt("test-secret")
        host = SimpleNamespace(id=7, tenant_id=1)
        row = SimpleNamespace(credential_type="ssh_password", scope="host",
                              scope_id="7", tenant_id=1, expires_at=None,
                              wrapped_dek=wrapped.decode(), ciphertext=ct.decode())
        session = AsyncMock()
        session.get.return_value = row
        assert await v.retrieve_for_host(session, 1, "ssh_password", host) == "test-secret"
        row.tenant_id = 2
        assert await v.retrieve_for_host(session, 1, "ssh_password", host) is None
        row.tenant_id = 1
        row.scope_id = "8"
        assert await v.retrieve_for_host(session, 1, "ssh_password", host) is None
        row.scope_id = "7"
        row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        assert await v.retrieve_for_host(session, 1, "ssh_password", host) is None
    _run(main())


def test_agentless_helper_resolves_only_selected_vault_credential(monkeypatch):
    import json
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock
    import agentless

    async def main():
        host = SimpleNamespace(id=7, tenant_id=1, os="Ubuntu")
        session = AsyncMock()
        secret = json.dumps({"username": "test-user", "password": "test-secret"})
        retrieve = AsyncMock(return_value=secret)
        monkeypatch.setattr(CredentialVault, "retrieve_for_host", retrieve)
        conn = MagicMock()
        conn.connect = AsyncMock(return_value=True)
        conn.run = AsyncMock(return_value=SimpleNamespace(stdout="packages", ok=True))
        conn.close = AsyncMock()
        factory = MagicMock(return_value=conn)
        monkeypatch.setattr(agentless, "connector_for", factory)
        result = await agentless.inventory(host, session=session, credential_id=4)
        assert result == {"transport": "ssh", "output": "packages", "ok": True}
        retrieve.assert_awaited_once_with(session, 4, "ssh_password", host)
        assert factory.call_args.kwargs["credentials"] == json.loads(secret)
        retrieve.return_value = None
        with pytest.raises(ValueError, match="unavailable"):
            await agentless.inventory(host, session=session, credential_id=4)
        assert factory.call_count == 1
    _run(main())
