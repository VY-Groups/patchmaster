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


def test_shared_execution_fence_blocks_other_workers_after_restart(monkeypatch, tmp_path):
    monkeypatch.setattr(agent, "STATE_DIR", str(tmp_path))
    monkeypatch.setattr(agent, "JOB_STATUS", {"state": "idle"})
    Path(tmp_path, "patch-execution.active").write_text("{}")
    work = MagicMock()
    for job_type in ("offline_install", "software_install", "wsus_install", "reboot"):
        assert not agent.run_async_job(job_type, work)[0]
    work.assert_not_called()


def test_signed_package_recovery_is_host_bound_single_use(monkeypatch, tmp_path):
    import base64
    import time
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from agent.agent_parts import recovery_authorization as auth

    key = Ed25519PrivateKey.generate()
    pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    monkeypatch.setenv("PM_AGENT_RECOVERY_PUBLIC_KEY", base64.b64encode(pub).decode())
    monkeypatch.setenv("PM_AGENT_EXECUTION_ID", "fixture-host")
    monkeypatch.setattr(agent, "STATE_DIR", str(tmp_path))
    monkeypatch.setattr(agent, "JOB_STATUS", {"state": "idle"})
    monkeypatch.setattr(agent, "record_job", MagicMock())
    rollback = MagicMock(return_value={"success": True, "verified": True})
    monkeypatch.setattr(agent, "_rollback_snapshot", rollback)
    now = int(time.time())
    body = {"version": 1, "operation": "package_rollback", "agent_id": "fixture-host",
            "snapshot": "snap-one", "snapshot_sha256": "a" * 64, "nonce": "b" * 32,
            "issued_at": now - 1, "expires_at": now + 60}
    def sign(value):
        return {"body": value, "signature": base64.b64encode(key.sign(auth.canonical(value))).decode()}
    permit = sign(body)
    assert auth.recover_snapshot("snap-two", permit)[1] == 403
    assert auth.recover_snapshot("snap-one", sign({**body, "agent_id": "other"}))[1] == 403
    assert auth.recover_snapshot("snap-one", sign({**body, "issued_at": now - 100, "expires_at": now - 1}))[1] == 403
    rollback.assert_not_called()
    assert auth.recover_snapshot("snap-one", permit)[1] == 200
    rollback.assert_called_once_with("snap-one", expected_sha256="a" * 64)
    assert not Path(tmp_path, "patch-execution.active").exists()
    assert auth.recover_snapshot("snap-one", permit)[1] == 409
    rollback.assert_called_once()
    rollback.return_value = {"success": True, "verified": False}
    assert auth.recover_snapshot("snap-one", sign({**body, "nonce": "c" * 32}))[1] == 500
    assert Path(tmp_path, "patch-execution.active").exists()


def test_snapshot_digest_mismatch_prevents_package_manager_calls(monkeypatch, tmp_path):
    import json
    monkeypatch.setattr(agent, "SNAPSHOT_DIR", str(tmp_path))
    snap = tmp_path / "snap-one"
    snap.mkdir()
    (snap / "packages.json").write_text(json.dumps([{"name": "sample", "version": "1"}]))
    manager = MagicMock()
    monkeypatch.setattr(agent, "pkg_mgr", manager)
    result = agent._rollback_snapshot("snap-one", expected_sha256="0" * 64)
    assert result["success"] is False
    assert result["verified"] is False
    assert not manager.mock_calls


def test_signed_patch_grant_rejects_tamper_and_durable_replay(monkeypatch, tmp_path):
    import base64
    import time
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from agent.agent_parts import execution_authorization as auth

    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    monkeypatch.setenv("PM_AGENT_EXECUTION_PUBLIC_KEY", base64.b64encode(public).decode())
    monkeypatch.setenv("PM_AGENT_EXECUTION_ID", "test-host")
    monkeypatch.setattr(agent, "STATE_DIR", str(tmp_path))
    monkeypatch.setattr(agent, "JOB_STATUS", {"state": "idle"})
    monkeypatch.setattr(agent, "record_job", MagicMock())
    monkeypatch.setattr(agent, "_load_valid_tokens", lambda: ["test-token"])
    work = MagicMock(return_value={"success": True, "execution_performed": True})
    monkeypatch.setattr(executor, "_run_patch_task", work)
    workers = []
    real_thread = threading.Thread
    def track_thread(*args, **kwargs):
        thread = real_thread(*args, **kwargs)
        workers.append(thread)
        return thread
    monkeypatch.setattr(agent.threading, "Thread", track_thread)
    now = int(time.time())
    payload = {"packages": ["libssl-dev"], "execution_id": "a" * 32, "dry_run": False}
    body = {"version": 1, "operation": "patch", "agent_id": "test-host",
            "execution_id": payload["execution_id"], "requester_id": 1,
            "payload_sha256": auth.payload_hash(payload), "issued_at": now - 1,
            "expires_at": now + 60}
    grant = {"body": body, "signature": base64.b64encode(key.sign(auth.canonical(body))).decode()}
    client = agent.app.test_client()
    headers = {"Authorization": "Bearer test-token"}
    def send(data):
        return client.post("/patch/execute", json=data, headers=headers)
    assert send(payload).status_code == 403
    assert send({**payload, "packages": ["other"], "authorization": grant}).status_code == 403
    work.assert_not_called()
    assert send({**payload, "authorization": grant}).get_json()["execution_id"] == "a" * 32
    for worker in workers:
        worker.join(5)
    work.assert_called_once()
    assert (tmp_path / ("execution-used-" + "a" * 32)).exists()
    assert agent.JOB_STATUS["execution_id"] == "a" * 32
    monkeypatch.setattr(agent, "JOB_STATUS", {"state": "idle"})
    # Durable result retrieval does not depend on in-memory JOB_STATUS.
    result = auth.read_execution_result("a" * 32)
    assert result["state"] == "success"
    assert result["payload_sha256"] == body["payload_sha256"]
    assert result["host_fenced"] is False
    (tmp_path / "token").write_text("test-token", encoding="utf-8")
    route = "/job/executions/" + "a" * 32
    assert client.get(route).status_code == 401
    assert client.get(route, headers=headers).get_json()["state"] == "success"
    assert send({**payload, "authorization": grant}).status_code == 409
    work.assert_called_once()
