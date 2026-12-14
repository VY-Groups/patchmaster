"""Independent recovery drill evidence; never executes a restore."""
from __future__ import annotations

import base64
import json
import os
import re
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

DOMAIN = b"PatchMaster/recovery-attestation/v1\0"
HASH = re.compile(r"[0-9a-f]{64}")
CHECKS = {"isolated_target", "backup_integrity", "restore_completed",
          "post_reboot_health", "service_health", "data_integrity"}
CHALLENGE_TTL = 86400


def trusted_verifier():
    try:
        raw = base64.b64decode(os.environ.get("PM_RECOVERY_VERIFIER_PUBLIC_KEY", ""), validate=True)
        return Ed25519PublicKey.from_public_bytes(raw)
    except (ValueError, TypeError):
        raise ValueError("Independent recovery verifier key unavailable") from None


def isolated_target_ids() -> set[int]:
    raw = os.environ.get("PM_RECOVERY_ISOLATED_HOST_IDS", "")
    if not raw:
        return set()
    parts = raw.split(",")
    if any(not p.strip().isdigit() or int(p.strip()) <= 0 for p in parts):
        raise ValueError("Invalid isolated recovery target configuration")
    return {int(p.strip()) for p in parts}


def canonical(body: dict) -> bytes:
    return DOMAIN + json.dumps(body, sort_keys=True, separators=(",", ":"),
                               allow_nan=False).encode("utf-8")


def verify_receipt(challenge, receipt, *, now: int | None = None,
                   require_submission_window: bool = False) -> bool:
    try:
        if not isinstance(challenge, dict) or not isinstance(receipt, dict) or set(receipt) != {"body", "signature"}:
            return False
        body = receipt["body"]
        if not isinstance(body, dict) or set(body) != {
            "challenge", "started_at", "completed_at", "recovered_data_at",
            "observed_artifact_sha256", "report_sha256", "checks"
        }:
            return False
        if body["challenge"] != challenge:
            return False
        if any(type(challenge.get(k)) is not int for k in
               ("run_id", "source_host_id", "target_host_id", "config_id", "backup_log_id",
                "requester_id", "approver_id", "issued_at", "approved_at", "expires_at", "backup_completed_at")):
            return False
        if (challenge.get("version") != 1 or challenge["source_host_id"] == challenge["target_host_id"]
                or challenge["requester_id"] == challenge["approver_id"]
                or not challenge["issued_at"] <= challenge["approved_at"] < challenge["expires_at"]
                or challenge["expires_at"] != challenge["issued_at"] + CHALLENGE_TTL):
            return False
        if any(type(body[k]) is not int for k in ("started_at", "completed_at", "recovered_data_at")):
            return False
        clock = int(time.time()) if now is None else now
        if not (0 < body["recovered_data_at"] <= challenge["backup_completed_at"] <= body["started_at"]
                and challenge["approved_at"] <= body["started_at"] < body["completed_at"]
                <= min(challenge["expires_at"], clock)):
            return False
        if require_submission_window and clock >= challenge["expires_at"]:
            return False
        if (not isinstance(body["observed_artifact_sha256"], str)
                or not HASH.fullmatch(body["observed_artifact_sha256"])
                or body["observed_artifact_sha256"] != challenge.get("artifact_sha256")
                or not isinstance(body["report_sha256"], str) or not HASH.fullmatch(body["report_sha256"])):
            return False
        checks = body["checks"]
        if not isinstance(checks, dict) or set(checks) != CHECKS or any(v is not True for v in checks.values()):
            return False
        signature = base64.b64decode(receipt["signature"], validate=True)
        trusted_verifier().verify(signature, canonical(body))
        return True
    except (KeyError, TypeError, ValueError, InvalidSignature, OverflowError):
        return False


def verified_run(run, host=None, *, max_age_seconds: int | None = None) -> bool:
    summary = run.summary or {}
    challenge = summary.get("challenge")
    receipt = summary.get("receipt")
    if (not isinstance(challenge, dict) or not isinstance(receipt, dict)
            or not verify_receipt(challenge, receipt)):
        return False
    if (str(getattr(run.status, "value", run.status)) != "success"
            or challenge["run_id"] != run.id or challenge["source_host_id"] != run.host_id
            or challenge["config_id"] != run.config_id or challenge["backup_log_id"] != run.backup_log_id):
        return False
    if host is not None and (host.id != run.host_id or host.agent_id != challenge.get("source_agent_id")
                            or host.tenant_id != challenge.get("tenant_id")):
        return False
    completed = receipt["body"]["completed_at"]
    return max_age_seconds is None or 0 <= int(time.time()) - completed <= max_age_seconds
