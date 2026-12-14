"""Agent patch-worker safety regression tests; no real patch commands."""
from pathlib import Path
from unittest.mock import MagicMock
import threading

import pytest

import agent.agent as agent
from agent.agent_parts import executor


def test_dry_run_does_not_call_mutating_package_operations(monkeypatch):
    manager = MagicMock()
    monkeypatch.setattr(agent, "pkg_mgr", manager)
    snapshot = MagicMock()
    monkeypatch.setattr(agent, "_create_snapshot", snapshot)
    result = executor._run_patch_task(["sample"], [], True, True, True)
    assert result["success"] is True
    assert result["plan_only"] is True
    assert result["execution_performed"] is False
    assert not manager.mock_calls
    snapshot.assert_not_called()


def test_required_snapshot_failure_refuses_install(monkeypatch):
    manager = MagicMock()
    monkeypatch.setattr(agent, "pkg_mgr", manager)
    monkeypatch.setattr(agent, "_create_snapshot", lambda name: {"success": False})
    result = executor._run_patch_task(["sample"], [], False, True, True)
    assert result["success"] is False
    assert result["execution_performed"] is False
    manager.install.assert_not_called()
    manager.refresh.assert_not_called()


def test_worker_admission_is_atomic_and_crash_fenced(monkeypatch, tmp_path):
    monkeypatch.setattr(agent, "STATE_DIR", str(tmp_path))
    monkeypatch.setattr(agent, "JOB_STATUS", {"state": "idle"})
    monkeypatch.setattr(agent, "record_job", MagicMock())
    entered = threading.Event()
    release = threading.Event()
    def work():
        entered.set()
        release.wait(5)
        return {"success": True}
    workers = []
    real_thread = threading.Thread
    def track_thread(*args, **kwargs):
        thread = real_thread(*args, **kwargs)
        workers.append(thread)
        return thread
    monkeypatch.setattr(agent.threading, "Thread", track_thread)
    try:
        assert agent.run_async_job("patch", work)[0]
        assert entered.wait(2)
        assert Path(tmp_path, "patch-execution.active").exists()
        assert not agent.run_async_job("patch", work)[0]
    finally:
        release.set()
        for worker in workers:
            worker.join(5)
    assert agent.JOB_STATUS["state"] == "success"
    assert not Path(tmp_path, "patch-execution.active").exists()
    Path(tmp_path, "patch-execution.active").write_text("{}")
    assert not agent.run_async_job("patch", work)[0]
    assert len(workers) == 1


@pytest.mark.parametrize("name", ["libssl-dev", "linux-image-generic", "python3.12", "foo_bar", "libstdc++6"])
def test_named_patch_accepts_real_package_names(monkeypatch, name):
    monkeypatch.setattr(agent, "_load_valid_tokens", lambda: ["test-token"])
    submit = MagicMock(return_value=(True, "started"))
    monkeypatch.setattr(agent, "run_async_job", submit)
    response = agent.app.test_client().post(
        "/patch/execute", json={"packages": [name], "dry_run": True},
        headers={"Authorization": "Bearer test-token"},
    )
    assert response.status_code == 200
    assert submit.call_args.args[2] == [name]


@pytest.mark.parametrize("name", ["foo]bar", "foo^bar", "foo\\bar", "-option", "foo;bar", "foo/bar"])
@pytest.mark.parametrize("field", ["packages", "hold"])
def test_named_patch_refuses_invalid_punctuation_without_dispatch(monkeypatch, name, field):
    monkeypatch.setattr(agent, "_load_valid_tokens", lambda: ["test-token"])
    submit = MagicMock()
    monkeypatch.setattr(agent, "run_async_job", submit)
    response = agent.app.test_client().post(
        "/patch/execute", json={field: [name], "dry_run": True},
        headers={"Authorization": "Bearer test-token"},
    )
    assert response.status_code == 400
    submit.assert_not_called()
