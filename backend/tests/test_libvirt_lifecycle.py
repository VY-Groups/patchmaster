"""Cold libvirt source validation and actual transient boot of a harmless fixture."""
import base64
import hashlib
import os
import uuid
import xml.etree.ElementTree as ET
from unittest.mock import MagicMock

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import kvm_disk_recovery as disk
import libvirt_lifecycle as lifecycle


def signer(canonical):
    key = Ed25519PrivateKey.generate()
    public = base64.b64encode(key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
    def sign(body):
        return {"body": body, "signature": base64.b64encode(key.sign(canonical(body))).decode()}
    return public, sign


def boot_sector(marker):
    # Minimal x86 BIOS fixture: initialize COM1 and emit a fixed serial line.
    code = bytearray()
    for port, value in ((0x3fb, 0x80), (0x3f8, 1), (0x3f9, 0), (0x3fb, 3)):
        code += bytes([0xba, port & 255, port >> 8, 0xb0, value, 0xee])
    for value in (marker + "\r\n").encode("ascii"):
        code += bytes.fromhex("bafd03eca82074fb baf803 b0") + bytes([value, 0xee])
    code += bytes.fromhex("faf4ebfd")
    assert len(code) <= 510
    return bytes(code).ljust(510, b"\x00") + b"\x55\xaa" + bytes(1024 * 1024 - 512)


def test_source_scope_and_remote_uri_refused(tmp_path):
    body = {"execution_id": "a" * 32, "domain_type": "qemu", "memory_mib": 256, "vcpus": 1}
    source = tmp_path / "source.raw"
    raw = lifecycle.domain_xml(body, str(source), str(tmp_path / "serial"), image_format="raw")
    capture = {"vm_uuid": str(uuid.UUID(hex=body["execution_id"])),
               "inactive_xml_sha256": hashlib.sha256(raw).hexdigest()}
    assert lifecycle._source_path(raw, capture, str(tmp_path)) == str(source)
    tree = ET.fromstring(raw)
    ET.SubElement(tree.find("devices"), "hostdev")
    changed = ET.tostring(tree)
    with pytest.raises(ValueError):
        lifecycle._source_path(changed, {**capture, "inactive_xml_sha256": hashlib.sha256(changed).hexdigest()}, str(tmp_path))
    with pytest.raises(ValueError, match="local"):
        lifecycle._virsh("qemu+ssh://other/system", "list")


def test_active_source_refused_before_copy(monkeypatch):
    runner = MagicMock(return_value=b"running\n")
    monkeypatch.setattr(lifecycle, "_virsh", runner)
    with pytest.raises(ValueError, match="shut off"):
        lifecycle._cold_xml("qemu:///session", {"vm_uuid": str(uuid.uuid4())})
    runner.assert_called_once()


def test_real_libvirt_cold_capture_and_isolated_guest_boot(tmp_path):
    uri = os.environ.get("PM_TEST_LIBVIRT_URI")
    if not uri:
        if os.environ.get("PM_REQUIRE_LIBVIRT_RECOVERY") == "1":
            pytest.fail("Mandatory libvirt session unavailable")
        pytest.skip("Dedicated libvirt session required")
    public, sign = signer(lifecycle.canonical)
    disk_public, sign_disk = signer(disk.canonical)
    source_id, backup_id, restore_id = uuid.uuid4().hex, uuid.uuid4().hex, uuid.uuid4().hex
    source_uuid = str(uuid.UUID(hex=source_id))
    marker = "PM_RECOVERY_BOOT_VERIFIED"
    raw = boot_sector(marker)
    source_dir, backup_dir, recovery_dir = (tmp_path / n for n in ("source", "backup", "recovery"))
    for directory in (source_dir, backup_dir, recovery_dir):
        directory.mkdir(mode=0o700)
    source = source_dir / "source.raw"
    source.write_bytes(raw)
    source_config = {"execution_id": source_id, "domain_type": "qemu", "memory_mib": 256, "vcpus": 1}
    xml = source_dir / "fixture.xml"
    xml.write_bytes(lifecycle.domain_xml(source_config, str(source), str(source_dir / "serial"), image_format="raw"))
    try:
        lifecycle._virsh(uri, "define", str(xml), "--validate")
        actual_xml = lifecycle._virsh(uri, "dumpxml", source_uuid, "--inactive", readonly=True)
        capture = {"version": 1, "operation": "capture", "agent_id": "source", "execution_id": backup_id,
                   "issued_at": 100, "expires_at": 200, "vm_uuid": source_uuid,
                   "inactive_xml_sha256": hashlib.sha256(actual_xml).hexdigest(), "disk_size": len(raw)}
        report = lifecycle.capture_vm(sign(capture), str(source_dir), str(backup_dir),
                                      identity="source", public_key=public, uri=uri, now=150)
        assert report["cold_disk_verified"] and report["artifact_sha256"] == hashlib.sha256(raw).hexdigest()
        assert lifecycle._virsh(uri, "domstate", source_uuid, readonly=True).strip() == b"shut off"
        disk_body = {"version": 1, "execution_id": restore_id, "source_agent_id": "source",
                     "target_agent_id": "target", "artifact_sha256": report["artifact_sha256"],
                     "artifact_size": report["artifact_size"], "issued_at": 100, "expires_at": 200}
        boot = {"version": 1, "operation": "boot", "agent_id": "target", "execution_id": restore_id,
                "issued_at": 100, "expires_at": 200, "source_agent_id": "source",
                "disk_permit_sha256": hashlib.sha256(disk.canonical(disk_body)).hexdigest(),
                "domain_type": "qemu", "memory_mib": 256, "vcpus": 1, "boot_marker": marker}
        result = lifecycle.boot_recovery(sign(boot), sign_disk(disk_body),
                                         str(backup_dir / backup_id / "source.raw"), str(recovery_dir),
                                         identity="target", public_key=public, disk_public_key=disk_public,
                                         uri=uri, now=150)
        assert result["vm_boot_verified"] and result["transient_guest_removed"]
        assert result["application_health_verified"] is False and result["independent_acceptance"] is False
        assert not lifecycle._domain_exists(uri, str(uuid.UUID(hex=restore_id)))
        assert source.read_bytes() == raw
    finally:
        # The disposable source fixture was never powered on.
        if lifecycle._domain_exists(uri, source_uuid):
            lifecycle._virsh(uri, "undefine", source_uuid)
