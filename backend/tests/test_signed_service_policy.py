"""Fixed diagnostic and typed service remediation security regressions."""
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

import agent.agent as agent
import diagnostic_commands as controller
from agent.agent_parts import diagnostic_commands as endpoint
from agent.agent_parts.service_policy import run_service_policy
from agent.agent_parts.service_policy_protocol import validate_service_policy


def test_diagnostic_protocol_matches_and_refuses_shell_syntax():
    assert Path(controller.__file__).read_bytes() == Path(endpoint.__file__).read_bytes()
    assert controller.diagnostic_argv("df -h", windows=False) == ("df", "-h")
    for command in ("df -h; touch /tmp/test", "find / -delete", "sed -i x", "hostname & whoami",
                    "cat /etc/shadow", "ip route add x", "df -h $(echo x)"):
        assert not controller.known_diagnostic(command)


def test_agent_diagnostics_require_registered_token_and_never_shell(monkeypatch, tmp_path):
    monkeypatch.setattr(agent, "STATE_DIR", str(tmp_path))
    monkeypatch.setattr(agent, "IS_WINDOWS", False)
    monkeypatch.setattr(agent, "_load_valid_tokens", lambda: {"host-token", "global-token"})
    (tmp_path / "token").write_text("host-token")
    runner = MagicMock(return_value=(0, "fixture"))
    monkeypatch.setattr(agent, "run_cmd", runner)
    client = agent.app.test_client()
    assert client.post("/run", json={"command": "hostname"}, headers={
        "Authorization": "Bearer global-token"}).status_code == 403
    headers = {"Authorization": "Bearer host-token"}
    assert client.post("/run", json={"command": "hostname; echo x"}, headers=headers).status_code == 400
    assert client.post("/devops/run", json={"yaml": "steps: []"}, headers=headers).status_code == 409
    runner.assert_not_called()
    assert client.post("/run", json={"command": "hostname"}, headers=headers).status_code == 200
    runner.assert_called_once_with(["hostname"], timeout=30)


def test_service_policy_verifies_actual_postcondition(monkeypatch):
    monkeypatch.setattr(agent, "IS_WINDOWS", False)
    monkeypatch.setattr("agent.agent_parts.service_policy.platform.system", lambda: "Linux")
    monkeypatch.setenv("PM_AGENT_MANAGED_SERVICE_UNITS", json.dumps(["fixture.service"]))
    payload = {"execution_id": "a" * 32, "unit": "fixture.service", "desired_state": "active"}
    runner = MagicMock(side_effect=[(3, "inactive\n"), (0, ""), (0, "active\n")])
    monkeypatch.setattr(agent, "run_cmd", runner)
    result = run_service_policy(payload)
    assert result["success"] is True and result["policy_verified"] is True
    assert result["previous_state"] == "inactive" and result["observed_state"] == "active"
    assert runner.call_args_list[1].args[0][-3:] == ["start", "--", "fixture.service"]
    runner.reset_mock()
    runner.side_effect = [(3, "inactive"), (0, ""), (3, "inactive")]
    result = run_service_policy(payload)
    assert result["success"] is False and result["execution_performed"] is True
    runner.reset_mock()
    assert run_service_policy({**payload, "unit": "unmanaged.service"})["success"] is False
    runner.assert_not_called()


@pytest.mark.parametrize("unit", ["--help", "fixture.service;echo", "../fixture.service", "*.service"])
def test_invalid_service_units(unit):
    with pytest.raises(ValueError):
        validate_service_policy({"execution_id": "a" * 32, "unit": unit, "desired_state": "active"})
