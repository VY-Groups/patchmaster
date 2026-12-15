"""Genuine VHDX/VMDK conversions with byte-for-byte logical comparisons."""
import base64
import hashlib
import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import hypervisor_disk_adapters as adapters
import kvm_disk_recovery as qemu

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX image worker")


@pytest.fixture
def fixture(tmp_path):
    key = Ed25519PrivateKey.generate()
    public = base64.b64encode(key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
    raw = b"fixture" + bytes(8 * 1024 * 1024 - 7)
    artifact = tmp_path / "source.raw"
    artifact.write_bytes(raw)
    output = tmp_path / "out"
    output.mkdir(mode=0o700)
    body = {"version": 1, "execution_id": "a" * 32, "source_agent_id": "source",
            "target_agent_id": "target", "artifact_sha256": hashlib.sha256(raw).hexdigest(),
            "artifact_size": len(raw), "platform": "hyperv", "issued_at": 100, "expires_at": 200}
    def sign(value):
        return {"body": value, "signature": base64.b64encode(key.sign(adapters.canonical(value))).decode()}
    return body, sign, public, artifact, output


@pytest.mark.parametrize("platform,fmt", [("hyperv", "vhdx"), ("vmware", "vmdk")])
def test_real_native_disk_format_conversion(platform, fmt, fixture):
    if not Path(qemu.QEMU_IMG).is_file():
        if os.environ.get("PM_REQUIRE_QEMU_RECOVERY") == "1":
            pytest.fail("Required QEMU image utility unavailable")
        pytest.skip("QEMU image utility unavailable")
    body, sign, public, artifact, output = fixture
    body = {**body, "platform": platform}
    args = dict(identity="target", public_key=public, now=150)
    result = adapters.recover_disk(sign(body), str(artifact), str(output), **args)
    assert result["format"] == fmt and result["disk_content_verified"] is True
    assert result["native_hypervisor_import_verified"] is False and result["vm_boot_verified"] is False
    assert (output / body["execution_id"] / ("recovered." + fmt)).is_file()
    with pytest.raises(FileExistsError):
        adapters.recover_disk(sign(body), str(artifact), str(output), **args)


def test_invalid_format_and_corrupt_artifact_never_reach_qemu(monkeypatch, fixture):
    body, sign, public, artifact, output = fixture
    runner = MagicMock()
    monkeypatch.setattr(qemu, "_run", runner)
    args = dict(identity="target", public_key=public, now=150)
    with pytest.raises(ValueError):
        adapters.recover_disk(sign({**body, "platform": "unknown"}), str(artifact), str(output), **args)
    artifact.write_bytes(bytes(body["artifact_size"]))
    with pytest.raises(ValueError, match="integrity"):
        adapters.recover_disk(sign(body), str(artifact), str(output), **args)
    runner.assert_not_called()
