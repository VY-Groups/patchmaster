"""Queue safety: active work is retained and rollout outcomes are truthful."""
import asyncio
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from api import ops_queue as oq


@pytest.fixture
def isolated(monkeypatch):
    monkeypatch.setattr(oq, "_OPS_JOBS", {})
    monkeypatch.setattr(oq, "_OPS_RUNNERS", {})
    monkeypatch.setattr(oq, "_OPS_WORKERS", [])
    monkeypatch.setattr(oq, "_OPS_QUEUE", asyncio.Queue())
    monkeypatch.setattr(oq, "_OPS_LOCK", asyncio.Lock())
    monkeypatch.setattr(oq, "_MAX_OPS_RECORDS", 2)
    monkeypatch.setattr(oq, "ensure_ops_queue_started", lambda: None)


def test_capacity_never_drops_pending_work(isolated):
    async def exercise():
        first = await oq.enqueue_operation("test", {}, AsyncMock())
        second = await oq.enqueue_operation("test", {}, AsyncMock())
        with pytest.raises(HTTPException) as exc:
            await oq.enqueue_operation("test", {}, AsyncMock())
        assert exc.value.status_code == 503
        assert set(oq._OPS_JOBS) == {first["id"], second["id"]}
        assert set(oq._OPS_RUNNERS) == {first["id"], second["id"]}
        oq._OPS_JOBS[first["id"]]["status"] = "success"
        third = await oq.enqueue_operation("test", {}, AsyncMock())
        assert set(oq._OPS_JOBS) == {second["id"], third["id"]}
    asyncio.run(exercise())


@pytest.mark.parametrize("status,expected", [
    ("success", "success"), ("hold", "held"), ("awaiting_approval", "awaiting_approval"),
    ("failed", "failed"), ("rollback", "failed"), ("missing_run", "failed"),
    ("not_runnable", "failed"), (None, "failed"),
])
def test_rollout_queue_outcome(status, expected):
    assert oq._completion_status("ring_rollout.run", {"status": status}) == expected


def test_worker_records_held_outcome(isolated):
    async def exercise():
        job = await oq.enqueue_operation("ring_rollout.run", {}, AsyncMock(return_value={"status": "hold"}))
        worker = asyncio.create_task(oq._ops_worker_loop("test"))
        try:
            await asyncio.wait_for(oq._OPS_QUEUE.join(), timeout=2)
            assert oq._OPS_JOBS[job["id"]]["status"] == "held"
        finally:
            worker.cancel()
            with pytest.raises(asyncio.CancelledError):
                await worker
    asyncio.run(exercise())
