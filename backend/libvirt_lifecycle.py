"""Bounded cold libvirt backup and isolated transient guest boot.

Dedicated local maintenance/recovery accounts only. No remote URI, arbitrary
guest XML restoration, live snapshot, source shutdown, or production overwrite.
The operator must exclusively quiesce the source and disconnect recovery hosts.
"""
import base64
import hashlib
import json
import os
import re
import stat
import subprocess
import time
import uuid
import xml.etree.ElementTree as ET

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

import kvm_disk_recovery as disk

DOMAIN = b"PatchMaster/libvirt-cold-lifecycle/v1\x00"
IDENTITY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,99}")
ID = re.compile(r"[0-9a-f]{32}")
HASH = re.compile(r"[0-9a-f]{64}")
MARKER = re.compile(r"PM_RECOVERY_[A-Z0-9_]{8,64}")
VIRSH = "/usr/bin/virsh"
MAX_DISK = 100 * 1024**3
LOCAL_URIS = ("qemu:///session", "qemu:///system")


def canonical(body):
    return DOMAIN + json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def verify_permit(envelope, identity, public_key, now, operation):
    try:
        if not isinstance(envelope, dict) or set(envelope) != {"body", "signature"}:
            raise ValueError("Signed lifecycle permit required")
        body = envelope["body"]
        common = {"version", "operation", "agent_id", "execution_id", "issued_at", "expires_at"}
        extra = ({"vm_uuid", "inactive_xml_sha256", "disk_size"} if operation == "capture" else
                 {"source_agent_id", "disk_permit_sha256", "memory_mib", "vcpus", "boot_marker", "domain_type"})
        if operation not in ("capture", "boot") or not isinstance(body, dict) or set(body) != common | extra:
            raise ValueError("Invalid lifecycle permit schema")
        if (type(body["version"]) is not int or body["version"] != 1 or body["operation"] != operation
                or not isinstance(identity, str) or not IDENTITY.fullmatch(identity)
                or body["agent_id"] != identity or not isinstance(body["execution_id"], str)
                or not ID.fullmatch(body["execution_id"])
                or type(body["issued_at"]) is not int or type(body["expires_at"]) is not int
                or not body["issued_at"] <= now < body["expires_at"]
                or not 0 < body["expires_at"] - body["issued_at"] <= 3600):
            raise ValueError("Lifecycle authorization scope mismatch")
        if operation == "capture":
            if (not isinstance(body["vm_uuid"], str) or str(uuid.UUID(body["vm_uuid"])) != body["vm_uuid"]
                    or not isinstance(body["inactive_xml_sha256"], str) or not HASH.fullmatch(body["inactive_xml_sha256"])
                    or type(body["disk_size"]) is not int or not 0 < body["disk_size"] <= MAX_DISK
                    or body["disk_size"] % 512):
                raise ValueError("Invalid cold source identity")
        elif (not isinstance(body["source_agent_id"], str) or not IDENTITY.fullmatch(body["source_agent_id"])
              or body["source_agent_id"] == identity
              or not isinstance(body["disk_permit_sha256"], str) or not HASH.fullmatch(body["disk_permit_sha256"])
              or type(body["memory_mib"]) is not int or not 128 <= body["memory_mib"] <= 4096
              or type(body["vcpus"]) is not int or not 1 <= body["vcpus"] <= 4
              or not isinstance(body["boot_marker"], str) or not MARKER.fullmatch(body["boot_marker"])
              or body["domain_type"] not in ("qemu", "kvm")):
            raise ValueError("Invalid isolated guest specification")
        Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key, validate=True)).verify(
            base64.b64decode(envelope["signature"], validate=True), canonical(body))
        return body
    except (KeyError, TypeError, InvalidSignature, OverflowError, AttributeError):
        raise ValueError("Independent lifecycle authorization invalid") from None


