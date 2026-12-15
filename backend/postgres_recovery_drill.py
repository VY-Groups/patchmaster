"""Operator-run isolated PostgreSQL archive restore, not a production restore.

No database server, credentials or SQL supplied by the requester are accepted.
An independent signed permit pins the artifact, target identity, local image
digest and expected table count. The container has no host mounts or network.
"""
import base64
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
import time
import uuid

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

DOMAIN = b"PatchMaster/isolated-postgres-drill/v1\x00"
HASH = re.compile(r"[0-9a-f]{64}")
IDENTITY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,99}")
IMAGE = re.compile(r"postgres@sha256:[0-9a-f]{64}")
MAX_ARCHIVE = 512 * 1024**2
DOCKER = ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock"]
SCRIPT = """set -eu
umask 077
export PGHOST=/tmp/drill/socket PGUSER=postgres PGDATABASE=drill
mkdir -p /tmp/drill/socket
cat > /tmp/drill/backup.dump
initdb -D /tmp/drill/data -U postgres -A trust --no-locale >/dev/null
pg_ctl -D /tmp/drill/data -o "-c listen_addresses='' -c unix_socket_directories=/tmp/drill/socket" -w start >/dev/null
trap 'pg_ctl -D /tmp/drill/data -m fast -w stop >/dev/null 2>&1 || true' EXIT
createdb --maintenance-db=postgres drill
pg_restore --list /tmp/drill/backup.dump >/dev/null
pg_restore --single-transaction --exit-on-error --no-owner --no-privileges --dbname=drill /tmp/drill/backup.dump >/dev/null
psql -X -v ON_ERROR_STOP=1 -Atc "SELECT count(*) FROM information_schema.tables WHERE table_schema NOT IN ('pg_catalog','information_schema') AND table_type='BASE TABLE'"
"""


def canonical(body):
    return DOMAIN + json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def verify_permit(envelope, identity, public_key, now):
    return verify_recovery_permit(envelope, identity, public_key, now,
                                  image_pattern=IMAGE, canonicalize=canonical)


def verify_recovery_permit(envelope, identity, public_key, now, *, image_pattern, canonicalize):
    if not isinstance(envelope, dict) or set(envelope) != {"body", "signature"}:
        raise ValueError("Signed recovery permit required")
    try:
        body = envelope["body"]
        if not isinstance(body, dict) or set(body) != {
            "version", "execution_id", "target_agent_id", "source_agent_id",
            "artifact_sha256", "artifact_size", "image", "expected_tables",
            "issued_at", "expires_at",
        }:
            raise ValueError("Invalid recovery permit")
        if (type(body["version"]) is not int or body["version"] != 1
                or not isinstance(identity, str) or not IDENTITY.fullmatch(identity)
                or body["target_agent_id"] != identity
                or not isinstance(body["source_agent_id"], str)
                or not IDENTITY.fullmatch(body["source_agent_id"])
                or body["source_agent_id"] == identity
                or not isinstance(body["execution_id"], str)
                or not re.fullmatch(r"[0-9a-f]{32}", body["execution_id"])
                or not isinstance(body["artifact_sha256"], str)
                or not HASH.fullmatch(body["artifact_sha256"])
                or type(body["artifact_size"]) is not int or not 0 < body["artifact_size"] <= MAX_ARCHIVE
                or not isinstance(body["image"], str) or not image_pattern.fullmatch(body["image"])
                or type(body["expected_tables"]) is not int or not 1 <= body["expected_tables"] <= 100000
                or type(body["issued_at"]) is not int or type(body["expires_at"]) is not int
                or not body["issued_at"] <= now < body["expires_at"]
                or not 0 < body["expires_at"] - body["issued_at"] <= 3600):
            raise ValueError("Recovery permit scope mismatch")
        Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key, validate=True)).verify(
            base64.b64decode(envelope["signature"], validate=True), canonicalize(body))
        return body
    except (TypeError, KeyError, InvalidSignature, OverflowError):
        raise ValueError("Independent recovery authorization invalid") from None


def container_command(image, name):
    if not IMAGE.fullmatch(image) or not re.fullmatch(r"pm-drill-[0-9a-f]{32}", name):
        raise ValueError("Invalid isolated container identity")
    return DOCKER + [
        "run", "--rm", "--name", name, "--pull", "never", "--network", "none",
        "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--pids-limit", "128", "--memory", "3g", "--cpus", "2", "--user", "postgres",
        "--tmpfs", "/tmp:rw,nosuid,nodev,size=2147483648,mode=1777",
        "--tmpfs", "/var/lib/postgresql/data:rw,nosuid,nodev,size=1048576,mode=1777",
        "--tmpfs", "/var/run/postgresql:rw,nosuid,nodev,size=1048576,mode=1777",
        "-i", "--entrypoint", "/bin/sh", image, "-ec", SCRIPT,
    ]


