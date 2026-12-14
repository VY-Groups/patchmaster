"""Prevent unverified promotion and unsafe approval scope changes."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from api import ring_rollout as rr
from models.db_models import JobStatus, RingRolloutStatus


def _rows(values):
    result = MagicMock()
    result.all.return_value = values
    return result


def test_wait_for_real_job_completion(monkeypatch):
    session = AsyncMock()
    session.execute.side_effect = [_rows([(1, JobStatus.running), (2, JobStatus.success)]),
                                   _rows([(1, JobStatus.success), (2, JobStatus.success)])]
    monkeypatch.setattr(rr.asyncio, "sleep", AsyncMock())
    result = asyncio.run(rr._await_ring_jobs(session, [1, 2], 30))
    assert result["ok"]
    assert session.execute.await_count == 2


@pytest.mark.parametrize("rows,reason", [
    ([(1, JobStatus.success)], "missing_job_result"),
    ([(1, JobStatus.failed), (2, JobStatus.success)], "unsuccessful_job"),
    ([(1, JobStatus.rolled_back), (2, JobStatus.success)], "unsuccessful_job"),
])
def test_missing_or_failed_job_blocks_promotion(rows, reason):
    session = AsyncMock()
    session.execute.return_value = _rows(rows)
    assert asyncio.run(rr._await_ring_jobs(session, [1, 2], 30)) == {"ok": False, "reason": reason}


def test_pending_job_timeout_blocks_promotion(monkeypatch):
    session = AsyncMock()
    session.execute.return_value = _rows([(1, JobStatus.pending)])
    # Use a local time namespace; do not change asyncio's clock.
    monkeypatch.setattr(rr, "time", SimpleNamespace(monotonic=iter([0, 2]).__next__))
    assert asyncio.run(rr._await_ring_jobs(session, [1], 1))["reason"] == "job_completion_timeout"


def test_invalid_selector_and_percentage_never_expand_scope():
    for value in ("bad", 0, 101, True):
        with pytest.raises(ValueError):
            rr._normalize_percent(value)
    for value in (["bad"], [0], [True], "1"):
        with pytest.raises(ValueError):
            rr._selector_ids(value)
    assert rr._selector_ids([1, 2]) == [1, 2]


def test_policy_digest_changes_when_scope_changes():
    policy = SimpleNamespace(target_os_family="linux", rings=[{"selector": {"host_ids": [1]}}],
                             guardrails={}, rollout_config={})
    original = rr._policy_digest(policy)
    policy.rings[0]["selector"]["host_ids"] = [2]
    assert rr._policy_digest(policy) != original


def test_requester_cannot_approve_own_rollout():
    db = AsyncMock()
    db.get.return_value = SimpleNamespace(
        status=RingRolloutStatus.pending, dispatch_state="waiting", requested_by="requester",
        summary={"awaiting_approval": {"ring_index": 0}})
    with pytest.raises(HTTPException) as exc:
        asyncio.run(rr.approve_rollout_checkpoint(
            1, rr.RingApprovalDecisionRequest(note="approve"), None, db,
            SimpleNamespace(username="requester")))
    assert exc.value.status_code == 403
    db.commit.assert_not_awaited()


def test_invalid_health_threshold_blocks_host():
    host = SimpleNamespace(is_online=True, compliance_score=100, cve_count=0)
    assert not rr._health_gate_for_host(host, {"health": {"min_compliance_score": "NaN"}})[0]
    assert not rr._health_gate_for_host(host, {"health": {"max_cve_count": "invalid"}})[0]
