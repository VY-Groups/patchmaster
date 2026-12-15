"""Emit only allowlisted Gitleaks metadata, retaining the scanner's failure."""
import json
import sys
from pathlib import Path


def main() -> None:
    report = Path(sys.argv[1])
    scanner_status = int(sys.argv[2])
    if not report.stat().st_size:
        if scanner_status:
            raise SystemExit("Secret scanner failed without a findings report")
        print("Secret scanner reported no findings")
        return
    findings = json.loads(report.read_text(encoding="utf-8"))
    if not isinstance(findings, list):
        raise SystemExit("Unexpected secret scanner report format")
    for finding in findings:
        # JSON escapes control characters in filenames and rules.
        print(json.dumps({
            "rule": finding.get("RuleID"),
            "path": finding.get("File"),
            "line": finding.get("StartLine"),
        }, ensure_ascii=True))
    print(f"Secret scanner findings: {len(findings)}")
    if findings and scanner_status == 0:
        raise SystemExit("Secret scanner unexpectedly succeeded with findings")


if __name__ == "__main__":
    main()
