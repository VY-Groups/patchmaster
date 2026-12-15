"""Real offline disk adapters for Hyper-V VHDX and VMware VMDK.

No native hypervisor operations, production imports or guest power actions.
Images are independently authorized, reconstructed on isolated POSIX storage,
and compared against the exact verified raw source.
"""
import base64
import hashlib
import json
import os
import re
import stat
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

import kvm_disk_recovery as qemu
from libvirt_lifecycle import _private_root, _report, _sync_dir

DOMAIN = b"PatchMaster/portable-hypervisor-disk/v1\x00"
FORMATS = {
    "hyperv": ("vhdx", "subformat=dynamic"),
    "vmware": ("vmdk", "subformat=monolithicSparse"),
}
IDENTITY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,99}")


def canonical(body):
    return DOMAIN + json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def verify_permit(envelope, identity, public_key, now):
    try:
        if not isinstance(envelope, dict) or set(envelope) != {"body", "signature"}:
            raise ValueError("Signed disk adapter permit required")
        body = envelope["body"]
        if not isinstance(body, dict) or set(body) != {
            "version", "execution_id", "source_agent_id", "target_agent_id", "platform",
            "artifact_sha256", "artifact_size", "issued_at", "expires_at",
        }:
            raise ValueError("Invalid disk adapter permit")
        if (type(body["version"]) is not int or body["version"] != 1
                or not isinstance(identity, str) or not IDENTITY.fullmatch(identity)
                or body["target_agent_id"] != identity or body["source_agent_id"] == identity
                or not isinstance(body["source_agent_id"], str)
                or not IDENTITY.fullmatch(body["source_agent_id"])
                or not isinstance(body["platform"], str) or body["platform"] not in FORMATS
                or not isinstance(body["execution_id"], str) or not re.fullmatch(r"[0-9a-f]{32}", body["execution_id"])
                or not isinstance(body["artifact_sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", body["artifact_sha256"])
                or type(body["artifact_size"]) is not int or not 0 < body["artifact_size"] <= 100 * 1024**3
                or body["artifact_size"] % 512
                or type(body["issued_at"]) is not int or type(body["expires_at"]) is not int
                or not body["issued_at"] <= now < body["expires_at"]
                or not 0 < body["expires_at"] - body["issued_at"] <= 3600):
            raise ValueError("Disk adapter scope mismatch")
        Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key, validate=True)).verify(
            base64.b64decode(envelope["signature"], validate=True), canonical(body))
        return body
    except (KeyError, TypeError, InvalidSignature, OverflowError):
        raise ValueError("Independent disk adapter authorization invalid") from None


def recover_disk(envelope, artifact, output, *, identity, public_key, now=None):
    clock = int(time.time()) if now is None else now
    body = verify_permit(envelope, identity, public_key, clock)
    root = _private_root(output)
    directory = os.path.join(root, body["execution_id"])
    os.mkdir(directory, 0o700)
    _sync_dir(root)
    raw = os.path.join(directory, "source.raw")
    fmt, options = FORMATS[body["platform"]]
    image = os.path.join(directory, "recovered." + fmt)
    count, digest = 0, hashlib.sha256()
    fd = os.open(artifact, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as src, open(raw, "xb") as dst:
        info = os.fstat(src.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size != body["artifact_size"]:
            raise ValueError("Regular raw source with exact size required")
        while True:
            chunk = src.read(min(1024 * 1024, body["artifact_size"] - count + 1))
            if not chunk:
                break
            count += len(chunk)
            if count > body["artifact_size"]:
                raise ValueError("Source size changed")
            digest.update(chunk)
            dst.write(chunk)
        dst.flush()
        os.fsync(dst.fileno())
    if count != body["artifact_size"] or digest.hexdigest() != body["artifact_sha256"]:
        raise ValueError("Raw artifact integrity mismatch")
    verify_permit(envelope, identity, public_key, int(time.time()) if now is None else now)
    qemu._run(["convert", "-f", "raw", "-O", fmt, "-o", options, raw, image])
    # qemu-img check is not uniformly supported for every native disk format.
    # A full logical comparison and exact image metadata are mandatory.
    qemu._run(["compare", "-f", "raw", "-F", fmt, raw, image])
    observed = json.loads(qemu._run(["info", "--output=json", "-f", fmt, image]))
    if (observed.get("format") != fmt or observed.get("virtual-size") != count
            or observed.get("backing-filename") or observed.get("full-backing-filename")
            or set(os.listdir(directory)) != {"source.raw", "recovered." + fmt}):
        raise ValueError("Standalone disk metadata mismatch")
    if fmt == "vmdk":
        # Only the generated single-file VMDK is accepted. Never accept
        # externally linked extents or a backing descriptor.
        data = observed.get("format-specific", {}).get("data", {})
        extents = data.get("extents")
        if (data.get("create-type") != "monolithicSparse" or not isinstance(extents, list)
                or len(extents) != 1 or not isinstance(extents[0].get("filename"), str)):
            raise ValueError("Standalone VMware extent not established")
        extent = extents[0]["filename"]
        resolved = os.path.realpath(os.path.join(directory, extent))
        if resolved != image:
            raise ValueError("Unexpected VMware external extent")
    info = os.lstat(image)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size <= 0:
        raise ValueError("Unexpected recovered disk file")
    image_hash = hashlib.sha256()
    with open(image, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            image_hash.update(chunk)
        os.fsync(handle.fileno())
    report = {"execution_id": body["execution_id"], "target_agent_id": identity,
              "platform": body["platform"], "format": fmt, "virtual_size": count,
              "artifact_sha256": body["artifact_sha256"], "recovered_sha256": image_hash.hexdigest(),
              "disk_content_verified": True, "native_hypervisor_import_verified": False,
              "vm_boot_verified": False, "independent_acceptance": False}
    _report(directory, "disk-adapter-report.json", report)
    return report