def _run_container(body, stream):
    name = "pm-drill-" + uuid.uuid4().hex
    # Do not inherit Docker contexts, remote endpoints or daemon credentials.
    with tempfile.TemporaryDirectory(prefix="pm-drill-client-") as client:
        env = {"PATH": "/usr/bin:/bin", "HOME": client, "DOCKER_CONFIG": client}
        try:
            result = subprocess.run(container_command(body["image"], name), stdin=stream,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    timeout=900, check=False, env=env)
        except subprocess.TimeoutExpired:
            # Never retry a timed-out drill or claim a clean rollback.
            subprocess.run(DOCKER + ["rm", "-f", name], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=30, check=False, env=env)
            raise ValueError("Recovery container timed out; inspect isolated host") from None
    if result.returncode != 0:
        raise ValueError("Transactional archive restore failed")
    raw = result.stdout.strip()
    if not re.fullmatch(rb"[0-9]{1,6}", raw):
        raise ValueError("Unexpected recovery observation")
    return int(raw)


def run_drill(envelope, artifact, evidence_directory, *, identity, public_key, now=None, runner=None):
    return run_verified_drill(
        envelope, artifact, evidence_directory, identity=identity, public_key=public_key,
        now=now, runner=runner or _run_container, verifier=verify_permit,
        canonicalize=canonical, required_prefix=b"PGDMP",
        observations={"transactional_restore_observed": True},
    )


def run_verified_drill(envelope, artifact, evidence_directory, *, identity, public_key,
                       now, runner, verifier, canonicalize, required_prefix, observations):
    """Internal shared durable staging and admission; no remote caller defines runners."""
    if os.name != "posix":
        raise ValueError("Dedicated POSIX recovery worker required")
    clock = int(time.time()) if now is None else now
    body = verifier(envelope, identity, public_key, clock)
    directory = os.path.realpath(evidence_directory)
    info = os.stat(directory)
    if (directory != os.path.abspath(evidence_directory) or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid() or info.st_mode & 0o077):
        raise ValueError("Private evidence directory required")
    if os.path.islink(artifact):
        raise ValueError("Regular archive required")
    fd = os.open(artifact, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as src, tempfile.TemporaryFile(dir=directory, buffering=0) as staged:
        if not stat.S_ISREG(os.fstat(src.fileno()).st_mode):
            raise ValueError("Regular archive required")
        digest = hashlib.sha256()
        size = 0
        while True:
            chunk = src.read(min(1024 * 1024, body["artifact_size"] - size + 1))
            if not chunk:
                break
            size += len(chunk)
            if size > body["artifact_size"]:
                raise ValueError("Archive size mismatch")
            digest.update(chunk)
            staged.write(chunk)
        if size != body["artifact_size"] or digest.hexdigest() != body["artifact_sha256"]:
            raise ValueError("Archive integrity mismatch")
        staged.seek(0)
        if required_prefix is not None and staged.read(len(required_prefix)) != required_prefix:
            raise ValueError("Required backup archive format missing")
        staged.seek(0)
        if now is None:
            verifier(envelope, identity, public_key, int(time.time()))
        path = os.path.join(directory, body["execution_id"] + ".admission")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as record:
            json.dump({"permit_sha256": hashlib.sha256(canonicalize(body)).hexdigest(),
                       "started_at": clock}, record)
            record.flush()
            os.fsync(record.fileno())
        dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dfd)
            observed = runner(body, staged)
            if type(observed) is not int or observed != body["expected_tables"]:
                raise ValueError("Recovered table count mismatch")
            report = {"execution_id": body["execution_id"], "target_agent_id": identity,
                      "artifact_sha256": body["artifact_sha256"], "image": body["image"],
                      "observed_tables": observed, **observations,
                      "independent_acceptance": False, "completed_at": int(time.time())}
            fd = os.open(os.path.join(directory, body["execution_id"] + ".report.json"),
                         os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as record:
                json.dump(report, record, sort_keys=True)
                record.flush()
                os.fsync(record.fileno())
            os.fsync(dfd)
            return report
        finally:
            os.close(dfd)
