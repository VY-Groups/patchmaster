"""Controller/agent wire compatibility and fail-closed trust configuration."""
import base64
import ssl
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from execution_authority import signed_patch_request
from agent.agent_parts.execution_authorization import verified_grant


def test_controller_grant_matches_agent_verifier(monkeypatch):
    key = Ed25519PrivateKey.generate()
    seed = key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                             serialization.NoEncryption())
    public = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    monkeypatch.setenv("PM_AGENT_EXECUTION_SIGNING_KEY", base64.b64encode(seed).decode())
    monkeypatch.setenv("PM_AGENT_EXECUTION_PUBLIC_KEY", base64.b64encode(public).decode())
    monkeypatch.setenv("PM_AGENT_EXECUTION_ID", "host-one")
    monkeypatch.setenv("PM_AGENT_EXECUTION_TLS_MAP",
                       '{"host-one":{"ip":"192.0.2.10","port":9443,"ca_file":"/test/ca.pem"}}')
    monkeypatch.setattr(ssl.SSLContext, "load_verify_locations", lambda self, **kwargs: None)
    host = SimpleNamespace(agent_id="host-one", ip="192.0.2.10", agent_token="fixture-token")
    request = {"execution_id": "a" * 32, "packages": ["libssl-dev"]}
    payload, url, tls, headers = signed_patch_request(host, request, requester_id=1)
    assert url == "https://192.0.2.10:9443/patch/execute"
    assert tls.check_hostname and tls.verify_mode == ssl.CERT_REQUIRED
    assert headers == {"Authorization": "Bearer fixture-token"}
    grant = payload.pop("authorization")
    assert verified_grant(payload, grant)
    assert not verified_grant({**payload, "packages": ["other"]}, grant)
    monkeypatch.setenv("PM_AGENT_EXECUTION_ID", "host-two")
    assert not verified_grant(payload, grant)
    host.ip = "192.0.2.11"
    with pytest.raises(ValueError, match="TLS trust"):
        signed_patch_request(host, request, requester_id=1)


def test_missing_execution_identity_or_unknown_fields_refused():
    host = SimpleNamespace(agent_id="host", ip="192.0.2.1", agent_token="")
    with pytest.raises(ValueError, match="identity"):
        signed_patch_request(host, {"execution_id": "a" * 32}, requester_id=1)
    with pytest.raises(ValueError, match="Unsupported"):
        signed_patch_request(host, {"execution_id": "a" * 32, "extra_flags": ["bad"]}, requester_id=1)
