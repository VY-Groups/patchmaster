"""Real offline QEMU disk-image recovery into a fresh isolated directory.

Only signed raw disk images, not untrusted QCOW2 backing chains or guest XML.
Does not boot, attach, register or overwrite a production virtual machine.
"""
import base64
import hashlib
import json
import os
import re
import stat
import subprocess
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

DOMAIN = b"PatchMaster/kvm-offline-disk-recovery/v1\x00"
QEMU_IMG = "/usr/bin/qemu-img"


def canonical(body):
    return DOMAIN + json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def verify_permit(envelope, identity, public_key, now):
    try:
        if not isinstance(envelope, dict) or set(envelope) != {"body", "signature"}:
            raise ValueError("Signed disk recovery required")
        body = envelope["body"]
        if not isinstance(body, dict) or set(body) != {
            "version", "execution_id", "source_agent_id", "target_agent_id",
            "artifact_sha256", "artifact_size", "issued_at", "expires_at",
        }:
            raise ValueError("Invalid disk recovery schema")
        if (type(body["version"]) is not int or body["version"] != 1
                or not isinstance(identity, str) or not identity
                or body["target_agent_id"] != identity
                or not isinstance(body["source_agent_id"], str) or not body["source_agent_id"]
                or body["source_agent_id"] == identity
                or not isinstance(body["execution_id"], str) or not re.fullmatch(r"[0-9a-f]{32}", body["execution_id"])
                or not isinstance(body["artifact_sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", body["artifact_sha256"])
                or type(body["artifact_size"]) is not int or not 0 < body["artifact_size"] <= 100 * 1024**3
                or body["artifact_size"] % 512
                or type(body["issued_at"]) is not int or type(body["expires_at"]) is not int
                or not body["issued_at"] <= now < body["expires_at"]
                or not 0 < body["expires_at"] - body["issued_at"] <= 3600):
            raise ValueError("Disk recovery scope mismatch")
        Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key, validate=True)).verify(
            base64.b64decode(envelope["signature"], validate=True), canonical(body))
        return body
    except (KeyError, TypeError, InvalidSignature, OverflowError):
        raise ValueError("Invalid independent disk recovery authorization") from None


def _run(argv):
    result = subprocess.run([QEMU_IMG, *argv], env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, timeout=1800, check=False)
    if result.returncode != 0:
        raise ValueError("QEMU image operation failed")
    return result.stdout


def recover_disk(envelope, artifact, output, *, identity, public_key, now=None):
    if os.name != "posix":
        raise ValueError("Dedicated POSIX recovery worker required")
    clock = int(time.time()) if now is None else now
    body = verify_permit(envelope, identity, public_key, clock)
    root = os.path.realpath(output)
    info = os.stat(root)
    if (root != os.path.abspath(output) or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid() or info.st_mode & 0o077):
        raise ValueError("Private recovery output required")
    if os.path.islink(artifact):
        raise ValueError("Regular raw artifact required")
    # The directory is the durable execution reservation. Failures remain
    # isolated for inspection, and an existing execution cannot be retried.
    directory = os.path.join(root, body["execution_id"])
    os.mkdir(directory, 0o700)
    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(root_fd)
    finally:
        os.close(root_fd)
    raw, target = os.path.join(directory, "source.raw"), os.path.join(directory, "recovered.qcow2")
    digest = hashlib.sha256()
    count = 0
    fd = os.open(artifact, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as src, open(raw, "xb") as dst:
        if not stat.S_ISREG(os.fstat(src.fileno()).st_mode):
            raise ValueError("Regular raw artifact required")
        while True:
            chunk = src.read(min(1024 * 1024, body["artifact_size"] - count + 1))
            if not chunk:
                break
            count += len(chunk)
            if count > body["artifact_size"]:
                raise ValueError("Disk size mismatch")
            digest.update(chunk)
            dst.write(chunk)
        dst.flush()
        os.fsync(dst.fileno())
    if count != body["artifact_size"] or digest.hexdigest() != body["artifact_sha256"]:
        raise ValueError("Disk integrity mismatch")
    verify_permit(envelope, identity, public_key, int(time.time()) if now is None else now)
    _run(["convert", "-f", "raw", "-O", "qcow2", raw, target])
    _run(["check", "-f", "qcow2", target])
    _run(["compare", "-f", "raw", "-F", "qcow2", raw, target])
    observed = json.loads(_run(["info", "--output=json", "-f", "qcow2", target]))
    if (observed.get("format") != "qcow2" or observed.get("virtual-size") != count
            or observed.get("backing-filename") or observed.get("full-backing-filename")):
        raise ValueError("Recovered disk metadata mismatch")
    with open(target, "rb") as handle:
        os.fsync(handle.fileno())
    report = {"execution_id": body["execution_id"], "artifact_sha256": body["artifact_sha256"],
              "virtual_size": count, "disk_content_verified": True, "vm_boot_verified": False,
              "independent_acceptance": False, "format": "qcow2"}
    with open(os.path.join(directory, "report.json"), "x", encoding="utf-8") as handle:
        json.dump(report, handle, sort_keys=True)
        handle.flush()
        os.fsync(handle.fileno())
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return report
