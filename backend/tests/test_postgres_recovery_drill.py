"""Recovery authorization, transactional container isolation and replay refusal."""
import base64
import hashlib
import os
from unittest.mock import MagicMock

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import postgres_recovery_drill as drill


@pytest.fixture
def permit(tmp_path):
    key = Ed25519PrivateKey.generate()
    public = base64.b64encode(key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
    raw = b"PGDMPfixture"
    artifact = tmp_path / "backup.dump"
    artifact.write_bytes(raw)
    directory = tmp_path / "evidence"
    directory.mkdir(mode=0o700)
    body = {"version": 1, "execution_id": "a" * 32, "source_agent_id": "source",
            "target_agent_id": "isolated-target", "artifact_sha256": hashlib.sha256(raw).hexdigest(),
            "artifact_size": len(raw), "image": "postgres@sha256:" + "b" * 64,
            "expected_tables": 2, "issued_at": 100, "expires_at": 200}
    def sign(value):
        return {"body": value, "signature": base64.b64encode(key.sign(drill.canonical(value))).decode()}
    return body, sign, public, artifact, directory


def test_container_has_no_network_host_mounts_or_production_credentials():
    cmd = drill.container_command("postgres@sha256:" + "b" * 64, "pm-drill-" + "a" * 32)
    assert cmd[cmd.index("--network") + 1] == "none"
    assert "--read-only" in cmd and "--pull" in cmd
    assert "--volume" not in cmd and "--mount" not in cmd and "--publish" not in cmd
    assert "--single-transaction" in cmd[-1] and "--exit-on-error" in cmd[-1]


@pytest.mark.skipif(os.name != "posix", reason="POSIX recovery worker")
def test_verified_archive_is_consumed_once_and_never_self_attested(permit):
    body, sign, public, artifact, directory = permit
    runner = MagicMock(return_value=2)
    args = dict(identity="isolated-target", public_key=public, now=150, runner=runner)
    envelope = sign(body)
    report = drill.run_drill(envelope, str(artifact), str(directory), **args)
    assert report["transactional_restore_observed"] and report["independent_acceptance"] is False
    with pytest.raises(FileExistsError):
        drill.run_drill(envelope, str(artifact), str(directory), **args)
    runner.assert_called_once()


@pytest.mark.skipif(os.name != "posix", reason="POSIX recovery worker")
def test_tampered_archive_and_same_host_refused_before_runner(permit):
    body, sign, public, artifact, directory = permit
    runner = MagicMock(return_value=2)
    args = dict(identity="isolated-target", public_key=public, now=150, runner=runner)
    with pytest.raises(ValueError):
        drill.run_drill(sign({**body, "source_agent_id": "isolated-target"}),
                        str(artifact), str(directory), **args)
    artifact.write_bytes(b"PGDMPchanged")
    with pytest.raises(ValueError):
        drill.run_drill(sign(body), str(artifact), str(directory), **args)
    runner.assert_not_called()


def test_real_isolated_postgres_archive_restore(permit, tmp_path):
    """Mandatory in hosted Linux CI; no production database is touched."""
    import subprocess
    import uuid

    image = os.environ.get("PM_TEST_POSTGRES_DRILL_IMAGE")
    if not image:
        if os.environ.get("PM_REQUIRE_POSTGRES_DRILL") == "1":
            pytest.fail("Mandatory local PostgreSQL drill image unavailable")
        pytest.skip("Dedicated disposable container image required")
    body, sign, public, artifact, directory = permit
    fixture_script = """set -eu
umask 077
export PGHOST=/tmp/drill/socket PGUSER=postgres PGDATABASE=drill
mkdir -p /tmp/drill/socket
initdb -D /tmp/drill/data -U postgres -A trust --no-locale >/dev/null
pg_ctl -D /tmp/drill/data -o "-c listen_addresses='' -c unix_socket_directories=/tmp/drill/socket" -w start >/dev/null
trap 'pg_ctl -D /tmp/drill/data -m fast -w stop >/dev/null 2>&1 || true' EXIT
createdb --maintenance-db=postgres drill
psql -X -v ON_ERROR_STOP=1 -c 'CREATE TABLE fixture (id integer PRIMARY KEY); INSERT INTO fixture VALUES (1), (2);' >/dev/null
pg_dump --format=c drill
"""
    name = "pm-drill-" + uuid.uuid4().hex
    cmd = drill.container_command(image, name)
    cmd[-1] = fixture_script
    client = tmp_path / "client"
    client.mkdir()
    env = {"PATH": "/usr/bin:/bin", "HOME": str(client), "DOCKER_CONFIG": str(client)}
    try:
        result = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, timeout=180, check=True, env=env)
    finally:
        subprocess.run(drill.DOCKER + ["rm", "-f", name], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=30, check=False, env=env)
    assert result.stdout.startswith(b"PGDMP")
    artifact.write_bytes(result.stdout)
    body = {**body, "image": image, "artifact_size": len(result.stdout),
            "artifact_sha256": hashlib.sha256(result.stdout).hexdigest(), "expected_tables": 1}
    report = drill.run_drill(sign(body), str(artifact), str(directory),
                            identity="isolated-target", public_key=public, now=150)
    assert report["transactional_restore_observed"] is True
    assert report["observed_tables"] == 1
    assert report["independent_acceptance"] is False
    # A corrupt archive with a valid permit still cannot become successful.
    invalid = b"PGDMPinvalid"
    artifact.write_bytes(invalid)
    corrupt = {**body, "execution_id": "c" * 32, "artifact_size": len(invalid),
               "artifact_sha256": hashlib.sha256(invalid).hexdigest()}
    with pytest.raises(ValueError, match="restore failed"):
        drill.run_drill(sign(corrupt), str(artifact), str(directory),
                        identity="isolated-target", public_key=public, now=150)
    assert not (directory / ("c" * 32 + ".report.json")).exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX recovery worker")
def test_archive_prefix_probe_does_not_advance_subprocess_file_descriptor(permit):
    body, sign, public, artifact, directory = permit
    expected = artifact.read_bytes()

    def runner(permit_body, stream):
        # subprocess stdin reads the OS descriptor rather than Python buffers.
        assert os.read(stream.fileno(), len(expected)) == expected
        return permit_body["expected_tables"]

    report = drill.run_drill(sign(body), str(artifact), str(directory),
                            identity="isolated-target", public_key=public, now=150, runner=runner)
    assert report["transactional_restore_observed"] is True
