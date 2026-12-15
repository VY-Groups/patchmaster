"""Durable dispatcher regression tests."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from models.db_models import RingRolloutStatus
import rollout_dispatch as rd


def _row(**kwargs):
    values = dict(id=7, policy_id=1, queue_job_id="", dispatch_state=None,
                  dispatch_claimed_at=None, dispatch_finished_at=None,
                  status=RingRolloutStatus.pending, summary={})
    values.update(kwargs)
    return SimpleNamespace(**values)


def test_stage_claim_and_approval_resume():
    row = _row()
    first = rd.stage_dispatch(row, "requester", "launch")
    assert first["id"] == row.queue_job_id and row.dispatch_state == "queued"
    db = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = row
    db.execute.return_value = result
    assert asyncio.run(rd.claim_next(db)) == (7, first["id"])
    assert row.dispatch_state == "active"
    db.commit.assert_awaited_once()
    row.summary = {"awaiting_approval": {"ring_index": 0}}
    db.get.return_value = row
    assert asyncio.run(rd.finish_claim(db, 7, first["id"], "awaiting_approval"))
    assert row.dispatch_state == "waiting"
    second = rd.stage_dispatch(row, "approver", "approval_resume")
    assert first["id"] != second["id"]
    assert not asyncio.run(rd.finish_claim(db, 7, first["id"], "success"))
    assert row.dispatch_state == "queued"


def test_claim_queries_only_queued_and_skips_locked():
    db = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = None
    db.execute.return_value = result
    assert asyncio.run(rd.claim_next(db)) is None
    from sqlalchemy.dialects import postgresql
    query = db.execute.await_args.args[0]
    sql = str(query.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "FOR UPDATE SKIP LOCKED" in sql
    assert "dispatch_state = 'queued'" in sql


def test_uncertain_run_is_not_requeued():
    row = _row(queue_job_id="claim", dispatch_state="active", status=RingRolloutStatus.running)
    db = AsyncMock()
    db.get.return_value = row
    assert asyncio.run(rd.finish_claim(db, 7, "claim", "uncertain"))
    assert row.dispatch_state == "uncertain"
    assert row.status == RingRolloutStatus.running
    assert row.summary["dispatch_reconciliation_required"] is True


def test_success_requires_durable_terminal_run_status():
    db = AsyncMock()
    row = _row(queue_job_id="claim", dispatch_state="active", status=RingRolloutStatus.success)
    db.get.return_value = row
    assert asyncio.run(rd.finish_claim(db, 7, "claim", "success"))
    assert row.dispatch_state == "terminal"


def test_terminal_with_inflight_work_remains_uncertain():
    row = _row(queue_job_id="claim", dispatch_state="active", status=RingRolloutStatus.held,
               summary={"inflight_ring": {"index": 0, "job_ids": [1]}})
    db = AsyncMock()
    db.get.return_value = row
    assert asyncio.run(rd.finish_claim(db, 7, "claim", "hold"))
    assert row.dispatch_state == "uncertain"
    assert row.summary["dispatch_reconciliation_required"] is True


def test_reconciliation_repairs_only_committed_states():
    waiting = _row(dispatch_state="active", summary={"awaiting_approval": {"ring_index": 0}})
    done = _row(dispatch_state="active", status=RingRolloutStatus.success)
    newly_claimed = _row(dispatch_state="active")
    uncertain = _row(dispatch_state="active", status=RingRolloutStatus.held,
                     summary={"inflight_ring": {"job_ids": [9]}})
    db = AsyncMock()
    result = MagicMock()
    result.scalars.return_value.all.return_value = [waiting, done, newly_claimed, uncertain]
    db.execute.return_value = result
    assert asyncio.run(rd.reconcile_committed_claims(db)) == 3
    assert [r.dispatch_state for r in (waiting, done, newly_claimed, uncertain)] == [
        "waiting", "terminal", "active", "uncertain"]


def test_real_run_refuses_stale_claim_before_policy_lookup(monkeypatch):
    from api import ring_rollout as rr
    row = _row(queue_job_id="new-claim", dispatch_state="active", dry_run=False)
    db = AsyncMock()
    db.get.return_value = row
    context = MagicMock()
    context.__aenter__ = AsyncMock(return_value=db)
    context.__aexit__ = AsyncMock(return_value=None)
    monkeypatch.setattr(rr, "async_session", lambda: context)
    result = asyncio.run(rr._execute_rollout_run(7, claim_id="old-claim"))
    assert result["status"] == "claim_refused"
    db.get.assert_awaited_once()
    db.commit.assert_not_awaited()
