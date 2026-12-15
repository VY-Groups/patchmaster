"""Controller-only direct patch authorization and configured TLS trust."""
import base64
import hashlib
import ipaddress
import json
import os
import re
import ssl
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from trust_keys import verify_trusted_signature, validate_signing_key

DOMAIN = b"PatchMaster/agent-patch-execution/v1\x00"
ID = re.compile(r"[0-9a-f]{32}")
PACKAGE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9.+_-]{0,199}")
OPTIONS = {"dry_run", "auto_snapshot", "auto_rollback", "security_only",
           "exclude_kernel", "auto_reboot"}
FIELDS = OPTIONS | {"execution_id", "packages", "hold"}


def _json(body):
    return json.dumps(body, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def canonical(body):
    return DOMAIN + _json(body)


def trusted_agent_transport(host):
    """Resolve a controller-configured HTTPS origin and registered token."""
    identity, token = host.agent_id, host.agent_token
    if (not isinstance(identity, str) or not identity.strip()
            or not isinstance(token, str) or not token.strip()):
        raise ValueError("Registered agent identity required")
    try:
        address = ipaddress.ip_address(host.ip)
        if "%" in host.ip:
            raise ValueError("Scoped address")
        trust = json.loads(os.environ.get("PM_AGENT_EXECUTION_TLS_MAP", "{}"))
        entry = trust[identity]
        if set(entry) != {"ip", "port", "ca_file"} or ipaddress.ip_address(entry["ip"]) != address:
            raise ValueError("Trust entry mismatch")
        port, ca_file = entry["port"], entry["ca_file"]
        if type(port) is not int or not 1 <= port <= 65535 or not os.path.isabs(ca_file):
            raise ValueError("Invalid TLS configuration")
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
        tls.load_verify_locations(cafile=ca_file)
    except (KeyError, TypeError, ValueError, OSError, AttributeError):
        raise ValueError("Per-agent execution TLS trust unavailable") from None
    authority = f"[{address}]" if address.version == 6 else str(address)
    return f"https://{authority}:{port}", tls, {"Authorization": "Bearer " + token.strip()}


def signed_patch_request(host, request, *, requester_id):
    """Only call after RBAC, registered identity and current license checks.

    The direct administrator path is not an independent rollout approval.
    No user-controlled URL, public key, CA, or global token fallback.
    """
    if not isinstance(request, dict) or set(request) - FIELDS:
        raise ValueError("Unsupported signed patch fields")
    execution_id = request.get("execution_id")
    if not isinstance(execution_id, str) or not ID.fullmatch(execution_id):
        raise ValueError("Stable 32-character lowercase hex execution_id required")
    for field in ("packages", "hold"):
        values = request.get(field, [])
        if (not isinstance(values, list) or len(values) > 10000
                or any(not isinstance(value, str) or not PACKAGE.fullmatch(value) for value in values)
                or len(values) != len(set(values))):
            raise ValueError("Invalid package selection")
    if request.get("hold"):
        raise ValueError("Verified hold enforcement unavailable")
    if any(type(request[k]) is not bool for k in OPTIONS if k in request):
        raise ValueError("Patch options must be JSON booleans")
    if request.get("dry_run", False):
        raise ValueError("Mutation grant cannot authorize a dry run")
    if request.get("auto_snapshot", True) is not True:
        raise ValueError("Pre-patch snapshot required for signed execution")
    identity = host.agent_id
    token = host.agent_token
    if (not isinstance(identity, str) or not identity.strip()
            or not isinstance(token, str) or not token.strip()
            or type(requester_id) is not int or requester_id <= 0):
        raise ValueError("Registered agent and requester identity required")
    origin, tls, headers = trusted_agent_transport(host)
    try:
        seed = base64.b64decode(os.environ.get("PM_AGENT_EXECUTION_SIGNING_KEY", ""), validate=True)
        key = Ed25519PrivateKey.from_private_bytes(seed)
    except (ValueError, TypeError):
        raise ValueError("Execution signing authority unavailable") from None
    payload = dict(request)
    payload["dry_run"] = False
    issued = int(time.time())
    validate_signing_key("PM_AGENT_EXECUTION_PUBLIC_KEY", key, now=issued)
    body = {"version": 1, "operation": "patch", "agent_id": identity,
            "execution_id": execution_id, "requester_id": requester_id,
            "payload_sha256": hashlib.sha256(_json(payload)).hexdigest(),
            "issued_at": issued, "expires_at": issued + 300}
    payload["authorization"] = {
        "body": body, "signature": base64.b64encode(key.sign(canonical(body))).decode("ascii"),
    }
    return payload, origin + "/patch/execute", tls, headers


def _authorized_independent_request(host, request, *, requester_id, operation, fields, key_name, endpoint):
    """Forward only independently authorized content; never sign arbitrary uploads."""
    try:
        if not isinstance(request, dict) or set(request) != fields | {"authorization"}:
            raise ValueError("Explicit independent authorization required")
        payload = {key: value for key, value in request.items() if key != "authorization"}
        grant = request["authorization"]
        body = grant["body"]
        if set(grant) != {"body", "signature"} or set(body) != {
            "version", "operation", "agent_id", "execution_id", "requester_id",
            "payload_sha256", "issued_at", "expires_at",
        }:
            raise ValueError("Invalid artifact authorization")
        if (type(body["version"]) is not int or body["version"] != 1
                or body["operation"] != operation or body["agent_id"] != host.agent_id
                or not isinstance(payload["execution_id"], str) or not ID.fullmatch(payload["execution_id"])
                or body["execution_id"] != payload["execution_id"]
                or type(body["requester_id"]) is not int or body["requester_id"] != requester_id
                or body["payload_sha256"] != hashlib.sha256(_json(payload)).hexdigest()
                or type(body["issued_at"]) is not int or type(body["expires_at"]) is not int
                or not body["issued_at"] <= int(time.time()) < body["expires_at"]
                or not 0 < body["expires_at"] - body["issued_at"] <= 300):
            raise ValueError("Artifact authorization scope mismatch")
        verify_trusted_signature(key_name, canonical(body),
                                 base64.b64decode(grant["signature"], validate=True),
                                 issued_at=body["issued_at"], now=int(time.time()))
    except (TypeError, ValueError, KeyError, InvalidSignature, AttributeError, OverflowError):
        raise ValueError("Independent artifact authorization required") from None
    origin, tls, headers = trusted_agent_transport(host)
    return request, origin + endpoint, tls, headers


def authorized_offline_request(host, request, *, requester_id):
    return _authorized_independent_request(
        host, request, requester_id=requester_id, operation="offline_install",
        fields={"execution_id", "artifacts"}, key_name="PM_AGENT_ARTIFACT_PUBLIC_KEY",
        endpoint="/offline/install",
    )


def authorized_backup_request(host, request, *, requester_id):
    return _authorized_independent_request(
        host, request, requester_id=requester_id, operation="backup_recovery",
        fields={"execution_id", "config_id", "backup_log_id", "artifact"},
        key_name="PM_AGENT_RECOVERY_PUBLIC_KEY", endpoint="/backup/restore",
    )


def signed_service_policy_request(host, request, *, requester_id):
    from service_policy_protocol import validate_service_policy

    validate_service_policy(request)
    if type(requester_id) is not int or requester_id <= 0:
        raise ValueError("Registered requester required")
    origin, tls, headers = trusted_agent_transport(host)
    try:
        seed = base64.b64decode(os.environ.get("PM_AGENT_EXECUTION_SIGNING_KEY", ""), validate=True)
        key = Ed25519PrivateKey.from_private_bytes(seed)
    except (ValueError, TypeError):
        raise ValueError("Execution signing authority unavailable") from None
    payload = dict(request)
    issued = int(time.time())
    validate_signing_key("PM_AGENT_EXECUTION_PUBLIC_KEY", key, now=issued)
    body = {"version": 1, "operation": "service_policy", "agent_id": host.agent_id,
            "execution_id": payload["execution_id"], "requester_id": requester_id,
            "payload_sha256": hashlib.sha256(_json(payload)).hexdigest(),
            "issued_at": issued, "expires_at": issued + 300}
    payload["authorization"] = {
        "body": body, "signature": base64.b64encode(key.sign(canonical(body))).decode("ascii"),
    }
    return payload, origin + "/policy/apply", tls, headers
