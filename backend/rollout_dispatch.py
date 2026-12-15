"""Durable rollout dispatch. Never automatically replay a claimed operation."""
import asyncio
import logging
import uuid
from datetime import datetime, timezone

from sqlalchemy import select, or_

import database
from models.db_models import RingRolloutRun, RingRolloutStatus

logger = logging.getLogger("patchmaster.rollout_dispatch")


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def stage_dispatch(run, requested_by: str, note: str) -> dict:
    """Persist in the same transaction as launch or approval."""
    run.queue_job_id = uuid.uuid4().hex
    run.dispatch_state = "queued"
    run.dispatch_claimed_at = None
    run.dispatch_finished_at = None
    return {"id": run.queue_job_id, "op_type": "ring_rollout.run",
            "status": "pending", "requested_by": requested_by,
            "payload": {"run_id": run.id, "policy_id": run.policy_id, "note": note},
            "requested_at": now().isoformat() + "Z"}


async def claim_next(session) -> tuple[int, str] | None:
    row = (await session.execute(select(RingRolloutRun).where(
        RingRolloutRun.dispatch_state == "queued",
        RingRolloutRun.status == RingRolloutStatus.pending,
    ).order_by(RingRolloutRun.id).limit(1).with_for_update(skip_locked=True))).scalar_one_or_none()
    if row is None:
        await session.commit()
        return None
    row.dispatch_state = "active"
    row.dispatch_claimed_at = now()
    claim = (row.id, row.queue_job_id)
    await session.commit()
    return claim


TERMINAL_STATUSES = {
    RingRolloutStatus.success, RingRolloutStatus.failed, RingRolloutStatus.held,
    RingRolloutStatus.canceled, RingRolloutStatus.rolled_back,
}


def _finalize_committed_state(row, outcome: str) -> bool:
    summary = row.summary or {}
    if summary.get("inflight_ring") or summary.get("dispatch_reconciliation_required"):
        row.dispatch_state = "uncertain"
        row.summary = {**summary, "dispatch_reconciliation_required": True}
    elif row.status == RingRolloutStatus.pending and summary.get("awaiting_approval"):
        row.dispatch_state = "waiting"
    elif row.status in TERMINAL_STATUSES:
        row.dispatch_state = "terminal"
    elif outcome == "uncertain":
        row.dispatch_state = "uncertain"
        row.summary = {**summary, "dispatch_reconciliation_required": True}
    else:
        return False
    row.dispatch_finished_at = now()
    return True


async def finish_claim(session, run_id: int, claim_id: str, outcome: str) -> bool:
    row = await session.get(RingRolloutRun, run_id, with_for_update=True)
    if row is None or row.queue_job_id != claim_id or row.dispatch_state != "active":
        await session.rollback()
        return False
    if not _finalize_committed_state(row, outcome):
        _finalize_committed_state(row, "uncertain")
    await session.commit()
    return True


async def reconcile_committed_claims(session) -> int:
    """Repair only metadata for already committed terminal/approval states.

    Never infer that a running worker died from elapsed time, never requeue a
    claimed operation, and never mark outstanding remote jobs successful.
    """
    rows = (await session.execute(select(RingRolloutRun).where(
        RingRolloutRun.dispatch_state == "active",
        or_(RingRolloutRun.status.in_(TERMINAL_STATUSES),
            RingRolloutRun.status == RingRolloutStatus.pending),
    ).order_by(RingRolloutRun.id).limit(100).with_for_update(skip_locked=True))).scalars().all()
    repaired = 0
    for row in rows:
        if row.status == RingRolloutStatus.pending and not (row.summary or {}).get("awaiting_approval"):
            # A worker may have just claimed it and not yet begun execution.
            continue
        if _finalize_committed_state(row, "reconcile"):
            repaired += 1
    await session.commit()
    return repaired


async def dispatch_once() -> bool:
    from api.ring_rollout import _execute_rollout_run

    async with database.async_session() as db:
        claim = await claim_next(db)
    if claim is None:
        return False
    run_id, claim_id = claim
    try:
        result = await _execute_rollout_run(run_id, claim_id=claim_id)
        outcome = str(result.get("status", "uncertain"))
    except asyncio.CancelledError:
        # A committed claim survives shutdown. Remote effects may be active.
        raise
    except Exception:
        logger.exception("Rollout dispatch interrupted run=%s", run_id)
        outcome = "uncertain"
    async with database.async_session() as db:
        await finish_claim(db, run_id, claim_id, outcome)
    return True


async def dispatch_loop():
    if not database.get_database_url() or database._engine_is_mock:
        return
    while True:
        try:
            async with database.async_session() as db:
                await reconcile_committed_claims(db)
            if not await dispatch_once():
                await asyncio.sleep(2)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Durable rollout dispatch failed")
            await asyncio.sleep(5)
