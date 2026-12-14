"""Independent post-reboot fence reconciliation; never replay or infer success."""
import base64
import hashlib
import json
import os
import re
import time

from . import _hub

DOMAIN = b"PatchMaster/agent-post-reboot-reconciliation/v1\x00"
CHECKS = {"endpoint_quiescent", "package_inventory_verified", "service_health",
          "data_integrity", "recovery_evidence_verified"}
HASH = re.compile(r"[0-9a-f]{64}")


def canonical(body):
    return DOMAIN + json.dumps(body, sort_keys=True, separators=(",", ":"),
                               allow_nan=False).encode("utf-8")


def reconciliation_challenge(execution_id):
    from .execution_authorization import _read_admission

    admission = _read_admission(execution_id)
    path = os.path.join(_hub.STATE_DIR, "patch-execution.active")
    with open(path, "rb") as handle:
        raw = handle.read(8192)
    marker = json.loads(raw)
    boot = _hub._kernel_boot_id()
    if (not isinstance(marker, dict) or not boot or not admission.get("boot_id")
            or marker.get("boot_id") != admission["boot_id"] or boot == admission["boot_id"]
            or not admission.get("fence_id") or marker.get("fence_id") != admission["fence_id"]):
        raise ValueError("A different verified kernel boot and matching execution fence are required")
    return {"execution_id": execution_id, "agent_id": admission["agent_id"],
            "payload_sha256": admission["payload_sha256"], "fence_id": admission["fence_id"],
            "fence_sha256": hashlib.sha256(raw).hexdigest(),
            "prior_boot_id": admission["boot_id"], "current_boot_id": boot}


def verified_attestation(challenge, attestation, now=None):
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError:
        return False
    try:
        if not isinstance(attestation, dict) or set(attestation) != {"body", "signature"}:
            return False
        body = attestation["body"]
        if not isinstance(body, dict) or set(body) != {
            "version", "challenge", "checks", "report_sha256", "issued_at", "expires_at",
        }:
            return False
        clock = int(time.time()) if now is None else now
        issued, expiry = body["issued_at"], body["expires_at"]
        checks = body["checks"]
        if (type(body["version"]) is not int or body["version"] != 1
                or body["challenge"] != challenge
                or type(issued) is not int or type(expiry) is not int
                or not issued <= clock < expiry or not 0 < expiry - issued <= 300
                or not isinstance(body["report_sha256"], str)
                or not HASH.fullmatch(body["report_sha256"])
                or not isinstance(checks, dict) or set(checks) != CHECKS
                or any(value is not True for value in checks.values())):
            return False
        key = base64.b64decode(os.environ.get("PM_AGENT_RECONCILIATION_PUBLIC_KEY", ""), validate=True)
        Ed25519PublicKey.from_public_bytes(key).verify(
            base64.b64decode(attestation["signature"], validate=True), canonical(body))
        return True
    except (TypeError, ValueError, KeyError, InvalidSignature, OverflowError):
        return False


def reconcile_after_reboot(execution_id, attestation):
    """Persist independent evidence, then release only the original crash fence.

    A process restart on the same kernel boot cannot prove no remote worker
    survived. This path requires actual Linux boot-ID change. Windows and
    other platforms without reliable identity remain fenced.
    """
    with _hub._JOB_ADMISSION_LOCK:
        if _hub.JOB_STATUS.get("state") == "running":
            return {"error": "Active worker; reconciliation refused"}, 409
        try:
            challenge = reconciliation_challenge(execution_id)
        except (OSError, ValueError, TypeError, AttributeError):
            return {"error": "Matching post-reboot execution fence unavailable"}, 409
        if not verified_attestation(challenge, attestation):
            return {"error": "Independent post-reboot attestation required"}, 403
        path = os.path.join(_hub.STATE_DIR, "reconciliation-" + challenge["fence_id"])
        try:
            # One process owns the release. An interrupted reconciliation
            # leaves evidence/fence for manual inspection, never blind retry.
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return {"error": "Reconciliation already claimed; inspect durable evidence"}, 409
        except OSError:
            return {"error": "Reconciliation storage unavailable"}, 503
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({"accepted_at": int(time.time()), "attestation": attestation}, handle,
                          allow_nan=False)
                handle.flush()
                os.fsync(handle.fileno())
            _hub._sync_execution_directory()
            if reconciliation_challenge(execution_id) != challenge:
                raise ValueError("Fence identity changed")
            if not verified_attestation(challenge, attestation):
                raise ValueError("Attestation expired")
            _hub._release_execution_fence(os.path.join(_hub.STATE_DIR, "patch-execution.active"))
        except (OSError, ValueError, TypeError, AttributeError):
            return {"error": "Reconciliation interrupted; inspect durable evidence"}, 503
    return {"execution_id": execution_id, "reconciled": True,
            "report_sha256": attestation["body"]["report_sha256"],
            "execution_success_inferred": False}, 200
