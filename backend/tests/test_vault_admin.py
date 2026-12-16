"""Vault admin boundary and metadata-only responses."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import vault_admin, evidence, tenants
from auth import get_current_user
from database import get_db
from models.db_models import UserRole, Credential, Host


def test_sensitive_routes_refuse_non_admin():
    app = FastAPI()
    for router in (vault_admin.router, evidence.router, tenants.router):
        app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(role=UserRole.operator)
    app.dependency_overrides[get_db] = lambda: AsyncMock()
    with TestClient(app) as client:
        for path in ("/api/vault/hosts/1/credentials", "/api/evidence/bundles", "/api/tenants/1"):
            assert client.get(path).status_code == 403


def test_vault_create_and_cross_host_rotation_refusal(monkeypatch):
    monkeypatch.setenv("PM_MASTER_KEY", "test-master-key")
    app = FastAPI()
    app.include_router(vault_admin.router)
    db = AsyncMock()
    db.add = MagicMock()
    host = SimpleNamespace(id=1, tenant_id=7)
    other = SimpleNamespace(scope="host", scope_id="2", tenant_id=7)
    async def get(model, key, **kwargs):
        return host if model is Host else other
    db.get.side_effect = get
    async def flush():
        row = db.add.call_args.args[0]
        row.id = 11
    db.flush.side_effect = flush
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(role=UserRole.admin, username="admin")
    app.dependency_overrides[get_db] = lambda: db
    payload = {"name": "test", "mode": "ssh", "username": "test-user", "password": "test-password"}
    with TestClient(app) as client:
        response = client.post("/api/vault/hosts/1/credentials", json=payload)
        assert response.status_code == 201, response.text
        assert response.json()["tenant_id"] == 7
        assert "test-password" not in response.text and "ciphertext" not in response.text
        row = db.add.call_args.args[0]
        assert row.scope_id == "1" and "test-password" not in row.ciphertext
        assert client.put("/api/vault/hosts/1/credentials/11", json=payload).status_code == 404


def test_inventory_capacity_exhaustion_returns_retryable_503(monkeypatch):
    from connectors import TransportBusyError

    app = FastAPI()
    app.include_router(vault_admin.router)
    db = AsyncMock()
    db.get.return_value = SimpleNamespace(id=1, tenant_id=7)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(role=UserRole.admin, username="admin")
    app.dependency_overrides[get_db] = lambda: db
    monkeypatch.setattr(vault_admin, "inventory", AsyncMock(side_effect=TransportBusyError("busy")))
    with TestClient(app) as client:
        response = client.post("/api/vault/hosts/1/inventory", json={"mode": "ssh", "credential_id": 1})
        assert response.status_code == 503
        assert response.headers["Retry-After"] == "5"
