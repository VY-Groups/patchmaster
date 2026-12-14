"""Verify controller patch grants; consume each execution ID durably once."""
import base64
import hashlib
import json
import os
import re
import time

from . import _hub

DOMAIN = b"PatchMaster/agent-patch-execution/v1\x00"
ID = re.compile(r"[0-9a-f]{32}")


def canonical(body):
    return DOMAIN + json.dumps(body, sort_keys=True, separators=(",", ":"),
                               allow_nan=False).encode("utf-8")


def payload_hash(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode("utf-8")).hexdigest()


def verified_grant(payload, grant, now=None):
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError:
        return None
    try:
        if not isinstance(grant, dict) or set(grant) != {"body", "signature"}:
            return None
        body = grant["body"]
        if not isinstance(body, dict) or set(body) != {
            "version", "operation", "agent_id", "execution_id", "requester_id",
            "payload_sha256", "issued_at", "expires_at",
        }:
            return None
        identity = os.environ.get("PM_AGENT_EXECUTION_ID", "")
        if (not identity or body["agent_id"] != identity
                or type(body["version"]) is not int or body["version"] != 1
                or body["operation"] != "patch"
                or type(body["requester_id"]) is not int or body["requester_id"] <= 0
                or not isinstance(body["execution_id"], str) or not ID.fullmatch(body["execution_id"])
                or body["execution_id"] != payload.get("execution_id")
                or body["payload_sha256"] != payload_hash(payload)):
            return None
        clock = int(time.time()) if now is None else now
        issued, expiry = body["issued_at"], body["expires_at"]
        if (type(issued) is not int or type(expiry) is not int
                or not issued <= clock < expiry or not 0 < expiry - issued <= 300):
            return None
        key = base64.b64decode(os.environ.get("PM_AGENT_EXECUTION_PUBLIC_KEY", ""), validate=True)
        signature = base64.b64decode(grant["signature"], validate=True)
        Ed25519PublicKey.from_public_bytes(key).verify(signature, canonical(body))
        return body
    except (ValueError, TypeError, KeyError, InvalidSignature, OverflowError):
        return None


def consume_grant(payload, grant):
    """Called only under the worker admission lock and persistent host fence."""
    body = verified_grant(payload, grant)
    if body is None:
        raise ValueError("Invalid execution authorization")
    execution_id = body["execution_id"]
    path = os.path.join(_hub.STATE_DIR, "execution-used-" + execution_id)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise ValueError("Execution already consumed") from None
    with os.fdopen(fd, "w", encoding="utf-8") as receipt:
        json.dump({"execution_id": execution_id, "payload_sha256": body["payload_sha256"],
                   "grant_sha256": hashlib.sha256(canonical(body)).hexdigest()}, receipt)
        receipt.flush()
        os.fsync(receipt.fileno())
    _hub._sync_execution_directory()
    return execution_id
