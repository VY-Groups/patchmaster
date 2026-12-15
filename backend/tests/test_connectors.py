"""S2-2 Connector tests."""

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("JWT_SECRET", "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef")

from connectors import connector_for, CommandResult
from command_templates import get_template


def _run(coro):
    return asyncio.run(coro)


def test_connector_for_modes():
    for mode in ("agent", "ssh", "winrm", "relay"):
        c = connector_for(None, mode=mode)
        assert _run(c.connect()) is False
        r = _run(c.run("list_packages"))
        assert isinstance(r, CommandResult)
        assert r.ok is False


def test_command_templates():
    assert "dpkg" in get_template("linux", "list_packages") or "rpm" in get_template("linux", "list_packages")
    assert get_template("windows", "list_packages") != ""
    assert get_template("unknown", "list_packages") != ""  # falls back to linux

def test_ssh_rejects_unknown_key_and_never_reports_success(monkeypatch):
    import paramiko
    from agentless import inventory, apply_updates, reboot_required

    client = MagicMock()
    client.connect.side_effect = paramiko.SSHException("unknown host key")
    monkeypatch.setattr(paramiko, "SSHClient", lambda: client)
    host = SimpleNamespace(ip="192.0.2.10", os="linux")
    creds = {"username": "test-user"}
    conn = connector_for(host, mode="ssh", credentials=creds)

    assert _run(conn.connect()) is False
    client.load_system_host_keys.assert_called_once()
    assert isinstance(client.set_missing_host_key_policy.call_args.args[0], paramiko.RejectPolicy)
    client.close.assert_called_once()
    assert not _run(conn.run("list_packages")).ok
    assert not _run(conn.put_file("local", "remote"))
    assert not _run(conn.get_file("remote", "local"))
    assert not _run(inventory(host, credentials=creds))["ok"]
    assert not _run(apply_updates(host, credentials=creds))["ok"]
    with pytest.raises(RuntimeError, match="Unable to connect"):
        _run(reboot_required(host, credentials=creds))
    client.exec_command.assert_not_called()
    client.open_sftp.assert_not_called()


def test_ssh_verified_connection_executes_and_transfers(monkeypatch):
    import paramiko

    client = MagicMock()
    stdout = MagicMock()
    stdout.read.return_value = b"packages"
    stdout.channel.recv_exit_status.return_value = 0
    stderr = MagicMock()
    stderr.read.return_value = b""
    client.exec_command.return_value = (None, stdout, stderr)
    monkeypatch.setattr(paramiko, "SSHClient", lambda: client)
    conn = connector_for(SimpleNamespace(ip="192.0.2.10"), mode="ssh",
                         credentials={"username": "test-user"})
    assert _run(conn.connect())
    assert _run(conn.run("list_packages")).stdout == "packages"
    assert _run(conn.put_file("local", "remote"))
    assert _run(conn.get_file("remote", "local"))
    sftp = client.open_sftp.return_value.__enter__.return_value
    sftp.put.assert_called_once_with("local", "remote")
    sftp.get.assert_called_once_with("remote", "local")
    _run(conn.close())
    assert not _run(conn.run("list_packages")).ok


def test_unimplemented_transports_refuse_operations():
    for mode in ("relay",):
        conn = connector_for(SimpleNamespace(ip="192.0.2.10"), mode=mode)
        assert not _run(conn.connect())
        assert not _run(conn.run("list_packages")).ok
        assert not _run(conn.put_file("local", "remote"))
        assert not _run(conn.get_file("remote", "local"))
    with pytest.raises(ValueError, match="Unsupported connector"):
        connector_for(None, mode="typo")


def test_winrm_requires_tls_and_probe(monkeypatch):
    import winrm

    session = MagicMock()
    session.run_ps.return_value = SimpleNamespace(
        status_code=0, std_out=b"patchmaster-ready\r\n", std_err=b"")
    factory = MagicMock(return_value=session)
    monkeypatch.setattr(winrm, "Session", factory)
    host = SimpleNamespace(ip="192.0.2.10")
    creds = {"username": "test-user", "transport": "ntlm"}
    conn = connector_for(host, mode="winrm", credentials=creds)
    assert _run(conn.connect())
    assert factory.call_args.args[0] == "https://192.0.2.10:5986/wsman"
    assert factory.call_args.kwargs["server_cert_validation"] == "validate"
    session.run_ps.assert_called_once_with("Write-Output 'patchmaster-ready'")
    session.run_ps.return_value = SimpleNamespace(
        status_code=1, std_out=b"", std_err=b"failed")
    assert not _run(conn.run("Get-WindowsPackage")).ok
    assert not _run(conn.put_file("local", "remote"))
    assert not _run(conn.get_file("remote", "local"))
    assert not _run(conn.connect())
    assert not _run(conn.run("Get-WindowsPackage")).ok
    disabled = connector_for(host, mode="winrm",
                             credentials={**creds, "cert_validation": False})
    assert not _run(disabled.connect())


