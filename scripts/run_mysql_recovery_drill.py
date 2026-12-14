#!/usr/bin/env python3
"""Run an independently signed logical recovery drill on an isolated host."""
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from mysql_recovery_drill import run_drill


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("permit", type=Path)
    parser.add_argument("archive", type=Path)
    parser.add_argument("evidence_directory", type=Path)
    args = parser.parse_args()
    try:
        with args.permit.open("rb") as handle:
            raw = handle.read(32769)
        if len(raw) > 32768:
            raise ValueError("Permit too large")
        result = run_drill(json.loads(raw), str(args.archive), str(args.evidence_directory),
                           identity=os.environ.get("PM_AGENT_EXECUTION_ID", ""),
                           public_key=os.environ.get("PM_MYSQL_DRILL_PUBLIC_KEY", ""))
    except (ValueError, OSError, TypeError):
        parser.exit(1, "Logical recovery refused or uncertain; inspect isolated evidence.\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
