"""Disposable MySQL/MariaDB logical recovery; DDL is not transaction-atomic."""
import json
import re
import subprocess
import tempfile
import uuid

from postgres_recovery_drill import DOCKER, run_verified_drill, verify_recovery_permit

DOMAIN = b"PatchMaster/isolated-mysql-family-drill/v1\x00"
IMAGE = re.compile(r"(?:mysql|mariadb)@sha256:[0-9a-f]{64}")
COMMON = """set -eu
umask 077
mkdir -p /tmp/drill/data /tmp/drill/files
socket=/tmp/drill/server.sock
"""
MYSQL_INIT = """mysqld --no-defaults --initialize-insecure --datadir=/tmp/drill/data >/dev/null 2>&1
mysqld --no-defaults --datadir=/tmp/drill/data --socket="$socket" --pid-file=/tmp/drill/server.pid --skip-networking --mysqlx=OFF --local-infile=0 --event-scheduler=OFF --secure-file-priv=/tmp/drill/files >/tmp/drill/server.log 2>&1 &
server=$!
client=mysql
admin=mysqladmin
"""
MARIADB_INIT = """mariadb-install-db --no-defaults --datadir=/tmp/drill/data --auth-root-authentication-method=normal --skip-test-db >/dev/null 2>&1
mariadbd --no-defaults --datadir=/tmp/drill/data --socket="$socket" --pid-file=/tmp/drill/server.pid --skip-networking --local-infile=0 --event-scheduler=OFF --secure-file-priv=/tmp/drill/files >/tmp/drill/server.log 2>&1 &
server=$!
client=mariadb
admin=mariadb-admin
"""
RESTORE = """cleanup() {
  kill "$server" 2>/dev/null || true
  wait "$server" 2>/dev/null || true
}
trap cleanup EXIT
ready=0
for attempt in $(seq 1 90); do
  if "$admin" --no-defaults --protocol=SOCKET --socket="$socket" --user=root ping >/dev/null 2>&1; then
    ready=1
    break
  fi
  kill -0 "$server" 2>/dev/null || exit 1
  sleep 1
done
test "$ready" -eq 1
"$client" --no-defaults --protocol=SOCKET --socket="$socket" --user=root --batch -e "CREATE DATABASE drill; CREATE USER 'restore'@'localhost' IDENTIFIED BY ''; GRANT ALL PRIVILEGES ON drill.* TO 'restore'@'localhost';" >/dev/null
"$client" --no-defaults --protocol=SOCKET --socket="$socket" --user=restore --database=drill --batch --binary-mode --local-infile=0 >/dev/null
"$client" --no-defaults --protocol=SOCKET --socket="$socket" --user=root --batch --skip-column-names -e "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='drill' AND table_type='BASE TABLE'"
"""


def canonical(body):
    return DOMAIN + json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def verify_permit(envelope, identity, public_key, now):
    return verify_recovery_permit(envelope, identity, public_key, now,
                                  image_pattern=IMAGE, canonicalize=canonical)


def container_command(image, name):
    if not isinstance(image, str) or not IMAGE.fullmatch(image) or not re.fullmatch(r"pm-drill-[0-9a-f]{32}", name):
        raise ValueError("Invalid isolated database container identity")
    init = MARIADB_INIT if image.startswith("mariadb@") else MYSQL_INIT
    return DOCKER + [
        "run", "--rm", "--name", name, "--pull", "never", "--network", "none",
        "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--pids-limit", "256", "--memory", "3g", "--cpus", "2", "--user", "mysql",
        "--tmpfs", "/tmp:rw,nosuid,nodev,size=2147483648,mode=1777",
        "--tmpfs", "/var/lib/mysql:rw,nosuid,nodev,size=1048576,mode=1777",
        "--tmpfs", "/var/run/mysqld:rw,nosuid,nodev,size=1048576,mode=1777",
        "-i", "--entrypoint", "/bin/sh", image, "-ec", COMMON + init + RESTORE,
    ]


def _run_container(body, stream):
    name = "pm-drill-" + uuid.uuid4().hex
    with tempfile.TemporaryDirectory(prefix="pm-drill-client-") as client:
        env = {"PATH": "/usr/bin:/bin", "HOME": client, "DOCKER_CONFIG": client}
        try:
            result = subprocess.run(container_command(body["image"], name), stdin=stream,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    timeout=900, check=False, env=env)
        except subprocess.TimeoutExpired:
            subprocess.run(DOCKER + ["rm", "-f", name], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=30, check=False, env=env)
            raise ValueError("Isolated logical recovery timed out; inspect recovery host") from None
    if result.returncode != 0:
        raise ValueError("Isolated logical restore failed")
    raw = result.stdout.strip()
    if not re.fullmatch(rb"[0-9]{1,6}", raw):
        raise ValueError("Unexpected recovery observation")
    return int(raw)


def run_drill(envelope, artifact, evidence_directory, *, identity, public_key, now=None, runner=None):
    return run_verified_drill(
        envelope, artifact, evidence_directory, identity=identity, public_key=public_key,
        now=now, runner=runner or _run_container, verifier=verify_permit,
        canonicalize=canonical, required_prefix=None,
        observations={"isolated_logical_restore_observed": True,
                      "transactional_restore_observed": False},
    )
