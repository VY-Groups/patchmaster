"""Signed transfer is non-destructive and distinct from execution."""
import hashlib
import io

import pytest

import agent.agent as agent
from agent.agent_parts.artifact_execution import distribute_artifact


def test_verified_distribution_refuses_tamper_and_overwrite(monkeypatch, tmp_path):
    monkeypatch.setattr(agent, "OFFLINE_DIR", str(tmp_path))
    raw = b"fixture artifact"
    item = {"name": "sample.deb", "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
    payload = {"execution_id": "a" * 32, "artifacts": [item]}
    with pytest.raises(ValueError):
        distribute_artifact(payload, item["name"], io.BytesIO(b"x" * len(raw)), grant_valid=lambda: True)
    assert not (tmp_path / item["name"]).exists()
    with pytest.raises(ValueError):
        distribute_artifact(payload, item["name"], io.BytesIO(raw), grant_valid=lambda: False)
    receipt = distribute_artifact(payload, item["name"], io.BytesIO(raw), grant_valid=lambda: True)
    assert receipt["verified"] is True
    assert distribute_artifact(payload, item["name"], io.BytesIO(raw), grant_valid=lambda: True) == receipt
    (tmp_path / item["name"]).write_bytes(b"different")
    with pytest.raises(ValueError):
        distribute_artifact(payload, item["name"], io.BytesIO(raw), grant_valid=lambda: True)
    assert (tmp_path / item["name"]).read_bytes() == b"different"
