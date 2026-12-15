#!/usr/bin/env python3
"""Recover a signed raw disk as a verified standalone VHDX or VMDK."""
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from hypervisor_disk_adapters import recover_disk


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("permit", type=Path)
    parser.add_argument("artifact", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        with args.permit.open("rb") as handle:
            raw = handle.read(32769)
        if len(raw) > 32768:
            raise ValueError("Permit too large")
        report = recover_disk(json.loads(raw), str(args.artifact), str(args.output),
                              identity=os.environ.get("PM_AGENT_EXECUTION_ID", ""),
                              public_key=os.environ.get("PM_PORTABLE_HYPERVISOR_PUBLIC_KEY", ""))
    except (ValueError, OSError, TypeError):
        parser.exit(1, "Portable disk recovery refused or uncertain; inspect output.\n")
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
