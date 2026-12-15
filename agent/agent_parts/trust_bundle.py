"""Host-bound public trust bundles signed by a separate enrollment root."""
import base64
import hashlib
import json
import os
import re
import stat

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

if __package__:
    from .trust_keys import ROLES, parse_keyring
else:
    from trust_keys import ROLES, parse_keyring

DOMAIN = b"PatchMaster/agent-trust-enrollment/v1\x00"
MAX_BYTES = 32768
ENROLLMENT_TTL = 86400


def canonical(body):
    return DOMAIN + json.dumps(body, sort_keys=True, separators=(",", ":"),
                               allow_nan=False).encode("utf-8")


def verify_bundle(envelope, *, identity, enrollment_public_key, now=None):
    """Verify all public roles and scope; now is required for new installation."""
    if (not isinstance(identity, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,99}", identity)
            or not isinstance(envelope, dict) or set(envelope) != {"body", "signature"}):
        raise ValueError("Invalid trust enrollment scope")
    try:
        body = envelope["body"]
        if not isinstance(body, dict) or set(body) != {
                "version", "agent_id", "generation", "issued_at", "expires_at", "keyrings"}:
            raise ValueError("Invalid trust enrollment schema")
        issued, expires = body["issued_at"], body["expires_at"]
        if (type(body["version"]) is not int or body["version"] != 1
                or body["agent_id"] != identity
                or type(body["generation"]) is not int or not 1 <= body["generation"] <= 2**63 - 1
                or type(issued) is not int or type(expires) is not int
                or not 0 <= issued < expires or expires - issued > ENROLLMENT_TTL):
            raise ValueError("Invalid trust enrollment identity or lifetime")
        if now is not None and (type(now) is not int or not issued <= now < expires):
            raise ValueError("Trust enrollment expired")
        root = base64.b64decode(enrollment_public_key, validate=True)
        if len(root) != 32:
            raise ValueError("Invalid enrollment root")
        Ed25519PublicKey.from_public_bytes(root).verify(
            base64.b64decode(envelope["signature"], validate=True), canonical(body))
        expected = {role.removesuffix("_PUBLIC_KEY") + "_KEYRING" for role in ROLES}
        rings = body["keyrings"]
        if not isinstance(rings, dict) or set(rings) != expected:
            raise ValueError("All four independent authority roles required")
        observed = {root}
        for name in sorted(expected):
            entries = parse_keyring(json.dumps(rings[name], separators=(",", ":")))
            active = next(entry for entry in entries if entry[3] == "active")
            if now is not None and not active[1] <= now < active[2]:
                raise ValueError("Active authority outside validity")
            for key, _, _, _ in entries:
                if key in observed:
                    raise ValueError("Enrollment root or authority key reused")
                observed.add(key)
        return body
    except (KeyError, TypeError, InvalidSignature, OverflowError, AttributeError):
        raise ValueError("Unverified trust enrollment") from None


def open_protected_directory(path):
    """POSIX deployment only: require a real, non-shared protected directory."""
    if os.name != "posix" or not os.path.isabs(path) or os.path.realpath(path) != path:
        raise ValueError("Protected absolute trust directory required")
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if info.st_uid not in (0, os.geteuid()) or info.st_mode & 0o022:
            raise ValueError("Trust directory is not protected")
        return fd
    except BaseException:
        os.close(fd)
        raise


def read_protected_bundle(directory_fd):
    fd = os.open("trust-bundle.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                 dir_fd=directory_fd)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.geteuid())
                or info.st_mode & 0o022 or info.st_size > MAX_BYTES):
            raise ValueError("Trust file is not protected")
        raw = handle.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("Trust file too large")
    return json.loads(raw)


def load_installed_bundle():
    path = os.environ.get("PM_AGENT_TRUST_BUNDLE_PATH", "")
    if os.path.basename(path) != "trust-bundle.json":
        raise ValueError("Explicit protected trust bundle required")
    try:
        fd = open_protected_directory(os.path.dirname(path))
        try:
            envelope = read_protected_bundle(fd)
        finally:
            os.close(fd)
        # The enrollment lifetime is an installation window, not the key
        # lifetime. Individual grant checks enforce key validity windows.
        return verify_bundle(envelope, identity=os.environ.get("PM_AGENT_EXECUTION_ID", ""),
                             enrollment_public_key=os.environ.get("PM_AGENT_TRUST_ENROLLMENT_PUBLIC_KEY", ""))
    except OSError:
        raise ValueError("Installed trust bundle unavailable") from None


def bundle_fingerprint(envelope):
    return hashlib.sha256(canonical(envelope["body"])).hexdigest()
