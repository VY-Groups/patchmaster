"""Signed offline evidence acceptance and refusal regressions."""
import asyncio
import base64
import copy
import hashlib
import time
from unittest.mock import AsyncMock, MagicMock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import airgap
from evidence import _hash_payload


def _signed():
    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    payload = {"ok": True}
    digest = _hash_payload(payload)
    now = int(time.time())
    bundle = {"format": "pm-airgap-evidence-v1", "job_id": "job-1",
              "tenant_id": "tenant-1", "item_count": 1, "previous_bundle_hash": None,
              "signer_key_id": "test-authority", "issued_at": now-1, "expires_at": now+60,
              "bundle_hash": hashlib.sha256((digest+"job-1").encode()).hexdigest(),
              "items": [{"step": "patch", "kind": "result", "payload": payload, "payload_hash": digest}]}
    bundle["signature"] = base64.b64encode(key.sign(airgap.signed_manifest_bytes(bundle))).decode()
    policy = {"tenant_id": "tenant-1", "trusted_keys": {"test-authority": base64.b64encode(public).decode()}}
    return bundle, policy, now


def test_signed_manifest_refuses_tamper_expiry_revocation_and_wrong_tenant():
    bundle, policy, now = _signed()
    assert airgap.validate_trusted_bundle(bundle, policy, now)[0]
    for field, value in (("tenant_id", "other"), ("signature", ""), ("signer_key_id", "unknown")):
        changed = dict(bundle, **{field: value})
        assert not airgap.validate_trusted_bundle(changed, policy, now)[0]
    changed = copy.deepcopy(bundle)
    changed["items"][0]["step"] = "tampered"
    assert not airgap.validate_trusted_bundle(changed, policy, now)[0]
    changed = copy.deepcopy(bundle)
    changed["items"][0]["payload"]["ok"] = False
    assert not airgap.validate_trusted_bundle(changed, policy, now)[0]
    assert not airgap.validate_trusted_bundle(bundle, policy, now+61)[0]
    assert not airgap.validate_trusted_bundle(bundle, {**policy, "revoked_keys": ["test-authority"]}, now)[0]


def test_import_records_source_receipt_and_refuses_replay(monkeypatch):
    bundle, policy, _ = _signed()
    session = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = None
    session.execute.return_value = result
    session.add = MagicMock()
    create = AsyncMock(return_value=MagicMock(id=7))
    monkeypatch.setattr(airgap, "create_bundle", create)
    assert asyncio.run(airgap.import_bundle(session, bundle, policy))["ok"]
    assert create.return_value.storage_ref == "airgap:" + bundle["bundle_hash"]
    stored = session.add.call_args.args[0]
    import json
    record = json.loads(stored.record)
    assert stored.bundle_id == 7
    assert record["manifest"] == bundle
    receipt = create.call_args.kwargs["items"][-1]
    assert receipt["payload_ref"] == "airgap-manifest:sha256:" + receipt["payload"]["record_hash"]
    result.scalar_one_or_none.return_value = 10
    assert not asyncio.run(airgap.import_bundle(session, bundle, policy))["ok"]
    create.assert_awaited_once()
