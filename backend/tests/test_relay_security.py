"""Relay cache integrity and authorization regression tests."""
import base64
import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import relay
from auth import get_current_user
from database import get_db
from models.db_models import UserRole


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setattr(relay, "_RELAY_CACHE", {})
    app = FastAPI()
    app.include_router(relay.router)
    db = AsyncMock()
    db.get.return_value = SimpleNamespace(id=1)
    app.dependency_overrides[get_db] = lambda: db
    return app, db


def test_relay_cache_requires_admin(app):
    api, _ = app
    api.dependency_overrides[get_current_user] = lambda: SimpleNamespace(role=UserRole.auditor)
    with TestClient(api) as client:
        assert client.get("/api/relays/1/cache/example").status_code == 403
        assert client.post("/api/relays/1/cache/example", params={"checksum": "bad"}).status_code == 403


def test_relay_cache_checks_payload_and_registration(app):
    api, db = app
    api.dependency_overrides[get_current_user] = lambda: SimpleNamespace(role=UserRole.admin)
    data = b"verified patch"
    digest = hashlib.sha256(data).hexdigest()
    params = {"checksum": digest, "data": base64.b64encode(data).decode()}
    path = "/api/relays/1/cache/example"
    with TestClient(api) as client:
        assert client.post(path, params={**params, "data": "!!!"}).status_code == 422
        assert client.post(path, params={**params, "checksum": "bad"}).status_code == 422
        assert not client.get(path).json()["hit"]
        assert client.post(path, params=params).status_code == 200
        assert client.get(path).json() == {"hit": True, "data": params["data"]}
        assert client.post(path, params={**params, "checksum": "bad"}).status_code == 422
        assert client.get(path).json()["data"] == params["data"]
        db.get.return_value = None
        assert client.post("/api/relays/2/cache/example", params=params).status_code == 404


def test_relay_cache_bounds(monkeypatch, app):
    monkeypatch.setattr(relay, "_MAX_ENTRY_BYTES", 4)
    monkeypatch.setattr(relay, "_MAX_CACHE_BYTES", 4)
    monkeypatch.setattr(relay, "_MAX_CACHE_ENTRIES", 1)
    data = b"1234"
    digest = hashlib.sha256(data).hexdigest()
    relay.cache_put(1, "a", data, digest)
    relay.cache_put(1, "a", data, digest)
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as exc:
        relay.cache_put(1, "b", data, digest)
    assert exc.value.status_code == 507
    assert relay.cache_get(1, "a") == data
