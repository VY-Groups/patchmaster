"""Job API authorization and truthful state regression tests."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from api import jobs_v2 as jobs
from models.db_models import PatchJob, UserRole, JobStatus


def test_non_admin_job_queries_exclude_tenant_assigned_hosts():
    operator = SimpleNamespace(role=UserRole.operator)
    query = select(PatchJob).where(jobs._job_scope(operator))
    sql = str(query.compile(dialect=postgresql.dialect()))
    assert "hosts.tenant_id IS NULL" in sql


def test_legacy_rollback_is_refused_before_mutation():
    job = SimpleNamespace(status=JobStatus.success)
    db = AsyncMock()
    db.add = MagicMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = job
    db.execute.return_value = result
    with pytest.raises(HTTPException) as exc:
        asyncio.run(jobs.rollback_job(7, db, SimpleNamespace(role=UserRole.admin)))
    assert exc.value.status_code == 409
    assert job.status == JobStatus.success
    db.add.assert_not_called()
    db.commit.assert_not_awaited()


def test_status_read_does_not_modify_pending_job(monkeypatch):
    get = AsyncMock(return_value={"status": "pending"})
    monkeypatch.setattr(jobs, "get_job", get)
    db = AsyncMock()
    user = SimpleNamespace(role=UserRole.viewer)
    assert asyncio.run(jobs.get_job_status(7, db, user))["status"] == "pending"
    get.assert_awaited_once_with(7, db=db, user=user)
    db.commit.assert_not_awaited()


def test_invalid_license_cannot_authorize_patch(monkeypatch):
    monkeypatch.setattr(jobs, "get_license_info", lambda: {
        "valid": False, "activated": True, "expired": False, "features": ["linux_patching"]})
    with pytest.raises(HTTPException) as exc:
        jobs._ensure_patch_license_for_host(SimpleNamespace(os="Ubuntu"))
    assert exc.value.status_code == 403
