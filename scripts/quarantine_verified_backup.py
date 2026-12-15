#!/usr/bin/env python3
"""Apply signed reversible retention on a dedicated offline repository."""
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from verified_retention import quarantine_backup


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("permit", type=Path)
    parser.add_argument("repository", type=Path)
    args = parser.parse_args()
    try:
        with args.permit.open("rb") as handle:
            raw = handle.read(65537)
        if len(raw) > 65536:
            raise ValueError("Permit too large")
        report = quarantine_backup(json.loads(raw), str(args.repository),
                                  identity=os.environ.get("PM_AGENT_EXECUTION_ID", ""),
                                  public_key=os.environ.get("PM_BACKUP_RETENTION_PUBLIC_KEY", ""))
    except (ValueError, OSError, TypeError):
        parser.exit(1, "Retention refused or uncertain; inspect quarantine evidence.\n")
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
