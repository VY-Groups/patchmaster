"""Bounded, role-separated Ed25519 trust rotation.

Keep this small wire-compatible module identical in backend and agent packages.
Configuration is trusted operator input, never a request field.
"""
import base64
import json
import os

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

ROLES = {"PM_AGENT_EXECUTION_PUBLIC_KEY", "PM_AGENT_ARTIFACT_PUBLIC_KEY",
         "PM_AGENT_RECOVERY_PUBLIC_KEY", "PM_AGENT_RECONCILIATION_PUBLIC_KEY"}
MAX_GRANT_TTL = 300


def _raw(value):
    if not isinstance(value, str):
        raise ValueError("Invalid trust key")
    decoded = base64.b64decode(value, validate=True)
    if len(decoded) != 32:
        raise ValueError("Invalid Ed25519 public key length")
    return decoded


def _keyring(role):
    if role not in ROLES:
        raise ValueError("Invalid authority role")
    name = role.removesuffix("_PUBLIC_KEY") + "_KEYRING"
    if "PM_AGENT_TRUST_BUNDLE_PATH" in os.environ:
        # Explicit installed configuration is authoritative; no legacy fallback.
        if __package__:
            from .trust_bundle import load_installed_bundle
        else:
            from trust_bundle import load_installed_bundle
        body = load_installed_bundle()
        return parse_keyring(json.dumps(body["keyrings"][name], separators=(",", ":")))
    if name not in os.environ:
        return None
    return parse_keyring(os.environ[name])


def parse_keyring(raw):
    """Validate public-only configuration without changing live service state."""
    if not isinstance(raw, str) or len(raw) > 4096:
        raise ValueError("Trust configuration too large")
    entries = json.loads(raw)
    if not isinstance(entries, list) or not 1 <= len(entries) <= 2:
        raise ValueError("One active and at most one retiring key required")
    result = []
    for item in entries:
        if not isinstance(item, dict) or set(item) != {
            "public_key", "not_before", "not_after", "state",
        }:
            raise ValueError("Invalid trust entry")
        key = _raw(item["public_key"])
        start, end, state = item["not_before"], item["not_after"], item["state"]
        if (type(start) is not int or type(end) is not int or not 0 <= start < end
                or state not in ("active", "retiring")):
            raise ValueError("Invalid trust validity")
        result.append((key, start, end, state))
    active = [entry for entry in result if entry[3] == "active"]
    retiring = [entry for entry in result if entry[3] == "retiring"]
    if len(active) != 1 or len({entry[0] for entry in result}) != len(result):
        raise ValueError("Ambiguous trust keys")
    if retiring:
        _, start, end, _ = retiring[0]
        cutover = active[0][1]
        if not start < cutover <= end <= cutover + MAX_GRANT_TTL:
            raise ValueError("Retiring key overlap exceeds authorization lifetime")
    return result


def verify_trusted_signature(role, message, signature, *, issued_at, now):
    """Accept only a key valid both at issuance and verification.

    A retiring key may verify an already issued grant, but cannot issue a
    post-cutover grant. Invalid explicit configuration never falls back.
    """
    if type(issued_at) is not int or type(now) is not int or issued_at > now:
        raise ValueError("Invalid trust verification time")
    ring = _keyring(role)
    if ring is None:
        Ed25519PublicKey.from_public_bytes(_raw(os.environ.get(role, ""))).verify(signature, message)
        return
    cutover = next(entry[1] for entry in ring if entry[3] == "active")
    for key, start, end, state in ring:
        if not (start <= issued_at <= now < end):
            continue
        if state == "retiring" and issued_at >= cutover:
            continue
        try:
            Ed25519PublicKey.from_public_bytes(key).verify(signature, message)
            return
        except InvalidSignature:
            continue
    raise InvalidSignature("No eligible authority key verified the signature")


def validate_signing_key(role, private_key, *, now):
    """Refuse a stale signing seed when explicit key rotation is configured."""
    ring = _keyring(role)
    if ring is None:
        return
    key, start, end, _ = next(entry for entry in ring if entry[3] == "active")
    public = private_key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw,
    )
    if public != key or not start <= now < end:
        raise ValueError("Signing key does not match active authority")
