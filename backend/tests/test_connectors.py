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
        assert _run(c.connect()) is (mode != "ssh")
        r = _run(c.run("list_packages"))
        assert isinstance(r, CommandResult)
        assert r.ok is (mode != "ssh")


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
