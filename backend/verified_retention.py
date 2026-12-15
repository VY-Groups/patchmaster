"""Signed retention into reversible quarantine, never permanent deletion.

Dedicated operator-controlled POSIX repository; no HTTP or arbitrary paths.
An independent authority identifies the exact candidate and at least two
newer recovery-verified surviving files. The worker verifies every digest.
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

DOMAIN = b"PatchMaster/backup-retention/v1\x00"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,199}")
HASH = re.compile(r"[0-9a-f]{64}")
ID = re.compile(r"[0-9a-f]{32}")


def canonical(body):
    return DOMAIN + json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _artifact(item, *, survivor):
    fields = {"name", "size", "sha256", "completed_at"}
    if survivor:
        fields.add("verified_recovery_report_sha256")
    if (not isinstance(item, dict) or set(item) != fields
            or not isinstance(item["name"], str) or not NAME.fullmatch(item["name"])
            or item["name"].endswith(".")
            or type(item["size"]) is not int or not 0 < item["size"] <= 100 * 1024**3
            or not isinstance(item["sha256"], str) or not HASH.fullmatch(item["sha256"])
            or type(item["completed_at"]) is not int or item["completed_at"] <= 0):
        raise ValueError("Invalid retention artifact")
    if survivor and (not isinstance(item["verified_recovery_report_sha256"], str)
                     or not HASH.fullmatch(item["verified_recovery_report_sha256"])):
        raise ValueError("Verified recovery evidence required")


def verify_permit(envelope, identity, public_key, now):
    try:
        if not isinstance(envelope, dict) or set(envelope) != {"body", "signature"}:
            raise ValueError("Signed retention permit required")
        body = envelope["body"]
        if not isinstance(body, dict) or set(body) != {
            "version", "agent_id", "execution_id", "candidate", "survivors", "issued_at", "expires_at",
        }:
            raise ValueError("Invalid retention permit")
        if (type(body["version"]) is not int or body["version"] != 1
                or not isinstance(identity, str) or not identity or body["agent_id"] != identity
                or not isinstance(body["execution_id"], str) or not ID.fullmatch(body["execution_id"])
                or type(body["issued_at"]) is not int or type(body["expires_at"]) is not int
                or not body["issued_at"] <= now < body["expires_at"]
                or not 0 < body["expires_at"] - body["issued_at"] <= 300):
            raise ValueError("Retention authorization scope mismatch")
        Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key, validate=True)).verify(
            base64.b64decode(envelope["signature"], validate=True), canonical(body))
        candidate, survivors = body["candidate"], body["survivors"]
        _artifact(candidate, survivor=False)
        if not isinstance(survivors, list) or not 2 <= len(survivors) <= 32:
            raise ValueError("At least two independently recovery-verified survivors required")
        names, digests = {candidate["name"].casefold()}, {candidate["sha256"]}
        for item in survivors:
            _artifact(item, survivor=True)
            if (item["name"].casefold() in names or item["sha256"] in digests
                    or not candidate["completed_at"] < item["completed_at"] <= body["issued_at"]):
                raise ValueError("Survivors must be distinct, newer verified backups")
            names.add(item["name"].casefold())
            digests.add(item["sha256"])
        return body
    except (KeyError, TypeError, InvalidSignature, OverflowError):
        raise ValueError("Invalid independent retention authorization") from None


def _verify_file(directory, item):
    fd = os.open(item["name"], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as handle:
        before = os.fstat(handle.fileno())
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.geteuid()
                or before.st_mode & 0o022 or before.st_size != item["size"] or before.st_nlink != 1):
            raise ValueError("Unprotected or unexpected backup file")
        digest = hashlib.sha256()
        count = 0
        while True:
            chunk = handle.read(min(1024 * 1024, item["size"] - count + 1))
            if not chunk:
                break
            count += len(chunk)
            if count > item["size"]:
                raise ValueError("Backup size changed")
            digest.update(chunk)
        after = os.fstat(handle.fileno())
        if (count != item["size"] or digest.hexdigest() != item["sha256"]
                or (before.st_size, before.st_mtime_ns, before.st_ctime_ns) !=
                   (after.st_size, after.st_mtime_ns, after.st_ctime_ns)):
            raise ValueError("Backup integrity mismatch")
        return after


def _protected_dir(path):
    if os.name != "posix" or not os.path.isabs(path) or os.path.realpath(path) != path:
        raise ValueError("Private absolute POSIX repository required")
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    info = os.fstat(fd)
    if info.st_uid != os.geteuid() or info.st_mode & 0o077:
        os.close(fd)
        raise ValueError("Private repository ownership required")
    return fd


def _write_once(fd, name, value):
    record = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    with os.fdopen(record, "w", encoding="utf-8") as handle:
        json.dump(value, handle, sort_keys=True, allow_nan=False)
        handle.flush()
        os.fsync(handle.fileno())
    os.fsync(fd)


def quarantine_backup(envelope, repository, *, identity, public_key, now=None):
    """Retire exactly one approved backup; no file bytes are deleted."""
    if os.name != "posix":
        raise ValueError("POSIX retention worker required")
    import fcntl

    clock = int(time.time()) if now is None else now
    body = verify_permit(envelope, identity, public_key, clock)
    root = _protected_dir(repository)
    retired = None
    lock = None
    try:
        lock = os.open(".retention.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                       0o600, dir_fd=root)
        info = os.fstat(lock)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError("Invalid retention lock")
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            os.mkdir(".retired", 0o700, dir_fd=root)
        except FileExistsError:
            pass
        retired = os.open(".retired", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root)
        info = os.fstat(retired)
        if info.st_uid != os.geteuid() or info.st_mode & 0o077 or info.st_dev != os.fstat(root).st_dev:
            raise ValueError("Private same-volume quarantine required")
        # This repository must be exclusively managed during retention.
        candidate = body["candidate"]
        original = _verify_file(root, candidate)
        survivors = [_verify_file(root, item) for item in body["survivors"]]
        if len({(x.st_dev, x.st_ino) for x in [original, *survivors]}) != len(survivors) + 1:
            raise ValueError("Independent surviving files required")
        verify_permit(envelope, identity, public_key, int(time.time()) if now is None else now)
        operation = body["execution_id"]
        _write_once(retired, operation + ".admission.json", {
            "permit": envelope, "accepted_at": clock,
        })
        # Publish a second link first; crash before unlink preserves both.
        destination = operation + "-" + candidate["name"]
        os.link(candidate["name"], destination, src_dir_fd=root, dst_dir_fd=retired,
                follow_symlinks=False)
        os.fsync(retired)
        current = os.stat(candidate["name"], dir_fd=root, follow_symlinks=False)
        copied = os.stat(destination, dir_fd=retired, follow_symlinks=False)
        if ((current.st_dev, current.st_ino) != (original.st_dev, original.st_ino)
                or (copied.st_dev, copied.st_ino) != (original.st_dev, original.st_ino)
                or current.st_size != original.st_size or current.st_mtime_ns != original.st_mtime_ns):
            raise ValueError("Candidate changed; manual reconciliation required")
        # Recheck survivors immediately before unlink; no unverified deletion.
        for item in body["survivors"]:
            _verify_file(root, item)
        os.unlink(candidate["name"], dir_fd=root)
        os.fsync(root)
        report = {"execution_id": operation, "candidate_sha256": candidate["sha256"],
                  "retained_count": len(survivors), "quarantined": True,
                  "permanently_deleted": False, "quarantine_name": destination}
        _write_once(retired, operation + ".report.json", report)
        return report
    finally:
        if retired is not None:
            os.close(retired)
        if lock is not None:
            os.close(lock)
        os.close(root)
