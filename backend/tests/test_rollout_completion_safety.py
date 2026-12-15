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


def _scope_fixture():
    from models.db_models import PatchAction
    run = SimpleNamespace(id=5, policy_id=1, action=PatchAction.install, dry_run=False,
                          request_payload={"policy_digest": "policy-fixture", "packages": ["package-a"],
                                           "hold_packages": []})
    host = SimpleNamespace(id=7, ip="192.0.2.7", tenant_id=None,
                           agent_id="fixture-agent", os="Ubuntu", management_mode="agent")
    return run, host


def test_approval_scope_binds_host_identity_and_operation():
    run, host = _scope_fixture()
    scope = rr._approval_scope(run, 0, [host])
    approval = {"scope": scope, "digest": rr._scope_digest(scope)}
    assert rr._scope_matches(run, 0, [host], approval)
    assert not rr._scope_matches(run, 1, [host], approval)
    assert not rr._scope_matches(run, 0, [], approval)
    assert not rr._scope_matches(run, 0, [host], None)
    for field, value in (("ip", "192.0.2.8"), ("tenant_id", 8),
                         ("agent_id", "replacement"), ("management_mode", "agentless")):
        original = getattr(host, field)
        setattr(host, field, value)
        assert not rr._scope_matches(run, 0, [host], approval)
        setattr(host, field, original)
    run.request_payload["packages"] = ["package-b"]
    assert not rr._scope_matches(run, 0, [host], approval)


def test_approval_cannot_expand_host_set():
    run, host = _scope_fixture()
    scope = rr._approval_scope(run, 0, [host])
    other = SimpleNamespace(**{**vars(host), "id": 8})
    assert not rr._scope_matches(run, 0, [host, other], {"digest": rr._scope_digest(scope)})


def test_lock_execution_hosts_refuses_overlapping_patch_work(monkeypatch):
    _, host = _scope_fixture()
    host.is_online = True
    db = AsyncMock()
    locked = MagicMock()
    locked.scalars.return_value.all.return_value = [host]
    busy = MagicMock()
    busy.first.return_value = (7,)
    db.execute.side_effect = [locked, busy]
    license_check = MagicMock()
    monkeypatch.setattr(rr, "_ensure_patch_license_for_host", license_check)
    with pytest.raises(ValueError, match="active patch work"):
        asyncio.run(rr._lock_execution_hosts(db, [host]))
    license_check.assert_not_called()


def test_lock_execution_hosts_requires_license(monkeypatch):
    _, host = _scope_fixture()
    host.is_online = True
    db = AsyncMock()
    locked = MagicMock()
    locked.scalars.return_value.all.return_value = [host]
    busy = MagicMock()
    busy.first.return_value = None
    db.execute.side_effect = [locked, busy]
    monkeypatch.setattr(rr, "_ensure_patch_license_for_host",
                        MagicMock(side_effect=HTTPException(403, "invalid license")))
    with pytest.raises(HTTPException):
        asyncio.run(rr._lock_execution_hosts(db, [host]))


@pytest.mark.parametrize("bad_post", [
    [{"type": "not-a-real-gate"}], [{"type": []}], "not-a-list",
    [{"type": "host_reachable", "timeout_seconds": 0}],
    [{"type": "host_reachable", "severity": []}],
])
def test_invalid_post_gate_prevents_any_job_admission(monkeypatch, bad_post):
    policy = SimpleNamespace(
        id=1, is_enabled=True, target_os_family="linux", guardrails={},
        rings=[{"name": "canary"}, {"name": "later", "gates": {"post": bad_post}}],
        rollout_config={"gates": {"pre": [{"type": "host_reachable"}]}},
    )
    run = SimpleNamespace(
        id=1, policy_id=1, dry_run=False, queue_job_id="claim", dispatch_state="active",
        status=RingRolloutStatus.pending, summary={},
        request_payload={"policy_digest": rr._policy_digest(policy)},
    )
    session = AsyncMock()
    session.get.side_effect = [run, policy]
    session.add = MagicMock()
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=session)
    cm.__aexit__ = AsyncMock(return_value=None)
    monkeypatch.setattr(rr, "async_session", lambda: cm)
    resolve = AsyncMock()
    monkeypatch.setattr(rr, "_resolve_ring_hosts", resolve)
    result = asyncio.run(rr._execute_rollout_run(1, claim_id="claim"))
    assert result["error"] == "invalid_gate_configuration"
    assert run.status == RingRolloutStatus.held
    session.add.assert_not_called()
    session.flush.assert_not_awaited()
    resolve.assert_not_awaited()
    session.commit.assert_awaited_once()


def test_invalid_global_post_gate_cannot_be_hidden_by_ring_override():
    with pytest.raises(ValueError):
        rr._validate_rollout_gates(
            {"gates": {"post": [{"type": "unknown"}]}},
            [{"gates": {"post": []}}],
        )


def test_launch_rejects_invalid_gate_before_persisting_dispatch():
    db = AsyncMock()
    db.add = MagicMock()
    db.get.return_value = SimpleNamespace(
        is_enabled=True, rings=[{"name": "canary"}],
        rollout_config={"gates": {"post": [{"type": "unknown"}]}},
    )
    with pytest.raises(HTTPException) as exc:
        asyncio.run(rr.launch_rollout(1, rr.RingRolloutLaunchRequest(), None, db, None))
    assert exc.value.status_code == 422
    db.add.assert_not_called()
    db.flush.assert_not_awaited()
    db.commit.assert_not_awaited()
