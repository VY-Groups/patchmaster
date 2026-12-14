"""Isolated backup artifact recovery never overwrites or claims a live restore."""
import hashlib
from unittest.mock import MagicMock

import agent.agent as agent
from agent.agent_parts.backup_recovery import recover_artifact


def test_recovery_checks_exact_bytes_and_never_overwrites(monkeypatch, tmp_path):
    inbox, output, state = (tmp_path / name for name in ("inbox", "out", "state"))
    for path in (inbox, output, state):
        path.mkdir()
    monkeypatch.setenv("PM_AGENT_BACKUP_RECOVERY_INBOX", str(inbox))
    monkeypatch.setenv("PM_AGENT_BACKUP_RECOVERY_OUTPUT", str(output))
    monkeypatch.setattr(agent, "STATE_DIR", str(state))
    raw = b"fixture backup"
    (inbox / "backup.zip").write_bytes(raw)
    payload = {"execution_id": "a" * 32, "config_id": 1, "backup_log_id": 2,
               "artifact": {"name": "backup.zip", "size": len(raw),
                            "sha256": hashlib.sha256(raw).hexdigest()}}
    bad = {**payload, "artifact": {**payload["artifact"], "sha256": "b" * 64}}
    assert not recover_artifact(bad)["success"]
    assert not list(output.iterdir())
    result = recover_artifact(payload)
    assert result["success"] and result["recovery_scope"] == "isolated_artifact_copy"
    assert (output / payload["execution_id"] / "backup.zip").read_bytes() == raw
    assert not recover_artifact(payload)["success"]
    assert (output / payload["execution_id"] / "backup.zip").read_bytes() == raw


def test_unsigned_legacy_backup_restore_is_refused(monkeypatch):
    monkeypatch.setattr(agent, "_load_valid_tokens", lambda: ["fixture"])
    worker = MagicMock()
    monkeypatch.setattr(agent, "run_async_job", worker)
    response = agent.app.test_client().post("/backup/restore", json={
        "source_path": "/backup", "target_path": "/production"
    }, headers={"Authorization": "Bearer fixture"})
    assert response.status_code == 409
    worker.assert_not_called()
