"""Trust rotation preserves only bounded pre-cutover grants."""
import base64
import json
from pathlib import Path

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import trust_keys as controller
from agent.agent_parts import trust_keys as agent


ROLE = "PM_AGENT_EXECUTION_PUBLIC_KEY"
RING = "PM_AGENT_EXECUTION_KEYRING"


def encoded(key):
    return base64.b64encode(key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw,
    )).decode("ascii")


@pytest.fixture
def keys(monkeypatch):
    old, new = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    config = [
        {"public_key": encoded(old), "not_before": 100, "not_after": 1300, "state": "retiring"},
        {"public_key": encoded(new), "not_before": 1000, "not_after": 2000, "state": "active"},
    ]
    monkeypatch.setenv(ROLE, encoded(old))
    monkeypatch.setenv(RING, json.dumps(config))
    return old, new, config


@pytest.mark.parametrize("implementation", [controller, agent])
def test_bounded_overlap_and_stale_signer_refusal(keys, implementation):
    old, new, _ = keys
    message = b"test execution grant"
    verify = implementation.verify_trusted_signature
    verify(ROLE, message, old.sign(message), issued_at=999, now=1100)
    verify(ROLE, message, new.sign(message), issued_at=1000, now=1100)
    with pytest.raises(InvalidSignature):
        verify(ROLE, message, old.sign(message), issued_at=1000, now=1100)
    with pytest.raises(InvalidSignature):
        verify(ROLE, message, old.sign(message), issued_at=999, now=1300)
    with pytest.raises(InvalidSignature):
        verify(ROLE, message, new.sign(message), issued_at=999, now=1100)
    with pytest.raises(ValueError):
        implementation.validate_signing_key(ROLE, old, now=1100)
    implementation.validate_signing_key(ROLE, new, now=1100)


@pytest.mark.parametrize("implementation", [controller, agent])
def test_invalid_explicit_configuration_and_removed_key_fail_closed(keys, implementation, monkeypatch):
    old, new, config = keys
    message = b"grant"
    monkeypatch.setenv(RING, "[]")
    with pytest.raises(ValueError):
        implementation.verify_trusted_signature(ROLE, message, old.sign(message),
                                                issued_at=999, now=1100)
    config[0]["not_after"] = 1301
    monkeypatch.setenv(RING, json.dumps(config))
    with pytest.raises(ValueError):
        implementation.verify_trusted_signature(ROLE, message, new.sign(message),
                                                issued_at=1000, now=1100)
    monkeypatch.setenv(RING, json.dumps([config[1]]))
    with pytest.raises(InvalidSignature):
        implementation.verify_trusted_signature(ROLE, message, old.sign(message),
                                                issued_at=999, now=1100)


def test_packaged_implementations_are_identical():
    assert Path(controller.__file__).read_bytes() == Path(agent.__file__).read_bytes()
