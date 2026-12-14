"""Air-gap evidence import: integrity inspection and trusted signed acceptance."""
from __future__ import annotations

import base64
import hashlib
import json
import time
from typing import Optional

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from sqlalchemy import select, func

from evidence import create_bundle, _hash_payload
from models.db_models import EvidenceBundle


def _digest(value):
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def validate_bundle(bundle: dict) -> tuple[bool, list[str]]:
    """Structural integrity only; not a trust or authorization decision."""
    if not isinstance(bundle, dict):
        return False, ["not a dict"]
    items = bundle.get("items")
    if not isinstance(items, list) or len(items) > 10000:
        return False, ["invalid items"]
    if bundle.get("item_count", len(items)) != len(items):
        return False, ["item_count mismatch"]
    previous = bundle.get("previous_bundle_hash")
    if previous is not None and not _digest(previous):
        return False, ["invalid previous hash"]
    hashes = []
    for item in items:
        if not isinstance(item, dict) or "payload" not in item:
            return False, ["missing item payload"]
        digest = item.get("payload_hash")
        if not _digest(digest) or digest != _hash_payload(item["payload"]):
            return False, ["item payload hash mismatch"]
        hashes.append(digest)
    h = hashlib.sha256()
    if previous:
        h.update(previous.encode())
    for digest in sorted(hashes):
        h.update(digest.encode())
    h.update(str(bundle.get("job_id") or "").encode())
    if h.hexdigest() != bundle.get("bundle_hash"):
        return False, ["bundle_hash mismatch"]
    return True, []


def signed_manifest_bytes(bundle: dict) -> bytes:
    """Versioned domain separation; bind metadata, ordering and payloads."""
    manifest = {key: value for key, value in bundle.items() if key != "signature"}
    return b"PatchMaster-Airgap-Evidence-v1\x00" + json.dumps(
        manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False).encode("utf-8")


def validate_trusted_bundle(bundle: dict, policy: Optional[dict] = None,
                            now: Optional[int] = None) -> tuple[bool, list[str]]:
    ok, failures = validate_bundle(bundle)
    if not ok:
        return ok, failures
    if not policy or not isinstance(policy.get("trusted_keys"), dict):
        return False, ["trusted import policy required"]
    if "tenant_id" not in policy or "tenant_id" not in bundle or bundle["tenant_id"] != policy["tenant_id"]:
        return False, ["tenant mismatch"]
    if bundle.get("format") != "pm-airgap-evidence-v1" or not bundle["items"]:
        return False, ["unsupported manifest or empty evidence"]
    issuer = bundle.get("signer_key_id")
    if not isinstance(issuer, str) or issuer in policy.get("revoked_keys", []):
        return False, ["untrusted signer"]
    key = policy["trusted_keys"].get(issuer)
    if not key:
        return False, ["untrusted signer"]
    current = int(time.time()) if now is None else now
    issued, expiry = bundle.get("issued_at"), bundle.get("expires_at")
    if (type(issued) is not int or type(expiry) is not int or
            issued > current or expiry <= current or expiry <= issued or
            expiry - issued > 7 * 86400):
        return False, ["invalid manifest validity period"]
    job = bundle.get("job_id")
    tenant = bundle.get("tenant_id")
    if not isinstance(job, str) or not job or len(job) > 64:
        return False, ["invalid job identity"]
    if tenant is not None and (not isinstance(tenant, str) or len(tenant) > 64):
        return False, ["invalid tenant identity"]
    for item in bundle["items"]:
        for name, limit in (("step", 100), ("kind", 100), ("payload_ref", 500)):
            value = item.get(name)
            if value is not None and (not isinstance(value, str) or len(value) > limit):
                return False, ["invalid evidence metadata"]
    try:
        public = Ed25519PublicKey.from_public_bytes(base64.b64decode(key, validate=True))
        signature = base64.b64decode(bundle.get("signature", ""), validate=True)
        public.verify(signature, signed_manifest_bytes(bundle))
    except Exception:
        return False, ["manifest signature verification failed"]
    return True, []


async def import_bundle(session, bundle: dict, policy: Optional[dict] = None) -> dict:
    """Caller supplies controller-owned trust policy and commits transaction.

    PostgreSQL transaction lock serializes import replay checks. The local
    evidence record stores the source digest as a receipt, not a claim that
    its locally generated signature is the original sender's signature.
    """
    ok, failures = validate_trusted_bundle(bundle, policy)
    if not ok:
        return {"ok": False, "reason": "; ".join(failures)}
    receipt = "airgap:" + bundle["bundle_hash"]
    await session.execute(select(func.pg_advisory_xact_lock(780154321)))
    existing = (await session.execute(
        select(EvidenceBundle.id).where(EvidenceBundle.storage_ref == receipt)
    )).scalar_one_or_none()
    if existing is not None:
        return {"ok": False, "reason": "bundle already imported"}
    items = list(bundle["items"])
    items.append({"step": "offline_import", "kind": "source_receipt",
                  "payload": {"bundle_hash": bundle["bundle_hash"],
                              "signer_key_id": bundle["signer_key_id"],
                              "signature": bundle["signature"],
                              "manifest_hash": hashlib.sha256(signed_manifest_bytes(bundle)).hexdigest()}})
    local = await create_bundle(session, job_id=bundle["job_id"],
                                tenant_id=bundle["tenant_id"], items=items)
    local.storage_ref = receipt
    await session.flush()
    return {"ok": True, "imported": len(bundle["items"]), "source_hash": bundle["bundle_hash"]}
