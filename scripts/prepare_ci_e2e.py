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

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


def write_private(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        out.write(text)


def _b64(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode().rstrip('=')


def _json_b64(value: dict) -> str:
    return _b64(json.dumps(value, separators=(',', ':')).encode())


def generate() -> tuple[dict[str, str], str]:
    key = Ed25519PrivateKey.generate()
    public = _b64(key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw))
    recipient = X25519PrivateKey.generate()
    recipient_private = _b64(recipient.private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
        serialization.NoEncryption()))
    recipient_public = _b64(recipient.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw))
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
    header = _json_b64({"v": 5, "license_id": payload["license_id"],
                        "sig_alg": "ed25519", "enc_alg": "x25519-aes256gcm"})
    ephemeral = X25519PrivateKey.generate()
    shared = ephemeral.exchange(recipient.public_key())
    aes_key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
                   info=b"patchmaster-pm2-license-v1").derive(shared)
    nonce = secrets.token_bytes(12)
    ciphertext = AESGCM(aes_key).encrypt(
        nonce, json.dumps(payload, separators=(",", ":")).encode(), header.encode())
    envelope = _json_b64({
        "epk": _b64(ephemeral.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw)),
        "nonce": _b64(nonce), "ct": _b64(ciphertext)})
    message = f"{header}.{envelope}"
    signature = key.sign(message.encode()).hex()
    password = secrets.token_hex(24)
    values = {
        "POSTGRES_PASSWORD": secrets.token_hex(24),
        "JWT_SECRET": secrets.token_hex(32),
        "PM_SECRET_KEY": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
        "LICENSE_SIGN_KEY": secrets.token_hex(32),
        "LICENSE_VERIFY_PUBLIC_KEY": public,
        "LICENSE_DECRYPT_PRIVATE_KEY": recipient_private,
        "LICENSE_ENCRYPT_PUBLIC_KEY": recipient_public,
        "GF_ADMIN_PASSWORD": secrets.token_hex(24),
        "PM_ADMIN_USER": "ci-admin",
        "PM_ADMIN_PASSWORD": password,
        "PLAYWRIGHT_REAL_BASE_URL": "http://127.0.0.1:3000",
        "PLAYWRIGHT_REAL_USER": "ci-admin",
        "PLAYWRIGHT_REAL_PASSWORD": password,
    }
    return values, f"PM2-{message}.{signature}"


def main() -> None:
    env_path, license_path = map(Path, sys.argv[1:])
    values, license_key = generate()
    for name in ("POSTGRES_PASSWORD", "JWT_SECRET", "PM_SECRET_KEY",
                 "LICENSE_DECRYPT_PRIVATE_KEY",
                 "LICENSE_SIGN_KEY", "GF_ADMIN_PASSWORD", "PM_ADMIN_PASSWORD"):
        print("::add-mask::" + values[name])
    write_private(env_path, "".join(f"{name}={value}\n" for name, value in values.items()))
    write_private(license_path, license_key + "\n")


if __name__ == "__main__":
    main()
