#!/usr/bin/env python3
"""Run authorized cold capture or isolated libvirt guest boot on a dedicated host."""
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from libvirt_lifecycle import capture_vm, boot_recovery


def read_permit(path):
    with path.open("rb") as handle:
        raw = handle.read(32769)
    if len(raw) > 32768:
        raise ValueError("Permit too large")
    return json.loads(raw)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    capture = modes.add_parser("capture")
    capture.add_argument("permit", type=Path)
    capture.add_argument("approved_disk_root", type=Path)
    capture.add_argument("output", type=Path)
    boot = modes.add_parser("boot")
    boot.add_argument("permit", type=Path)
    boot.add_argument("disk_permit", type=Path)
    boot.add_argument("artifact", type=Path)
    boot.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        common = {"identity": os.environ.get("PM_AGENT_EXECUTION_ID", ""),
                  "public_key": os.environ.get("PM_LIBVIRT_LIFECYCLE_PUBLIC_KEY", ""),
                  "uri": os.environ.get("PM_LIBVIRT_RECOVERY_URI", "")}
        permit = read_permit(args.permit)
        if args.mode == "capture":
            result = capture_vm(permit, str(args.approved_disk_root), str(args.output), **common)
        else:
            result = boot_recovery(permit, read_permit(args.disk_permit), str(args.artifact),
                                   str(args.output), disk_public_key=os.environ.get("PM_KVM_RECOVERY_PUBLIC_KEY", ""),
                                   **common)
    except (ValueError, OSError, TypeError):
        parser.exit(1, "Libvirt operation refused or uncertain; inspect isolated recovery evidence.\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
