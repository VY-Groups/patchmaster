"""Verify controller patch grants; consume each execution ID durably once."""
import base64
import hashlib
import json
import os
import re
import time
import tempfile

from . import _hub
from .trust_keys import verify_trusted_signature

DOMAIN = b"PatchMaster/agent-patch-execution/v1\x00"
ID = re.compile(r"[0-9a-f]{32}")


def canonical(body):
    return DOMAIN + json.dumps(body, sort_keys=True, separators=(",", ":"),
                               allow_nan=False).encode("utf-8")


def payload_hash(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode("utf-8")).hexdigest()


def verified_grant(payload, grant, now=None, *, operation="patch"):
    try:
        from cryptography.exceptions import InvalidSignature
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
                or operation not in ("patch", "offline_install", "backup_recovery", "service_policy")
                or body["operation"] != operation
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
        key_name = {"offline_install": "PM_AGENT_ARTIFACT_PUBLIC_KEY",
                    "backup_recovery": "PM_AGENT_RECOVERY_PUBLIC_KEY",
                    "patch": "PM_AGENT_EXECUTION_PUBLIC_KEY",
                    "service_policy": "PM_AGENT_EXECUTION_PUBLIC_KEY"}[operation]
        signature = base64.b64decode(grant["signature"], validate=True)
        verify_trusted_signature(key_name, canonical(body), signature, issued_at=issued, now=clock)
        return body
    except (ValueError, TypeError, KeyError, InvalidSignature, OverflowError):
        return None


def consume_grant(payload, grant, *, operation="patch"):
    """Called only under the worker admission lock and persistent host fence."""
    body = verified_grant(payload, grant, operation=operation)
    if body is None:
        raise ValueError("Invalid execution authorization")
    execution_id = body["execution_id"]
    with open(os.path.join(_hub.STATE_DIR, "patch-execution.active"), encoding="utf-8") as handle:
        fence = json.load(handle)
    if (not isinstance(fence, dict) or not isinstance(fence.get("fence_id"), str)
            or not ID.fullmatch(fence["fence_id"])):
        raise OSError("Persistent execution fence identity unavailable")
    path = os.path.join(_hub.STATE_DIR, "execution-used-" + execution_id)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise ValueError("Execution already consumed") from None
    with os.fdopen(fd, "w", encoding="utf-8") as receipt:
        json.dump({"execution_id": execution_id, "agent_id": body["agent_id"],
                   "payload_sha256": body["payload_sha256"],
                   "grant_sha256": hashlib.sha256(canonical(body)).hexdigest(),
                   "fence_id": fence["fence_id"], "boot_id": fence.get("boot_id")}, receipt)
        receipt.flush()
        os.fsync(receipt.fileno())
    _hub._sync_execution_directory()
    return execution_id


def _read_admission(execution_id):
    if not isinstance(execution_id, str) or not ID.fullmatch(execution_id):
        raise ValueError("Invalid execution identity")
    path = os.path.join(_hub.STATE_DIR, "execution-used-" + execution_id)
    with open(path, encoding="utf-8") as handle:
        record = json.load(handle)
    if (record.get("execution_id") != execution_id
            or record.get("agent_id") != os.environ.get("PM_AGENT_EXECUTION_ID")
            or not re.fullmatch(r"[0-9a-f]{64}", record.get("payload_sha256", ""))):
        raise ValueError("Invalid execution admission")
    return record


def persist_execution_result(execution_id, state, result):
    """Write a bounded, correlated outcome before releasing the worker fence."""
    admission = _read_admission(execution_id)
    reboot_pending = (result.get("reboot_scheduled") is True
                      or result.get("status") in ("reboot_scheduled", "shutdown_scheduled"))
    receipt = {**admission, "state": "reboot_pending" if reboot_pending else state,
               "completed_at": int(time.time()),
               "success": state == "success" and not reboot_pending,
               # Unknown execution is not equivalent to no mutation.
               "execution_performed": (result.get("execution_performed")
                                       if type(result.get("execution_performed")) is bool else None),
               "reboot_required": result.get("reboot_required") is True,
               "rollback_verified": isinstance(result.get("rollback"), dict)
                                    and result["rollback"].get("verified") is True
                                    and result["rollback"].get("success") is True}
    if (result.get("recovery_scope") == "isolated_artifact_copy"
            and result.get("artifact_verified") is True and state == "success"
            and isinstance(result.get("artifact_sha256"), str)
            and re.fullmatch(r"[0-9a-f]{64}", result["artifact_sha256"])):
        receipt.update(recovery_scope="isolated_artifact_copy", artifact_verified=True,
                       artifact_sha256=result["artifact_sha256"])
    if (state == "success" and result.get("policy_verified") is True
            and result.get("observed_state") in ("active", "inactive")
            and result.get("previous_state") in ("active", "inactive")
            and isinstance(result.get("unit"), str)):
        receipt.update(policy_verified=True, unit=result["unit"],
                       previous_state=result["previous_state"], observed_state=result["observed_state"])
    fd, temporary = tempfile.mkstemp(prefix=".execution-result-", dir=_hub.STATE_DIR)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(receipt, handle, allow_nan=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, os.path.join(_hub.STATE_DIR, "execution-result-" + execution_id))
        _hub._sync_execution_directory()
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_execution_result(execution_id):
    admission = _read_admission(execution_id)
    try:
        with open(os.path.join(_hub.STATE_DIR, "execution-result-" + execution_id),
                  encoding="utf-8") as handle:
            result = json.load(handle)
    except FileNotFoundError:
        running = (_hub.JOB_STATUS.get("execution_id") == execution_id
                   and _hub.JOB_STATUS.get("state") == "running")
        result = {**admission, "state": "running" if running else "uncertain",
                  "success": False}
    if (not isinstance(result, dict) or any(result.get(key) != value for key, value in admission.items())
            or result.get("state") not in ("running", "uncertain", "success", "failed", "reboot_pending")
            or type(result.get("success")) is not bool
            or result["success"] != (result["state"] == "success")):
        raise ValueError("Invalid execution outcome")
    result["host_fenced"] = os.path.lexists(os.path.join(_hub.STATE_DIR, "patch-execution.active"))
    from .execution_reconciliation import reconciliation_challenge
    if result["host_fenced"]:
        try:
            result["reconciliation_challenge"] = reconciliation_challenge(execution_id)
        except (OSError, ValueError, TypeError, AttributeError):
            pass
    return result
