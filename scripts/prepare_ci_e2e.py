"""Generate disposable CI-only settings and a locally signed acceptance license.

Never reads production keys, never writes repository files, and never exports
the private signing key. The caller supplies runner-temporary paths.
"""
import base64
import json
import os
import secrets
import sys
import time
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def write_private(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        out.write(text)


def main() -> None:
    env_path, license_path = map(Path, sys.argv[1:])
    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()
    now = int(time.time())
    payload = {
        "v": 4, "license_id": "ci-" + secrets.token_hex(8),
        "tier": "enterprise", "tier_label": "Enterprise (Advance)",
        "plan": "testing", "plan_label": "Disposable CI",
        "customer": "CI acceptance only", "iat": now,
        "exp": now + 32 * 86400, "max_hosts": 10, "no_bind": True,
        "hw_id": "", "version_compat": "2.x", "tool_version": "2.0",
        "sig_alg": "ed25519",
    }
    encoded = base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":")).encode()).decode().rstrip("=")
    signature = key.sign(encoded.encode()).hex()
    password = secrets.token_hex(24)
    values = {
        "POSTGRES_PASSWORD": secrets.token_hex(24),
        "JWT_SECRET": secrets.token_hex(32),
        "PM_SECRET_KEY": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
        "LICENSE_SIGN_KEY": secrets.token_hex(32),
        "LICENSE_VERIFY_PUBLIC_KEY": public,
        "GF_ADMIN_PASSWORD": secrets.token_hex(24),
        "PM_ADMIN_USER": "ci-admin",
        "PM_ADMIN_PASSWORD": password,
        "PLAYWRIGHT_REAL_BASE_URL": "http://127.0.0.1:3000",
        "PLAYWRIGHT_REAL_USER": "ci-admin",
        "PLAYWRIGHT_REAL_PASSWORD": password,
    }
    for name in ("POSTGRES_PASSWORD", "JWT_SECRET", "PM_SECRET_KEY",
                 "LICENSE_SIGN_KEY", "GF_ADMIN_PASSWORD", "PM_ADMIN_PASSWORD"):
        print("::add-mask::" + values[name])
    write_private(env_path, "".join(f"{name}={value}\n" for name, value in values.items()))
    write_private(license_path, f"PM1-{encoded}.{signature}\n")


if __name__ == "__main__":
    main()
