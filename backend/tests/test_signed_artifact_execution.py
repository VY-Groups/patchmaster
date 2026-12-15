"""Verify exact bytes, no wildcard install, and shared storage admission."""
import hashlib
from pathlib import Path
from unittest.mock import MagicMock

import pytest

import agent.agent as agent
from agent.agent_parts.artifact_execution import run_verified_artifacts, validate_payload


def test_artifact_staging_refuses_changed_bytes(monkeypatch, tmp_path):
    state = tmp_path / "state"
    inbox = tmp_path / "inbox"
    state.mkdir()
    inbox.mkdir()
    monkeypatch.setattr(agent, "STATE_DIR", str(state))
    monkeypatch.setattr(agent, "OFFLINE_DIR", str(inbox))
    raw = b"test package fixture"
    (inbox / "sample.deb").write_bytes(raw)
    payload = {"execution_id": "a" * 32, "artifacts": [
        {"name": "sample.deb", "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
    ]}
    def install(paths, snapshot, rollback, reboot, script):
        assert snapshot is True and rollback is True and reboot is False and script is None
        assert Path(paths[0]).read_bytes() == raw
        assert Path(paths[0]).parent.parent == state
        return {"success": True}
    worker = MagicMock(side_effect=install)
    assert run_verified_artifacts(payload, worker)["success"]
    worker.assert_called_once()
    (inbox / "sample.deb").write_bytes(b"x" * len(raw))
    assert not run_verified_artifacts(payload, worker)["success"]
    worker.assert_called_once()


@pytest.mark.parametrize("artifacts", [[], [{"name": "../bad.deb", "size": 1, "sha256": "a" * 64}],
    [{"name": "bad.sh", "size": 1, "sha256": "a" * 64}]])
def test_invalid_artifact_sets_rejected(artifacts):
    with pytest.raises(ValueError):
        validate_payload({"execution_id": "b" * 32, "artifacts": artifacts})


def test_artifact_storage_mutation_refused_when_fenced(monkeypatch, tmp_path):
    monkeypatch.setattr(agent, "STATE_DIR", str(tmp_path))
    monkeypatch.setattr(agent, "JOB_STATUS", {"state": "idle"})
    monkeypatch.setattr(agent, "_load_valid_tokens", lambda: ["fixture-token"])
    (tmp_path / "patch-execution.active").write_text("{}")
    client = agent.app.test_client()
    headers = {"Authorization": "Bearer fixture-token"}
    for route in ("/offline/upload", "/offline/clear", "/snapshot/create", "/snapshot/delete", "/cleanup"):
        assert client.post(route, headers=headers).status_code == 409


def test_install_exception_is_not_reported_as_read_only(monkeypatch, tmp_path):
    monkeypatch.setattr(agent, "STATE_DIR", str(tmp_path))
    monkeypatch.setattr(agent, "OFFLINE_DIR", str(tmp_path))
    raw = b"fixture"
    (tmp_path / "sample.deb").write_bytes(raw)
    payload = {"execution_id": "c" * 32, "artifacts": [
        {"name": "sample.deb", "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
    ]}
    result = run_verified_artifacts(payload, MagicMock(side_effect=OSError("uncertain install")))
    assert result["success"] is False
    assert result["execution_performed"] is True
