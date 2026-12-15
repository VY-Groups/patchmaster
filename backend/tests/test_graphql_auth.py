"""S0-1 change set D: the GraphQL endpoint must require authentication.

Defect (line-verified 2026-10-25): api/graphql.py exposed hosts (IPs, tenant ids),
patch jobs, CVEs and a create_host WRITE mutation through /graphql with no auth
whatsoever (no get_current_user/Depends/require_role anywhere in the file), while
main.py:359 even lists it as "read-only by default". GraphiQL was enabled too.

No frontend or in-repo caller uses /graphql (grep verified), so requiring a Bearer
access token breaks nothing internal.

Tests are written first and must FAIL against the pre-fix code (plan.md 15.1.4).
"""

import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent))

from auth import create_access_token, get_current_user  # noqa: E402
from api.graphql import create_graphql_router  # noqa: E402
from database import get_db  # noqa: E402
from models.db_models import User, UserRole  # noqa: E402

QUERY = {"query": "{ __typename }"}


def _app():
    app = FastAPI()
    app.include_router(create_graphql_router())
    return app


def _active_user_db():
    user = User(
        username="admin",
        email="admin@example.com",
        hashed_password="x",
        is_active=True,
        role=UserRole.admin,
    )

    class _Res:
        def scalar_one_or_none(self):
            return user

    db = AsyncMock()
    db.execute = AsyncMock(return_value=_Res())
    return db


def test_graphql_rejects_missing_token():
    client = TestClient(_app())
    resp = client.post("/graphql", json=QUERY)
    # Pre-fix: 200 with full schema data.
    assert resp.status_code == 401, f"expected 401, got {resp.status_code}"


def test_graphql_rejects_garbage_token():
    client = TestClient(_app())
    resp = client.post(
        "/graphql", json=QUERY, headers={"Authorization": "Bearer not-a-jwt"}
    )
    assert resp.status_code == 401


def test_graphql_accepts_valid_access_token():
    app = _app()
    app.dependency_overrides[get_db] = lambda: _active_user_db()
    client = TestClient(app)
    token = create_access_token({"sub": "admin"})
    resp = client.post(
        "/graphql", json=QUERY, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["__typename"] == "Query"


def test_graphql_rejects_non_admin():
    from types import SimpleNamespace
    app = _app()
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(role=UserRole.viewer)
    with TestClient(app) as client:
        assert client.post("/graphql", json=QUERY).status_code == 403


def test_graphql_maps_current_database_fields():
    from datetime import datetime
    from types import SimpleNamespace
    from api.graphql import HostType, PatchJobType, CVEType

    now = datetime(2026, 1, 1)
    host = HostType.from_db(SimpleNamespace(
        id=1, hostname="test-host", ip="192.0.2.1", os_version="24.04",
        is_online=True, last_heartbeat=now, tenant_id=None))
    assert host.status == "online" and host.last_seen == now.isoformat()

    job = PatchJobType.from_db(SimpleNamespace(
        id=2, host_id=1, status="failed", action="install",
        started_at=now, completed_at=now, result={"error": "failed"}))
    assert job.error_message == "failed" and job.packages_installed is None

    cve = CVEType.from_db(SimpleNamespace(
        id="CVE-2026-12345", description="test", severity=SimpleNamespace(value="high"),
        cvss_score=8.0, published_date=now, affected_products="example"))
    assert cve.id == cve.cve_id == "CVE-2026-12345"
    assert cve.severity == "high"
