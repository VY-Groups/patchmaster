"""Wire schema for a narrow, independently authorized systemd remediation."""
import re

ID = re.compile(r"[0-9a-f]{32}")
UNIT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.@-]{0,119}\.service")


def validate_service_policy(payload):
    if (not isinstance(payload, dict) or set(payload) != {"execution_id", "unit", "desired_state"}
            or not isinstance(payload["execution_id"], str) or not ID.fullmatch(payload["execution_id"])
            or not isinstance(payload["unit"], str) or not UNIT.fullmatch(payload["unit"])
            or payload["desired_state"] not in ("active", "inactive")):
        raise ValueError("Explicit service policy required")
