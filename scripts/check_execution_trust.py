#!/usr/bin/env python3
"""Offline preflight for staged public authority configuration.

No keys are generated, installed or read from production secret stores.
Input and output contain public data only; this command does not enroll hosts.
"""
import argparse
import hashlib
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from trust_keys import ROLES, parse_keyring


def validate_manifest(manifest, *, now):
    if (not isinstance(manifest, dict) or set(manifest) != {"agent_id", "keyrings"}
            or not isinstance(manifest["agent_id"], str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,99}", manifest["agent_id"])):
        raise ValueError("Invalid agent identity or public configuration")
    rings = manifest["keyrings"]
    expected = {role.removesuffix("_PUBLIC_KEY") + "_KEYRING" for role in ROLES}
    if not isinstance(rings, dict) or set(rings) != expected:
        raise ValueError("Exactly four independent authority roles required")
    observed = set()
    summaries = {}
    for role in sorted(expected):
        entries = parse_keyring(json.dumps(rings[role], separators=(",", ":")))
        active = next(entry for entry in entries if entry[3] == "active")
        if not active[1] <= now < active[2]:
            raise ValueError("Active authority outside deployment validity")
        for key, start, end, state in entries:
            if key in observed:
                raise ValueError("Authority public key reused across roles")
            observed.add(key)
        summaries[role] = [
            {"fingerprint_sha256": hashlib.sha256(key).hexdigest(), "state": state,
             "not_before": start, "not_after": end}
            for key, start, end, state in entries
        ]
    return {"agent_id": manifest["agent_id"], "verified_at": now,
            "authority_fingerprints": summaries}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path, help="staged public-only trust manifest")
    args = parser.parse_args()
    try:
        with args.manifest.open("rb") as handle:
            raw = handle.read(32769)
        if len(raw) > 32768:
            raise ValueError("Trust manifest too large")
        result = validate_manifest(json.loads(raw), now=int(time.time()))
    except (ValueError, TypeError, OSError):
        parser.exit(1, "Trust preflight failed; inspect staged public configuration.\n")
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
