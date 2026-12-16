"""Controller-signed, short-lived rollout approval receipts."""
import base64
import json
import re
import time

from cryptography.exceptions import InvalidSignature

from evidence import _signing_key

TTL_SECONDS = 3600
DOMAIN = b"PatchMaster/rollout-approval/v1\0"


def _canonical(body: dict) -> bytes:
    return DOMAIN + json.dumps(body, sort_keys=True, separators=(",", ":"),
                               allow_nan=False).encode("utf-8")


def issue_receipt(run_id: int, ring_index: int, scope_digest: str, approver_id: int) -> dict:
    key = _signing_key()
    if key is None:
        raise ValueError("Approval signing key is required")
    if (type(run_id) is not int or run_id <= 0 or type(ring_index) is not int or ring_index < 0
            or type(approver_id) is not int or approver_id <= 0
            or not isinstance(scope_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", scope_digest)):
        raise ValueError("Invalid approval receipt input")
    issued = int(time.time())
    body = {"version": 1, "run_id": run_id, "ring_index": ring_index,
            "scope_digest": scope_digest, "approver_id": approver_id,
            "issued_at": issued, "expires_at": issued + TTL_SECONDS}
    return {"body": body, "signature": base64.b64encode(key.sign(_canonical(body))).decode("ascii")}


def verify_receipt(receipt, run_id: int, ring_index: int, scope_digest: str, *, now: int | None = None) -> bool:
    try:
        key = _signing_key()
        if key is None or not isinstance(receipt, dict) or set(receipt) != {"body", "signature"}:
            return False
        body = receipt["body"]
        if not isinstance(body, dict) or set(body) != {
            "version", "run_id", "ring_index", "scope_digest", "approver_id", "issued_at", "expires_at"
        }:
            return False
        if any(type(body[field]) is not int for field in (
            "version", "run_id", "ring_index", "approver_id", "issued_at", "expires_at"
        )):
            return False
        if (body["version"] != 1 or body["run_id"] != run_id or body["ring_index"] != ring_index
                or body["scope_digest"] != scope_digest or body["approver_id"] <= 0
                or body["expires_at"] != body["issued_at"] + TTL_SECONDS
                or not body["issued_at"] <= (int(time.time()) if now is None else now) < body["expires_at"]):
            return False
        signature = base64.b64decode(receipt["signature"], validate=True)
        key.public_key().verify(signature, _canonical(body))
        return True
    except (ValueError, TypeError, KeyError, InvalidSignature):
        return False
