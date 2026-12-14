"""Risk scope and recovery refusal regressions."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from api import cve, restore_drills
from models.db_models import Host, UserRole, HostCVE, JobStatus
from multi_tenant import filter_by_tenant, TenantScope


def test_unassigned_host_scope():
    user = SimpleNamespace(role=UserRole.operator)
    sql = str(select(HostCVE).where(cve._mapping_scope(user)).compile(dialect=postgresql.dialect()))
    assert "hosts.tenant_id IS NULL" in sql


def test_no_trusted_context_refuses_tenant_queries():
    query = filter_by_tenant(select(Host), Host)
    assert "WHERE false" in str(query.compile(dialect=postgresql.dialect()))
    with TenantScope(7):
        query = filter_by_tenant(select(Host), Host)
        assert "tenant_id" in str(query.compile(dialect=postgresql.dialect()))


def test_legacy_restore_drill_refused_before_database_or_network():
    db = AsyncMock()
    with pytest.raises(HTTPException) as exc:
        asyncio.run(restore_drills.launch_restore_drill(
            restore_drills.RestoreDrillRequest(config_id=1), None, db,
            SimpleNamespace(role=UserRole.admin)))
    assert exc.value.status_code == 409
    db.execute.assert_not_awaited()


def test_missing_host_scope_refuses_before_mutation():
    db = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = None
    db.execute.return_value = result
    with pytest.raises(HTTPException) as exc:
        asyncio.run(cve.mark_patched(7, "CVE-2025-12345", db,
                                     SimpleNamespace(role=UserRole.operator)))
    assert exc.value.status_code == 404
    db.commit.assert_not_awaited()