def test_winrm_negotiate_error_flag_is_not_success(monkeypatch):
    from pypsrp import client as psrp_client

    client = MagicMock()
    client.execute_ps.return_value = ("patchmaster-ready", None, True)
    factory = MagicMock(return_value=client)
    monkeypatch.setattr(psrp_client, "Client", factory)
    conn = connector_for(SimpleNamespace(ip="192.0.2.10"), mode="winrm",
                         credentials={"username": "test-user"})
    assert not _run(conn.connect())
    assert factory.call_args.kwargs["ssl"] is True
    assert factory.call_args.kwargs["cert_validation"] is True
    assert not _run(conn.run("Get-WindowsPackage")).ok


def test_agent_connector_authenticated_https(monkeypatch):
    import httpx
    from command_templates import get_template
    calls = []

    async def main():
        def handler(request):
            calls.append(request)
            assert request.url.scheme == "https"
            assert request.headers["Authorization"] == "Bearer per-host-test"
            import json
            command = json.loads(request.content)["command"]
            output = "patchmaster-ready" if command.startswith("echo ") else "packages"
            return httpx.Response(200, json={"rc": 0, "output": output})

        original = httpx.AsyncClient
        def factory(**kwargs):
            assert kwargs["verify"] is True
            assert kwargs["follow_redirects"] is False
            return original(transport=httpx.MockTransport(handler), **kwargs)
        monkeypatch.setattr(httpx, "AsyncClient", factory)
        monkeypatch.setenv("PM_AGENT_HTTPS_PORT", "8443")
        host = SimpleNamespace(id=1, ip="192.0.2.10", os="Ubuntu", agent_token="per-host-test")
        conn = connector_for(host, mode="agent")
        assert await conn.connect()
        assert (await conn.run(get_template("linux", "list_packages"))).stdout == "packages"
        assert not (await conn.run(get_template("linux", "apply_updates"))).ok
        await conn.close()
        assert not (await conn.run(get_template("linux", "list_packages"))).ok
        assert len(calls) == 2
        host.agent_token = ""
        assert not await conn.connect()

    _run(main())


def test_unified_windows_template_and_strict_reboot_result(monkeypatch):
    from unittest.mock import AsyncMock
    import agentless

    conn = MagicMock()
    conn.connect = AsyncMock(return_value=True)
    conn.close = AsyncMock()
    conn.run = AsyncMock(return_value=CommandResult(stdout="no"))
    monkeypatch.setattr(agentless, "connector_for", lambda *a, **k: conn)
    host = SimpleNamespace(os="Windows Server 2022")
    assert not _run(agentless.reboot_required(host, mode="winrm"))
    conn.run.assert_awaited_once_with(get_template("windows", "reboot_required"), {})
    conn.run.return_value = CommandResult(stdout="not a valid response")
    with pytest.raises(RuntimeError, match="Invalid reboot"):
        _run(agentless.reboot_required(host, mode="winrm"))
    host.os = "unknown"
    with pytest.raises(ValueError, match="Unsupported operating system"):
        _run(agentless.inventory(host))


def test_windows_agent_uses_only_fixed_powershell(monkeypatch):
    import base64
    import json
    import httpx
    calls = []

    async def main():
        def handler(request):
            command = json.loads(request.content)["command"]
            calls.append(command)
            output = "patchmaster-ready" if command.startswith("echo ") else "no"
            return httpx.Response(200, json={"rc": 0, "output": output})

        original = httpx.AsyncClient
        monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(
            transport=httpx.MockTransport(handler), **kwargs))
        monkeypatch.setenv("PM_AGENT_HTTPS_PORT", "8443")
        host = SimpleNamespace(id=1, ip="192.0.2.10", os="Windows Server 2022",
                               agent_token="per-host-test")
        conn = connector_for(host, mode="agent")
        assert await conn.connect()
        template = get_template("windows", "reboot_required")
        assert (await conn.run(template)).stdout == "no"
        assert calls[-1].startswith("powershell.exe -NoProfile -NonInteractive -EncodedCommand ")
        assert base64.b64decode(calls[-1].split()[-1]).decode("utf-16-le") == (
            "$ErrorActionPreference = 'Stop'; " + template)
        assert not (await conn.run("Get-Process")).ok
        assert not (await conn.run(get_template("windows", "apply_updates"))).ok
        assert len(calls) == 2
        await conn.close()

    _run(main())