def _virsh(uri, *argv, readonly=False):
    if uri not in LOCAL_URIS:
        raise ValueError("Only local libvirt connections permitted")
    cmd = [VIRSH, "--connect", uri]
    if readonly:
        cmd.append("--readonly")
    # Preserve only local session discovery; never inherit remote libvirt config.
    env = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "HOME": os.path.expanduser("~")}
    if uri == "qemu:///session" and os.environ.get("XDG_RUNTIME_DIR"):
        env["XDG_RUNTIME_DIR"] = os.environ["XDG_RUNTIME_DIR"]
    result = subprocess.run([*cmd, *argv], env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            timeout=60, check=False)
    if result.returncode != 0 or len(result.stdout) > 1024 * 1024:
        raise ValueError("Local libvirt operation failed")
    return result.stdout


def _xml(raw):
    # libvirt-produced XML only. Refuse document declarations and oversized data.
    if len(raw) > 1024 * 1024 or b"<!" in raw:
        raise ValueError("Unsupported domain XML")
    try:
        return ET.fromstring(raw)
    except ET.ParseError:
        raise ValueError("Invalid domain XML") from None


def _source_path(raw, body, disk_root):
    if hashlib.sha256(raw).hexdigest() != body["inactive_xml_sha256"]:
        raise ValueError("Source configuration changed")
    tree = _xml(raw)
    if tree.tag != "domain" or tree.findtext("uuid") != body["vm_uuid"]:
        raise ValueError("Source UUID mismatch")
    devices = tree.find("devices")
    if devices is None:
        raise ValueError("Domain devices unavailable")
    disks = devices.findall("disk")
    # First implementation: one plain, standalone raw image, no removable media,
    # host devices, persistent memory, external filesystems or firmware variables.
    if (len(disks) != 1 or devices.findall("hostdev") or devices.findall("filesystem")
            or devices.findall("memory") or devices.findall("tpm") or tree.find("os/nvram") is not None
            or tree.find("os/loader") is not None or tree.find("os/type") is None
            or tree.find("os/type").get("arch") != "x86_64"):
        raise ValueError("Unsupported cold VM configuration")
    entry = disks[0]
    source, driver = entry.find("source"), entry.find("driver")
    if (entry.get("device") != "disk" or entry.get("type") != "file" or source is None
            or set(source.attrib) != {"file"} or list(source)
            or driver is None or driver.get("type") != "raw"
            or entry.find("encryption") is not None
            or (entry.find("backingStore") is not None
                and (entry.find("backingStore").attrib or list(entry.find("backingStore"))))
            or entry.find("shareable") is not None):
        raise ValueError("Only a standalone nonshared raw disk is supported")
    path = source.get("file")
    root = os.path.realpath(disk_root)
    if (not path or not os.path.isabs(path) or os.path.realpath(path) != path
            or root != os.path.abspath(disk_root) or os.path.commonpath([root, path]) != root
            or path == root):
        raise ValueError("Source disk outside approved local storage")
    return path


def _private_root(output):
    if os.name != "posix":
        raise ValueError("Local POSIX recovery host required")
    root = os.path.realpath(output)
    info = os.stat(root)
    if (root != os.path.abspath(output) or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid() or info.st_mode & 0o077):
        raise ValueError("Private output directory required")
    return root


