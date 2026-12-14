"""Only explicitly managed units, with observed state verification."""
import json
import os
import platform

from . import _hub
from .service_policy_protocol import validate_service_policy, UNIT


def admitted_service_policy(payload):
    validate_service_policy(payload)
    if _hub.IS_WINDOWS or platform.system() != "Linux":
        raise ValueError("Linux systemd required")
    units = json.loads(os.environ.get("PM_AGENT_MANAGED_SERVICE_UNITS", "[]"))
    if (not isinstance(units, list) or not 1 <= len(units) <= 256
            or any(not isinstance(unit, str) or not UNIT.fullmatch(unit) for unit in units)
            or payload["unit"] not in units):
        raise ValueError("Service is outside endpoint-managed scope")


def run_service_policy(payload):
    performed = False
    try:
        admitted_service_policy(payload)
        unit, desired = payload["unit"], payload["desired_state"]
        prefix = ["/usr/bin/systemctl", "--no-pager", "--no-ask-password"]

        def observe():
            rc, out = _hub.run_cmd(prefix + ["is-active", "--", unit], timeout=30)
            state = out.strip()
            if (rc, state) not in ((0, "active"), (3, "inactive")):
                raise ValueError("Service state unverified")
            return state

        before = observe()
        if before != desired:
            performed = True
            action = "start" if desired == "active" else "stop"
            rc, _ = _hub.run_cmd(prefix + [action, "--", unit], timeout=120)
            if rc != 0:
                raise ValueError("Service mutation failed")
        after = observe()
        if after != desired:
            raise ValueError("Service postcondition failed")
        return {"success": True, "execution_performed": performed,
                "policy_verified": True, "unit": unit, "previous_state": before,
                "observed_state": after}
    except (ValueError, OSError, TypeError, AttributeError):
        return {"success": False, "execution_performed": performed,
                "error": "Service policy state or mutation could not be verified"}
