"""No retirement without verified newer backups; no physical deletion."""
import base64
import hashlib
import os

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from verified_retention import canonical, quarantine_backup

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX quarantine")


@pytest.fixture
def fixture(tmp_path):
    root = tmp_path / "backups"
    root.mkdir(mode=0o700)
    key = Ed25519PrivateKey.generate()
    public = base64.b64encode(key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
    def item(name, raw, completed):
        (root / name).write_bytes(raw)
        return {"name": name, "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
                "completed_at": completed}
    candidate = item("old.dump", b"old", 10)
    survivors = [item("new1.dump", b"new1", 20), item("new2.dump", b"new2", 30)]
    for entry in survivors:
        entry["verified_recovery_report_sha256"] = "a" * 64
    body = {"version": 1, "agent_id": "fixture", "execution_id": "b" * 32,
            "candidate": candidate, "survivors": survivors, "issued_at": 40, "expires_at": 100}
    def sign(value):
        return {"body": value, "signature": base64.b64encode(key.sign(canonical(value))).decode()}
    return root, body, sign, public


def test_quarantine_preserves_bytes_and_verified_survivors(fixture):
    root, body, sign, public = fixture
    kwargs = dict(identity="fixture", public_key=public, now=50)
    report = quarantine_backup(sign(body), str(root), **kwargs)
    assert report["quarantined"] and not report["permanently_deleted"]
    assert not (root / "old.dump").exists()
    assert (root / ".retired" / report["quarantine_name"]).read_bytes() == b"old"
    assert (root / "new1.dump").read_bytes() == b"new1"
    assert (root / "new2.dump").read_bytes() == b"new2"
    with pytest.raises((OSError, ValueError)):
        quarantine_backup(sign(body), str(root), **kwargs)


def test_corrupt_or_insufficient_survivors_block_retirement(fixture):
    root, body, sign, public = fixture
    kwargs = dict(identity="fixture", public_key=public, now=50)
    with pytest.raises(ValueError):
        quarantine_backup(sign({**body, "survivors": body["survivors"][:1]}), str(root), **kwargs)
    (root / "new2.dump").write_bytes(b"oops")
    with pytest.raises(ValueError):
        quarantine_backup(sign(body), str(root), **kwargs)
    assert (root / "old.dump").read_bytes() == b"old"
