"""Independent recovery evidence cannot be replaced with a success flag."""
import base64
import copy
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization

import recovery_attestation as ra


@pytest.fixture
def evidence(monkeypatch):
    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    monkeypatch.setenv("PM_RECOVERY_VERIFIER_PUBLIC_KEY", base64.b64encode(public).decode())
    monkeypatch.setattr(ra.time, "time", lambda: 3000)
    challenge = {"version": 1, "run_id": 1, "source_host_id": 2, "target_host_id": 3,
                 "config_id": 4, "backup_log_id": 5, "requester_id": 6, "approver_id": 7,
                 "issued_at": 1000, "approved_at": 1100, "expires_at": 1000 + ra.CHALLENGE_TTL,
                 "backup_completed_at": 900, "artifact_sha256": "a" * 64,
                 "source_agent_id": "source-fixture", "tenant_id": None}
    body = {"challenge": challenge, "started_at": 1200, "completed_at": 1500,
            "recovered_data_at": 800, "observed_artifact_sha256": "a" * 64,
            "report_sha256": "b" * 64, "checks": {name: True for name in ra.CHECKS}}
    receipt = {"body": body, "signature": base64.b64encode(key.sign(ra.canonical(body))).decode()}
    return key, challenge, receipt


def test_verifies_independent_receipt_and_current_source(evidence):
    _, challenge, receipt = evidence
    assert ra.verify_receipt(challenge, receipt, require_submission_window=True)
    run = SimpleNamespace(id=1, host_id=2, config_id=4, backup_log_id=5,
                          status="success", summary={"challenge": challenge, "receipt": receipt})
    host = SimpleNamespace(id=2, tenant_id=None, agent_id="source-fixture")
    assert ra.verified_run(run, host, max_age_seconds=86400)
    host.agent_id = "replacement"
    assert not ra.verified_run(run, host, max_age_seconds=86400)
    assert not ra.verified_run(run, max_age_seconds=1)


def test_even_signed_false_health_and_wrong_digest_are_rejected(evidence):
    key, challenge, receipt = evidence
    for change in ("health", "digest", "same_admin", "before_approval"):
        candidate = copy.deepcopy(receipt)
        body = candidate["body"]
        if change == "health":
            body["checks"]["post_reboot_health"] = False
        elif change == "digest":
            body["observed_artifact_sha256"] = "c" * 64
        elif change == "same_admin":
            body["challenge"]["approver_id"] = body["challenge"]["requester_id"]
        else:
            body["started_at"] = 1001
        candidate["signature"] = base64.b64encode(key.sign(ra.canonical(body))).decode()
        assert not ra.verify_receipt(body["challenge"], candidate)


def test_tampering_and_missing_authority_rejected(evidence, monkeypatch):
    _, challenge, receipt = evidence
    altered = copy.deepcopy(receipt)
    altered["body"]["completed_at"] += 1
    assert not ra.verify_receipt(challenge, altered)
    assert not ra.verify_receipt(challenge, receipt, now=challenge["expires_at"], require_submission_window=True)
    monkeypatch.delenv("PM_RECOVERY_VERIFIER_PUBLIC_KEY")
    assert not ra.verify_receipt(challenge, receipt)
