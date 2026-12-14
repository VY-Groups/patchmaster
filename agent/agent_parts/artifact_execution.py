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
