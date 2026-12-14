#!/usr/bin/env python3
"""Install a signed, public-only endpoint trust bundle on protected POSIX storage.

Run as the authorized service deployment identity, with the independent
enrollment public key and endpoint identity provided by local configuration.
No network, no key generation, no private keys, no service restart.
"""
import argparse
import fcntl
import json
import os
import secrets
import stat
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from trust_bundle import (MAX_BYTES, bundle_fingerprint, open_protected_directory,
                          read_protected_bundle, verify_bundle)


def install_bundle(envelope, directory, *, identity, enrollment_public_key, expected_generation, now):
    body = verify_bundle(envelope, identity=identity, enrollment_public_key=enrollment_public_key, now=now)
    if type(expected_generation) is not int or expected_generation < 0:
        raise ValueError("Expected installed generation required")
    encoded = json.dumps(envelope, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(encoded) > MAX_BYTES:
        raise ValueError("Trust envelope too large")
    dfd = open_protected_directory(directory)
    lock_fd = None
    temporary = None
    try:
        lock_fd = os.open(".trust-install.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                          0o600, dir_fd=dfd)
        info = os.fstat(lock_fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError("Trust installation lock is not protected")
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        try:
            previous = read_protected_bundle(dfd)
        except FileNotFoundError:
            installed_generation = 0
        else:
            installed_generation = verify_bundle(
                previous, identity=identity, enrollment_public_key=enrollment_public_key)["generation"]
        if installed_generation != expected_generation or body["generation"] != installed_generation + 1:
            raise ValueError("Stale or nonconsecutive trust generation")
        temporary = ".trust-" + secrets.token_hex(16)
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o644, dir_fd=dfd)
        with os.fdopen(fd, "wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, "trust-bundle.json", src_dir_fd=dfd, dst_dir_fd=dfd)
        temporary = None
        os.fsync(dfd)
        return {"agent_id": identity, "generation": body["generation"],
                "bundle_sha256": bundle_fingerprint(envelope), "installed": True}
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary, dir_fd=dfd)
            except FileNotFoundError:
                pass
        if lock_fd is not None:
            os.close(lock_fd)
        os.close(dfd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path, help="independently signed public trust envelope")
    parser.add_argument("--directory", required=True, help="existing protected absolute configuration directory")
    parser.add_argument("--expected-generation", type=int, required=True)
    args = parser.parse_args()
    try:
        with args.manifest.open("rb") as handle:
            raw = handle.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("Trust envelope too large")
        result = install_bundle(
            json.loads(raw), args.directory,
            identity=os.environ.get("PM_AGENT_EXECUTION_ID", ""),
            enrollment_public_key=os.environ.get("PM_AGENT_TRUST_ENROLLMENT_PUBLIC_KEY", ""),
            expected_generation=args.expected_generation, now=int(time.time()),
        )
    except (ValueError, OSError, TypeError):
        parser.exit(1, "Trust installation refused; inspect configuration and installed generation.\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
