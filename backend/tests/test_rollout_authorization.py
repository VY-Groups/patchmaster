"""Approval signing, scope substitution, expiration, key rotation."""
import base64
import copy
import os

import pytest

import rollout_authorization as auth


@pytest.fixture
def authority(monkeypatch):
    monkeypatch.setenv("PM_EVIDENCE_SIGNING_KEY", base64.b64encode(os.urandom(32)).decode())
    monkeypatch.setattr(auth.time, "time", lambda: 10000)


def test_receipt_exact_scope_and_identity(authority):
    digest = "a" * 64
    receipt = auth.issue_receipt(1, 0, digest, 2)
    assert auth.verify_receipt(receipt, 1, 0, digest)
    assert not auth.verify_receipt(receipt, 2, 0, digest)
    assert not auth.verify_receipt(receipt, 1, 1, digest)
    assert not auth.verify_receipt(receipt, 1, 0, "b" * 64)
    for field, value in (("approver_id", 3), ("expires_at", 999999), ("version", True)):
        changed = copy.deepcopy(receipt)
        changed["body"][field] = value
        assert not auth.verify_receipt(changed, 1, 0, digest)


def test_expiry_rotation_and_missing_key(authority, monkeypatch):
    digest = "a" * 64
    receipt = auth.issue_receipt(1, 0, digest, 2)
    monkeypatch.setattr(auth.time, "time", lambda: 10000 + auth.TTL_SECONDS)
    assert not auth.verify_receipt(receipt, 1, 0, digest)
    monkeypatch.setattr(auth.time, "time", lambda: 10000)
    monkeypatch.setenv("PM_EVIDENCE_SIGNING_KEY", base64.b64encode(os.urandom(32)).decode())
    assert not auth.verify_receipt(receipt, 1, 0, digest)
    monkeypatch.delenv("PM_EVIDENCE_SIGNING_KEY")
    with pytest.raises(ValueError):
        auth.issue_receipt(1, 0, digest, 2)
    assert not auth.verify_receipt(receipt, 1, 0, digest)


@pytest.mark.parametrize("receipt", [None, {}, {"body": {}, "signature": ""}])
def test_malformed_receipts_fail_closed(authority, receipt):
    assert not auth.verify_receipt(receipt, 1, 0, "a" * 64)
