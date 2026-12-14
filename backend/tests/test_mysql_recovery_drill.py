"""MySQL family recovery scope, replay and real isolated SQL import."""
import base64
import hashlib
import os
from unittest.mock import MagicMock

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import mysql_recovery_drill as drill
import postgres_recovery_drill as postgres


@pytest.fixture
def permit(tmp_path):
    key = Ed25519PrivateKey.generate()
    public = base64.b64encode(key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
    raw = b"CREATE TABLE fixture (id INT PRIMARY KEY); INSERT INTO fixture VALUES (1), (2);\n"
    artifact = tmp_path / "backup.sql"
    artifact.write_bytes(raw)
    directory = tmp_path / "evidence"
    directory.mkdir(mode=0o700)
    body = {"version": 1, "execution_id": "a" * 32, "source_agent_id": "source",
            "target_agent_id": "isolated-target", "artifact_sha256": hashlib.sha256(raw).hexdigest(),
            "artifact_size": len(raw), "image": "mariadb@sha256:" + "b" * 64,
            "expected_tables": 1, "issued_at": 100, "expires_at": 200}
    def sign(value, canonical=drill.canonical):
        return {"body": value, "signature": base64.b64encode(key.sign(canonical(value))).decode()}
    return body, sign, public, artifact, directory


@pytest.mark.parametrize("engine", ["mysql", "mariadb"])
def test_isolated_container_uses_restricted_database_and_no_network(engine):
    cmd = drill.container_command(engine + "@sha256:" + "b" * 64, "pm-drill-" + "a" * 32)
    assert cmd[cmd.index("--network") + 1] == "none"
    assert cmd[cmd.index("--user") + 1] == "mysql"
    assert "--read-only" in cmd and "--volume" not in cmd and "--mount" not in cmd
    assert "--binary-mode --local-infile=0" in cmd[-1]
    assert "--user=restore --database=drill" in cmd[-1]
    assert "--force" not in cmd[-1]


@pytest.mark.skipif(os.name != "posix", reason="POSIX recovery worker")
def test_signed_scope_and_replay_no_transactional_claim(permit):
    body, sign, public, artifact, directory = permit
    runner = MagicMock(return_value=1)
    kwargs = dict(identity="isolated-target", public_key=public, now=150, runner=runner)
    with pytest.raises(ValueError):
        drill.run_drill(sign(body, canonical=postgres.canonical), str(artifact), str(directory), **kwargs)
    with pytest.raises(ValueError):
        drill.run_drill(sign({**body, "source_agent_id": "isolated-target"}),
                        str(artifact), str(directory), **kwargs)
    runner.assert_not_called()
    report = drill.run_drill(sign(body), str(artifact), str(directory), **kwargs)
    assert report["isolated_logical_restore_observed"] is True
    assert report["transactional_restore_observed"] is False
    assert report["independent_acceptance"] is False
    with pytest.raises(FileExistsError):
        drill.run_drill(sign(body), str(artifact), str(directory), **kwargs)
    runner.assert_called_once()


def test_real_isolated_mysql_family_restore(permit):
    image = os.environ.get("PM_TEST_MYSQL_DRILL_IMAGE")
    if not image:
        if os.environ.get("PM_REQUIRE_MYSQL_DRILL") == "1":
            pytest.fail("Mandatory database drill image unavailable")
        pytest.skip("Dedicated disposable image required")
    body, sign, public, artifact, directory = permit
    body = {**body, "image": image}
    kwargs = dict(identity="isolated-target", public_key=public, now=150)
    report = drill.run_drill(sign(body), str(artifact), str(directory), **kwargs)
    assert report["observed_tables"] == 1
    assert report["isolated_logical_restore_observed"] is True
    invalid = b"CREATE TABLE fixture (id INT); INVALID SQL;\n"
    artifact.write_bytes(invalid)
    bad = {**body, "execution_id": "c" * 32, "artifact_size": len(invalid),
           "artifact_sha256": hashlib.sha256(invalid).hexdigest()}
    with pytest.raises(ValueError, match="restore failed"):
        drill.run_drill(sign(bad), str(artifact), str(directory), **kwargs)
    assert not (directory / ("c" * 32 + ".report.json")).exists()
