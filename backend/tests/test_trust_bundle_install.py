"""Signed enrollment, protected publication and generation checks."""
import base64
import copy
import importlib.util
import json
import os
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import trust_bundle as bundle
import trust_keys as keys


def encoded(key):
    return base64.b64encode(key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw,
    )).decode("ascii")


@pytest.fixture
def enrollment():
    root = Ed25519PrivateKey.generate()
    ring_keys = {role: Ed25519PrivateKey.generate() for role in keys.ROLES}
    rings = {role.removesuffix("_PUBLIC_KEY") + "_KEYRING": [
        {"public_key": encoded(key), "not_before": 100, "not_after": 5000, "state": "active"}
    ] for role, key in ring_keys.items()}
    body = {"version": 1, "agent_id": "fixture-host", "generation": 1,
            "issued_at": 100, "expires_at": 2000, "keyrings": rings}
    def sign(value):
        return {"body": value, "signature": base64.b64encode(root.sign(bundle.canonical(value))).decode()}
    return root, ring_keys, body, sign


def test_enrollment_bound_to_host_and_separate_root(enrollment):
    root, _, body, sign = enrollment
    permit = sign(body)
    assert bundle.verify_bundle(permit, identity="fixture-host", enrollment_public_key=encoded(root), now=1000) == body
    for identity, public, now in (("other", encoded(root), 1000),
                                  ("fixture-host", encoded(Ed25519PrivateKey.generate()), 1000),
                                  ("fixture-host", encoded(root), 2000)):
        with pytest.raises(ValueError):
            bundle.verify_bundle(permit, identity=identity, enrollment_public_key=public, now=now)
    changed = copy.deepcopy(body)
    changed["keyrings"][sorted(changed["keyrings"])[0]][0]["public_key"] = encoded(root)
    with pytest.raises(ValueError, match="reused"):
        bundle.verify_bundle(sign(changed), identity="fixture-host", enrollment_public_key=encoded(root), now=1000)


@pytest.mark.skipif(os.name != "posix", reason="protected POSIX installation required")
def test_install_generation_and_runtime_fail_closed(enrollment, monkeypatch, tmp_path):
    root, ring_keys, body, sign = enrollment
    script = Path(__file__).resolve().parents[2] / "scripts" / "install_execution_trust.py"
    spec = importlib.util.spec_from_file_location("install_execution_trust", script)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    directory = tmp_path / "protected"
    directory.mkdir(mode=0o700)
    kwargs = dict(identity="fixture-host", enrollment_public_key=encoded(root), now=1000)
    assert module.install_bundle(sign(body), str(directory), expected_generation=0, **kwargs)["generation"] == 1
    with pytest.raises(ValueError, match="generation"):
        module.install_bundle(sign(body), str(directory), expected_generation=1, **kwargs)
    second = {**body, "generation": 2}
    assert module.install_bundle(sign(second), str(directory), expected_generation=1, **kwargs)["generation"] == 2
    target = directory / "trust-bundle.json"
    assert json.loads(target.read_text())["body"]["generation"] == 2
    monkeypatch.setenv("PM_AGENT_EXECUTION_ID", "fixture-host")
    monkeypatch.setenv("PM_AGENT_TRUST_ENROLLMENT_PUBLIC_KEY", encoded(root))
    monkeypatch.setenv("PM_AGENT_TRUST_BUNDLE_PATH", str(target))
    role = "PM_AGENT_EXECUTION_PUBLIC_KEY"
    key = ring_keys[role]
    message = b"fixture authorization"
    keys.verify_trusted_signature(role, message, key.sign(message), issued_at=1000, now=1001)
    monkeypatch.setenv(role, encoded(key))
    target.unlink()
    with pytest.raises(ValueError):
        keys.verify_trusted_signature(role, message, key.sign(message), issued_at=1000, now=1001)