def _sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _report(directory, name, value):
    fd = os.open(os.path.join(directory, name), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(value, handle, sort_keys=True, allow_nan=False)
        handle.flush()
        os.fsync(handle.fileno())
    _sync_dir(directory)


def _cold_xml(uri, body):
    domain = body["vm_uuid"]
    if _virsh(uri, "domstate", domain, readonly=True).strip() != b"shut off":
        raise ValueError("Source must already be shut off")
    if _virsh(uri, "snapshot-list", domain, "--name", readonly=True).strip():
        raise ValueError("Source snapshot chain not supported")
    return _virsh(uri, "dumpxml", domain, "--inactive", readonly=True)


def capture_vm(envelope, disk_root, output, *, identity, public_key, uri, now=None):
    """Copy a quiesced source disk and publish a measured cold-backup receipt."""
    clock = int(time.time()) if now is None else now
    body = verify_permit(envelope, identity, public_key, clock, "capture")
    root = _private_root(output)
    raw_xml = _cold_xml(uri, body)
    source = _source_path(raw_xml, body, disk_root)
    directory = os.path.join(root, body["execution_id"])
    os.mkdir(directory, 0o700)
    _sync_dir(root)
    target = os.path.join(directory, "source.raw")
    fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    digest, count = hashlib.sha256(), 0
    with os.fdopen(fd, "rb") as src, open(target, "xb") as dst:
        before = os.fstat(src.fileno())
        if (not stat.S_ISREG(before.st_mode) or before.st_size != body["disk_size"]
                or before.st_nlink != 1 or before.st_mode & 0o022):
            raise ValueError("Unexpected raw source disk")
        while True:
            chunk = src.read(min(1024 * 1024, body["disk_size"] - count + 1))
            if not chunk:
                break
            count += len(chunk)
            if count > body["disk_size"]:
                raise ValueError("Source size changed")
            digest.update(chunk)
            dst.write(chunk)
        dst.flush()
        os.fsync(dst.fileno())
        after = os.fstat(src.fileno())
        if (count != body["disk_size"] or (before.st_size, before.st_mtime_ns, before.st_ctime_ns)
                != (after.st_size, after.st_mtime_ns, after.st_ctime_ns)):
            raise ValueError("Source changed during capture")
    disk._run(["compare", "-f", "raw", "-F", "raw", source, target])
    if _cold_xml(uri, body) != raw_xml:
        raise ValueError("Source state or configuration changed")
    verify_permit(envelope, identity, public_key, int(time.time()) if now is None else now, "capture")
    report = {"execution_id": body["execution_id"], "source_agent_id": identity,
              "source_vm_uuid": body["vm_uuid"], "inactive_xml_sha256": body["inactive_xml_sha256"],
              "artifact_size": count, "artifact_sha256": digest.hexdigest(), "disk_format": "raw",
              "cold_disk_verified": True, "independent_acceptance": False}
    _report(directory, "capture-report.json", report)
    return report


def domain_xml(body, image, serial, *, image_format="qcow2"):
    if image_format not in ("raw", "qcow2"):
        raise ValueError("Unsupported guest disk format")
    guest = ET.Element("domain", {"type": body["domain_type"]})
    ET.SubElement(guest, "name").text = "pm-recovery-" + body["execution_id"]
    ET.SubElement(guest, "uuid").text = str(uuid.UUID(hex=body["execution_id"]))
    ET.SubElement(guest, "memory", {"unit": "MiB"}).text = str(body["memory_mib"])
    ET.SubElement(guest, "vcpu").text = str(body["vcpus"])
    os_node = ET.SubElement(guest, "os")
    ET.SubElement(os_node, "type", {"arch": "x86_64", "machine": "pc"}).text = "hvm"
    ET.SubElement(os_node, "boot", {"dev": "hd"})
    for action in ("on_poweroff", "on_reboot", "on_crash"):
        ET.SubElement(guest, action).text = "destroy"
    devices = ET.SubElement(guest, "devices")
    dev = ET.SubElement(devices, "disk", {"type": "file", "device": "disk"})
    ET.SubElement(dev, "driver", {"name": "qemu", "type": image_format})
    ET.SubElement(dev, "source", {"file": image})
    ET.SubElement(dev, "target", {"dev": "hda", "bus": "ide"})
    serial_node = ET.SubElement(devices, "serial", {"type": "file"})
    ET.SubElement(serial_node, "source", {"path": serial, "append": "off"})
    ET.SubElement(serial_node, "target", {"port": "0"})
    ET.SubElement(devices, "memballoon", {"model": "none"})
    return ET.tostring(guest, encoding="utf-8")


def _isolated_domain(raw, body, image, serial):
    tree = _xml(raw)
    if (tree.findtext("uuid") != str(uuid.UUID(hex=body["execution_id"]))
            or tree.findtext("name") != "pm-recovery-" + body["execution_id"]):
        raise ValueError("Recovered guest identity mismatch")
    devices = tree.find("devices")
    if devices is None:
        raise ValueError("Guest devices unavailable")
    # Reject all external connectivity and guest/host passthrough.
    forbidden = ("interface", "hostdev", "filesystem", "redirdev", "channel", "graphics",
                 "tpm", "smartcard", "shmem", "memory", "vsock", "rng")
    if any(devices.findall(tag) for tag in forbidden):
        raise ValueError("Guest isolation not established")
    disks, serials = devices.findall("disk"), devices.findall("serial")
    consoles = devices.findall("console")
    if any(console.get("type") != "file" or console.find("source") is None
           or console.find("source").get("path") != serial for console in consoles):
        raise ValueError("Unexpected external guest console")
    if (len(disks) != 1 or disks[0].find("source") is None
            or disks[0].find("source").get("file") != image
            or disks[0].get("type") != "file" or disks[0].get("device") != "disk"
            or len(serials) != 1 or serials[0].find("source") is None
            or serials[0].find("source").get("path") != serial):
        raise ValueError("Recovered guest storage or serial mismatch")


def _domain_exists(uri, guest_uuid):
    return guest_uuid.encode() in _virsh(uri, "list", "--all", "--uuid", readonly=True).splitlines()


def _wait_marker(serial, marker, *, timeout=120):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            fd = os.open(serial, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            time.sleep(1)
            continue
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > 1024 * 1024:
                raise ValueError("Invalid or excessive guest serial output")
            content = handle.read(1024 * 1024 + 1)
        if len(content) > 1024 * 1024:
            raise ValueError("Excessive guest serial output")
        if marker.encode("ascii") in content.splitlines():
            return hashlib.sha256(content).hexdigest()
        time.sleep(1)
    raise ValueError("Guest boot marker not observed")


def boot_recovery(envelope, disk_permit, artifact, output, *, identity, public_key,
                  disk_public_key, uri, now=None):
    """Recover exact bytes, create a paused isolated guest, verify boot and remove it."""
    clock = int(time.time()) if now is None else now
    body = verify_permit(envelope, identity, public_key, clock, "boot")
    disk_body = disk.verify_permit(disk_permit, identity, disk_public_key, clock)
    permit_hash = hashlib.sha256(disk.canonical(disk_body)).hexdigest()
    if (body["disk_permit_sha256"] != permit_hash or body["execution_id"] != disk_body["execution_id"]
            or body["source_agent_id"] != disk_body["source_agent_id"]):
        raise ValueError("Disk and lifecycle authorizations do not match")
    if uri not in LOCAL_URIS:
        raise ValueError("Local libvirt connection required")
    guest_uuid = str(uuid.UUID(hex=body["execution_id"]))
    if _domain_exists(uri, guest_uuid):
        raise ValueError("Recovery guest UUID already exists")
    root = _private_root(output)
    disk_report = disk.recover_disk(disk_permit, artifact, root, identity=identity,
                                    public_key=disk_public_key, now=now)
    directory = os.path.join(root, body["execution_id"])
    image, serial = os.path.join(directory, "recovered.qcow2"), os.path.join(directory, "guest.serial")
    xml_path = os.path.join(directory, "guest.xml")
    with open(xml_path, "xb") as handle:
        handle.write(domain_xml(body, image, serial))
        handle.flush()
        os.fsync(handle.fileno())
    _sync_dir(directory)
    verify_permit(envelope, identity, public_key, int(time.time()) if now is None else now, "boot")
    if _domain_exists(uri, guest_uuid):
        raise ValueError("Recovery guest UUID already exists")
    attempted = False
    isolated = False
    try:
        attempted = True
        _virsh(uri, "create", xml_path, "--paused", "--validate")
        _isolated_domain(_virsh(uri, "dumpxml", guest_uuid, readonly=True), body, image, serial)
        isolated = True
        _virsh(uri, "resume", guest_uuid)
        serial_digest = _wait_marker(serial, body["boot_marker"])
    finally:
        if attempted and _domain_exists(uri, guest_uuid):
            # Never destroy an unrelated or unexpectedly configured domain.
            if not isolated:
                _isolated_domain(_virsh(uri, "dumpxml", guest_uuid, readonly=True), body, image, serial)
            _virsh(uri, "destroy", guest_uuid)
        if attempted and _domain_exists(uri, guest_uuid):
            raise ValueError("Transient recovery cleanup unverified")
    report = {**disk_report, "vm_boot_verified": True, "transient_guest_removed": True,
              "guest_serial_sha256": serial_digest, "application_health_verified": False,
              "independent_acceptance": False}
    _report(directory, "boot-report.json", report)
    return report
