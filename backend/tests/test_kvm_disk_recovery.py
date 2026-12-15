"""Signed raw disk recovery with a real QEMU image acceptance check."""
import base64
import hashlib
import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import kvm_disk_recovery as recovery

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX disk worker")


@pytest.fixture
def fixture(tmp_path):
    key = Ed25519PrivateKey.generate()
    public = base64.b64encode(key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
    raw = b"fixture" + bytes(1024 * 1024 - 7)
    artifact = tmp_path / "source.raw"
    artifact.write_bytes(raw)
    output = tmp_path / "out"
    output.mkdir(mode=0o700)
    body = {"version": 1, "execution_id": "a" * 32, "source_agent_id": "source",
            "target_agent_id": "target", "artifact_sha256": hashlib.sha256(raw).hexdigest(),
            "artifact_size": len(raw), "issued_at": 100, "expires_at": 200}
    def sign(value):
        return {"body": value, "signature": base64.b64encode(key.sign(recovery.canonical(value))).decode()}
    return body, sign, public, artifact, output


def test_unverified_disk_never_reaches_qemu(monkeypatch, fixture):
    body, sign, public, artifact, output = fixture
    runner = MagicMock()
    monkeypatch.setattr(recovery, "_run", runner)
    args = dict(identity="target", public_key=public, now=150)
    with pytest.raises(ValueError):
        recovery.recover_disk(sign({**body, "source_agent_id": "target"}), str(artifact), str(output), **args)
    artifact.write_bytes(bytes(body["artifact_size"]))
    with pytest.raises(ValueError, match="integrity"):
        recovery.recover_disk(sign(body), str(artifact), str(output), **args)
    runner.assert_not_called()


def test_real_qemu_disk_content_and_replay(fixture):
    if not Path(recovery.QEMU_IMG).is_file():
        if os.environ.get("PM_REQUIRE_QEMU_RECOVERY") == "1":
            pytest.fail("Required QEMU image utility unavailable")
        pytest.skip("QEMU image utility unavailable")
    body, sign, public, artifact, output = fixture
    args = dict(identity="target", public_key=public, now=150)
    report = recovery.recover_disk(sign(body), str(artifact), str(output), **args)
    assert report["disk_content_verified"] is True
    assert report["vm_boot_verified"] is False
    assert report["independent_acceptance"] is False
    assert (output / body["execution_id"] / "recovered.qcow2").is_file()
    with pytest.raises(FileExistsError):
        recovery.recover_disk(sign(body), str(artifact), str(output), **args)
