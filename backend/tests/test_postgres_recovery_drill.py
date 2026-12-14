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
