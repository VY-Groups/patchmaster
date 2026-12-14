"""Explicit independently authorized offline package bytes; no wildcard installs."""
import hashlib
import os
import re
import stat
import tempfile

from . import _hub

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,199}")
HASH = re.compile(r"[0-9a-f]{64}")
ID = re.compile(r"[0-9a-f]{32}")
EXTENSIONS = (".deb", ".rpm", ".msi", ".exe")
MAX_BYTES = 20 * 1024**3
MAX_TRANSFER_BYTES = 512 * 1024**2


def validate_payload(payload):
    if (not isinstance(payload, dict) or set(payload) != {"execution_id", "artifacts"}
            or not isinstance(payload["execution_id"], str)
            or not ID.fullmatch(payload["execution_id"])):
        raise ValueError("Invalid offline execution")
    items = payload["artifacts"]
    if not isinstance(items, list) or not 1 <= len(items) <= 256:
        raise ValueError("Explicit artifact set required")
    names = set()
    total = 0
    for item in items:
        if not isinstance(item, dict) or set(item) != {"name", "size", "sha256"}:
            raise ValueError("Invalid artifact")
        name = item["name"]
        if (not isinstance(name, str) or not NAME.fullmatch(name)
                or not name.lower().endswith(EXTENSIONS) or name.lower() in names
                or type(item["size"]) is not int or not 0 < item["size"] <= MAX_BYTES
                or not isinstance(item["sha256"], str) or not HASH.fullmatch(item["sha256"])):
            raise ValueError("Invalid artifact identity")
        names.add(name.lower())
        total += item["size"]
    if total > MAX_BYTES:
        raise ValueError("Artifact set too large")


def distribute_artifact(payload, name, stream, *, grant_valid):
    """Publish one exact signed file without replacing existing bytes."""
    validate_payload(payload)
    item = next((entry for entry in payload["artifacts"] if entry["name"] == name), None)
    if item is None or item["size"] > MAX_TRANSFER_BYTES:
        raise ValueError("Artifact not authorized for bounded transfer")
    root = os.path.realpath(_hub.OFFLINE_DIR)
    if os.path.islink(_hub.OFFLINE_DIR) or not os.path.isdir(root):
        raise ValueError("Protected offline repository unavailable")
    target = os.path.join(root, name)
    with tempfile.TemporaryDirectory(prefix=".signed-transfer-", dir=root) as stage:
        staged = os.path.join(stage, "artifact")
        size = 0
        digest = hashlib.sha256()
        with open(staged, "xb") as handle:
            while True:
                chunk = stream.read(min(1024 * 1024, item["size"] - size + 1))
                if not chunk:
                    break
                size += len(chunk)
                if size > item["size"]:
                    raise ValueError("Artifact size mismatch")
                digest.update(chunk)
                handle.write(chunk)
            handle.flush()
            os.fsync(handle.fileno())
        if size != item["size"] or digest.hexdigest() != item["sha256"] or not grant_valid():
            raise ValueError("Artifact authorization or digest mismatch")
        try:
            # Atomic no-overwrite publication on the same protected volume.
            os.link(staged, target)
            if os.name != "nt":
                fd = os.open(root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
        except FileExistsError:
            # No replacement, including when a caller repeats the upload.
            if os.path.islink(target) or not stat.S_ISREG(os.lstat(target).st_mode):
                raise ValueError("Artifact destination conflict") from None
            observed = hashlib.sha256()
            count = 0
            fd = os.open(target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            with os.fdopen(fd, "rb") as existing:
                while True:
                    chunk = existing.read(min(1024 * 1024, item["size"] - count + 1))
                    if not chunk:
                        break
                    count += len(chunk)
                    if count > item["size"]:
                        raise ValueError("Artifact destination conflict")
                    observed.update(chunk)
            if count != item["size"] or observed.hexdigest() != item["sha256"]:
                raise ValueError("Artifact destination conflict")
        return {"name": name, "size": size, "sha256": digest.hexdigest(), "verified": True}


def run_verified_artifacts(payload, install):
    """Copy exact signed bytes to a private staging directory before mutation."""
    installation_entered = False
    try:
        validate_payload(payload)
        with tempfile.TemporaryDirectory(prefix="verified-artifacts-", dir=_hub.STATE_DIR) as stage:
            staged = []
            for item in payload["artifacts"]:
                source = os.path.join(_hub.OFFLINE_DIR, item["name"])
                if os.path.islink(source) or not stat.S_ISREG(os.lstat(source).st_mode):
                    raise ValueError("Artifact is not a regular file")
                target = os.path.join(stage, item["name"])
                digest = hashlib.sha256()
                size = 0
                fd = os.open(source, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
                with os.fdopen(fd, "rb") as src, open(target, "xb") as dst:
                    if not stat.S_ISREG(os.fstat(src.fileno()).st_mode):
                        raise ValueError("Artifact is not a regular file")
                    while True:
                        chunk = src.read(1024 * 1024)
                        if not chunk:
                            break
                        size += len(chunk)
                        if size > item["size"]:
                            raise ValueError("Artifact size mismatch")
                        digest.update(chunk)
                        dst.write(chunk)
                    dst.flush()
                    os.fsync(dst.fileno())
                if size != item["size"] or digest.hexdigest() != item["sha256"]:
                    raise ValueError("Artifact digest mismatch")
                staged.append(target)
            installation_entered = True
            return install(staged, True, True, False, None)
    except (OSError, ValueError):
        # Cleanup or installation failure after entry must never release the
        # fence as though this were a read-only staging rejection.
        return {"success": False, "execution_performed": installation_entered,
                "error": ("Artifact installation outcome uncertain" if installation_entered
                          else "Signed artifact verification or staging failed")}
