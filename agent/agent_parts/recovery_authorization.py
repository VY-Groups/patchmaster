"""Independent, host-bound, single-use authorization for package recovery."""
import base64
import hashlib
import json
import os
import re
import time

from . import _hub

DOMAIN = b"PatchMaster/agent-package-recovery/v1\x00"
HEX = re.compile(r"[0-9a-f]{64}")
NONCE = re.compile(r"[0-9a-f]{32}")


def canonical(body):
    return DOMAIN + json.dumps(body, sort_keys=True, separators=(",", ":"),
                               allow_nan=False).encode("utf-8")


def verified_authorization(name, authorization, now=None):
    """Return a verified body, never trust a key supplied by the requester."""
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError:
        return None
    try:
        if not isinstance(authorization, dict) or set(authorization) != {"body", "signature"}:
            return None
        body = authorization["body"]
        if not isinstance(body, dict) or set(body) != {
            "version", "operation", "agent_id", "snapshot", "snapshot_sha256",
            "nonce", "issued_at", "expires_at",
        }:
            return None
        identity = os.environ.get("PM_AGENT_EXECUTION_ID", "")
        if (not identity or body["agent_id"] != identity or type(body["version"]) is not int
                or body["version"] != 1 or body["operation"] != "package_rollback"
                or body["snapshot"] != name):
            return None
        if (not isinstance(body["snapshot_sha256"], str)
                or not HEX.fullmatch(body["snapshot_sha256"])
                or not isinstance(body["nonce"], str) or not NONCE.fullmatch(body["nonce"])):
            return None
        issued, expires = body["issued_at"], body["expires_at"]
        clock = int(time.time()) if now is None else now
        if (type(issued) is not int or type(expires) is not int
                or not issued <= clock < expires or not 0 < expires - issued <= 300):
            return None
        key = base64.b64decode(os.environ.get("PM_AGENT_RECOVERY_PUBLIC_KEY", ""), validate=True)
        signature = base64.b64decode(authorization["signature"], validate=True)
        Ed25519PublicKey.from_public_bytes(key).verify(signature, canonical(body))
        return body
    except (TypeError, ValueError, KeyError, InvalidSignature, OverflowError):
        return None


def recover_snapshot(name, authorization):
    body = verified_authorization(name, authorization)
    if body is None:
        return {"success": False, "error": "Independent recovery authorization required"}, 403
    with _hub._JOB_ADMISSION_LOCK:
        if _hub.JOB_STATUS["state"] == "running":
            return {"success": False, "error": "Another job is already running"}, 409
        try:
            fence = _hub._claim_patch_execution("snapshot_rollback")
        except OSError:
            return {"success": False, "error": "Execution reconciliation required"}, 409
        # Do not accept an expired permit after waiting for admission.
        if verified_authorization(name, authorization) is None:
            _hub._release_execution_fence(fence)
            return {"success": False, "error": "Recovery authorization expired"}, 403
        nonce_path = os.path.join(_hub.STATE_DIR, "recovery-used-" + body["nonce"])
        try:
            fd = os.open(nonce_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            _hub._release_execution_fence(fence)
            return {"success": False, "error": "Recovery authorization already consumed"}, 409
        except OSError:
            # Keep the fence when durable state is unavailable.
            return {"success": False, "error": "Recovery admission storage unavailable"}, 503
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as receipt:
                json.dump({"authorization_sha256": hashlib.sha256(canonical(body)).hexdigest()}, receipt)
                receipt.flush()
                os.fsync(receipt.fileno())
            _hub._sync_execution_directory()
        except OSError:
            return {"success": False, "error": "Recovery admission storage unavailable"}, 503
        _hub.JOB_STATUS.update(state="running", current_job="snapshot_rollback",
                               started_at=time.time(), progress=0, log=[], last_result=None)
    result = {"success": False, "verified": False, "error": "Recovery interrupted"}
    try:
        observed = _hub._rollback_snapshot(name, expected_sha256=body["snapshot_sha256"])
        if isinstance(observed, dict):
            result = dict(observed)
        result["success"] = result.get("success") is True and result.get("verified") is True
        result["recovery_nonce"] = body["nonce"]
        result["snapshot_sha256"] = body["snapshot_sha256"]
    except Exception:
        result = {"success": False, "verified": False, "error": "Recovery interrupted",
                  "recovery_nonce": body["nonce"]}
    with _hub._JOB_ADMISSION_LOCK:
        try:
            _hub.record_job({"type": "authorized_package_recovery", "result": result,
                             "authorization_sha256": hashlib.sha256(canonical(body)).hexdigest(),
                             "ts": time.time()})
            if result["success"]:
                _hub._release_execution_fence(fence)
        except Exception:
            result = {"success": False, "verified": False,
                      "error": "Durable recovery result unavailable", "reconciliation_required": True}
        _hub.JOB_STATUS.update(state="success" if result["success"] else "failed",
                               last_result=result, progress=100)
    return result, 200 if result["success"] else 500
