"""Non-destructive recovery of exact signed backup bytes into protected quarantine."""
import hashlib
import os
import re
import stat
import tempfile

from . import _hub

ID = re.compile(r"[0-9a-f]{32}")
HASH = re.compile(r"[0-9a-f]{64}")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,199}")
LIMIT = 100 * 1024**3


def validate_payload(payload):
    if (not isinstance(payload, dict) or set(payload) != {
            "execution_id", "config_id", "backup_log_id", "artifact"}
            or not isinstance(payload["execution_id"], str)
            or not ID.fullmatch(payload["execution_id"])
            or any(type(payload[k]) is not int or payload[k] <= 0
                   for k in ("config_id", "backup_log_id"))):
        raise ValueError("Invalid recovery identity")
    item = payload["artifact"]
    if (not isinstance(item, dict) or set(item) != {"name", "size", "sha256"}
            or not isinstance(item["name"], str) or not NAME.fullmatch(item["name"])
            or item["name"].endswith(".") or type(item["size"]) is not int
            or not 0 < item["size"] <= LIMIT
            or not isinstance(item["sha256"], str) or not HASH.fullmatch(item["sha256"])):
        raise ValueError("Invalid recovery artifact")


def _root(env):
    raw = os.environ.get(env, "")
    if not os.path.isabs(raw) or not os.path.isdir(raw) or os.path.islink(raw):
        raise ValueError("Protected backup root unavailable")
    return os.path.realpath(raw)


def _digest_file(path, limit):
    size = 0
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > limit:
                raise ValueError("Backup size mismatch")
            digest.update(chunk)
    return size, digest.hexdigest()


def recover_artifact(payload):
    """No archive extraction, arbitrary destination, or production overwrite."""
    mutated = False
    try:
        validate_payload(payload)
        inbox = _root("PM_AGENT_BACKUP_RECOVERY_INBOX")
        output = _root("PM_AGENT_BACKUP_RECOVERY_OUTPUT")
        # Require disjoint configured roots; do not reuse the agent state root.
        state = os.path.realpath(_hub.STATE_DIR)
        for left, right in ((inbox, output), (state, output)):
            try:
                overlap = os.path.commonpath([left, right]) in (left, right)
            except ValueError:
                overlap = False  # different Windows volumes
            if overlap:
                raise ValueError("Recovery output must be isolated")
        item = payload["artifact"]
        source = os.path.join(inbox, item["name"])
        if os.path.islink(source) or not stat.S_ISREG(os.lstat(source).st_mode):
            raise ValueError("Backup artifact must be a regular file")
        # Copy and verify in private staging before publishing any recovered bytes.
        with tempfile.TemporaryDirectory(prefix=".recovery-", dir=output) as stage:
            staged = os.path.join(stage, "artifact")
            digest = hashlib.sha256()
            size = 0
            fd = os.open(source, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            with os.fdopen(fd, "rb") as src, open(staged, "xb") as dst:
                if not stat.S_ISREG(os.fstat(src.fileno()).st_mode):
                    raise ValueError("Backup artifact must be a regular file")
                while True:
                    chunk = src.read(1024 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > item["size"]:
                        raise ValueError("Backup size mismatch")
                    digest.update(chunk)
                    dst.write(chunk)
                dst.flush()
                os.fsync(dst.fileno())
            expected = (item["size"], item["sha256"])
            if (size, digest.hexdigest()) != expected or _digest_file(staged, item["size"]) != expected:
                raise ValueError("Backup digest mismatch")
            final = os.path.join(output, payload["execution_id"])
            os.mkdir(final, 0o700)
            mutated = True
            # Private, newly created directory; never replace an existing recovery.
            recovered = os.path.join(final, item["name"])
            os.rename(staged, recovered)
            if _digest_file(recovered, item["size"]) != expected:
                raise ValueError("Recovered artifact verification failed")
            if os.name != "nt":
                for directory in (final, output):
                    dfd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                    try:
                        os.fsync(dfd)
                    finally:
                        os.close(dfd)
        return {"success": True, "execution_performed": True,
                "artifact_verified": True, "artifact_sha256": item["sha256"],
                "recovery_scope": "isolated_artifact_copy"}
    except (OSError, ValueError):
        return {"success": False, "execution_performed": mutated,
                "error": "Isolated backup artifact recovery failed"}
