"""Authenticated distribution: no cross-relay or stale-token access."""
import hashlib
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import relay_identity as ri
from auth import get_current_user
from database import get_db
from models.db_models import Host, Relay, UserRole
from models.db_models.relay import RelayArtifact


@pytest.fixture
def setup():
    api = FastAPI()
    api.include_router(ri.router)
    api.dependency_overrides[get_current_user] = lambda: SimpleNamespace(role=UserRole.admin)
    db = AsyncMock()
    db.add = MagicMock()
    api.dependency_overrides[get_db] = lambda: db
    host = SimpleNamespace(id=7, tenant_id=3)
    relay = SimpleNamespace(id=1, host_id=None, tenant_id=None, mode="distribution",
                            status="registered", token_digest=None, token_expires_at=None)
    store = {}

    async def get(model, key, **kwargs):
        if model is Host:
            return host if key == 7 else None
        if model is Relay:
            return relay if key == 1 else None
        if model is RelayArtifact:
            return store.get(key)
        return None

    db.get.side_effect = get
    db.add.side_effect = lambda row: store.update({(row.relay_id, row.checksum): row})
    totals = MagicMock()
    totals.one.return_value = (0, 0)
    db.execute.return_value = totals
    return api, db, relay, host, store


def test_enrollment_rotation_revocation_and_tenant_binding(setup):
    api, _, relay, host, _ = setup
    with TestClient(api) as client:
        response = client.post("/api/relay-distribution/1/enroll/7")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        token = response.json()["token"]
        assert relay.token_digest != token
        header = {"Authorization": "Bearer " + token}
        assert client.post("/api/relay-distribution/1/heartbeat", headers=header).status_code == 200
        assert client.post("/api/relay-distribution/2/heartbeat", headers=header).status_code == 401
        host.tenant_id = 4
        assert client.post("/api/relay-distribution/1/heartbeat", headers=header).status_code == 401
        host.tenant_id = 3
        new = client.post("/api/relay-distribution/1/enroll/7").json()["token"]
        assert client.post("/api/relay-distribution/1/heartbeat", headers=header).status_code == 401
        header = {"Authorization": "Bearer " + new}
        relay.token_expires_at = ri._now() - timedelta(seconds=1)
        assert client.post("/api/relay-distribution/1/heartbeat", headers=header).status_code == 401
        relay.token_expires_at = ri._now() + timedelta(days=1)
        assert client.post("/api/relay-distribution/1/revoke").status_code == 200
        assert client.post("/api/relay-distribution/1/heartbeat", headers=header).status_code == 401


def test_persistent_artifact_scope_and_integrity(setup):
    api, db, _, _, store = setup
    with TestClient(api) as client:
        token = client.post("/api/relay-distribution/1/enroll/7").json()["token"]
        header = {"Authorization": "Bearer " + token}
        data = b"disposable fixture"
        checksum = hashlib.sha256(data).hexdigest()
        path = "/api/relay-distribution/1/artifacts/" + checksum
        assert client.put(path, content=b"bad").status_code == 422
        assert client.put(path, content=data).json()["deduplicated"] is False
        assert client.put(path, content=data).json()["deduplicated"] is True
        assert db.add.call_count == 1
        assert client.get(path).status_code == 401
        assert client.get(path, headers=header).content == data
        assert client.get(path.replace("/1/", "/2/"), headers=header).status_code == 401
        store[(1, checksum)].payload = b"corrupted"
        assert client.get(path, headers=header).status_code == 409


def test_non_admin_cannot_stage_or_enroll(setup):
    api, _, _, _, _ = setup
    api.dependency_overrides[get_current_user] = lambda: SimpleNamespace(role=UserRole.viewer)
    with TestClient(api) as client:
        assert client.post("/api/relay-distribution/1/enroll/7").status_code == 403
        assert client.put("/api/relay-distribution/1/artifacts/" + "0"*64, content=b"x").status_code == 403
