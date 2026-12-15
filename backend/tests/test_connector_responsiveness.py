"""Slow synchronous transports must not stall the API event loop."""
import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from agentless import inventory
from connectors import connector_for


def _transport(monkeypatch, mode, block):
    calls = []
    client = MagicMock()
    if mode == "ssh":
        import paramiko
        monkeypatch.setattr(paramiko, "SSHClient", lambda: client)
        stdout = MagicMock()
        stdout.channel.recv_exit_status.return_value = 0
        stderr = MagicMock()
        stderr.read.return_value = b""

        def connect(*args, **kwargs):
            calls.append(("connect", threading.get_ident()))
        def read():
            calls.append(("read", threading.get_ident()))
            block()
            return b"packages"
        client.connect.side_effect = connect
        stdout.read.side_effect = read
        client.exec_command.return_value = (None, stdout, stderr)
        cleanup = client.close
        creds = {"username": "test-user"}
        host = SimpleNamespace(ip="192.0.2.10", os="Ubuntu")
    elif mode == "ntlm":
        import winrm
        monkeypatch.setattr(winrm, "Session", lambda *a, **k: client)

        def run(script):
            calls.append(("run", threading.get_ident()))
            if script == "Write-Output 'patchmaster-ready'":
                return SimpleNamespace(status_code=0, std_out=b"patchmaster-ready", std_err=b"")
            block()
            return SimpleNamespace(status_code=0, std_out=b"packages", std_err=b"")
        client.run_ps.side_effect = run
        cleanup = client.protocol.transport.session.close
        creds = {"username": "test-user", "transport": "ntlm"}
        host = SimpleNamespace(ip="192.0.2.10", os="Windows Server 2022")
    else:
        from pypsrp import client as psrp_client
        monkeypatch.setattr(psrp_client, "Client", lambda *a, **k: client)

        def run(script):
            calls.append(("run", threading.get_ident()))
            if script == "Write-Output 'patchmaster-ready'":
                return "patchmaster-ready", None, False
            block()
            return "packages", None, False
        client.execute_ps.side_effect = run
        cleanup = client.wsman.transport.session.close
        creds = {"username": "test-user"}
        host = SimpleNamespace(ip="192.0.2.10", os="Windows Server 2022")
    return host, creds, calls, cleanup


async def _wait_for_worker(event):
    async def poll():
        while not event.is_set():
            await asyncio.sleep(0.005)
    await asyncio.wait_for(poll(), timeout=2)


@pytest.mark.parametrize("mode", ["ssh", "ntlm", "negotiate"])
@pytest.mark.parametrize("cancel", [False, True])
def test_slow_inventory_preserves_responsiveness_and_cleanup(monkeypatch, mode, cancel):
    started, release, finished = threading.Event(), threading.Event(), threading.Event()

    def block():
        started.set()
        try:
            if not release.wait(4):
                raise RuntimeError("test worker was not released")
        finally:
            finished.set()

    host, creds, calls, cleanup = _transport(monkeypatch, mode, block)

    async def exercise():
        event_loop_thread = threading.get_ident()
        operation = asyncio.create_task(inventory(
            host, mode="ssh" if mode == "ssh" else "winrm", credentials=creds))
        try:
            await _wait_for_worker(started)
            # This coroutine must finish while the actual network read is
            # still blocked, not after it times out.
            async def unrelated_request():
                await asyncio.sleep(0)
                return "responsive"
            assert await asyncio.wait_for(unrelated_request(), timeout=0.5) == "responsive"
            assert not finished.is_set()
            assert calls and all(tid != event_loop_thread for _, tid in calls)
            if cancel:
                operation.cancel()
                await asyncio.sleep(0)
                operation.cancel()  # repeated cancellation cannot race cleanup
                await asyncio.sleep(0)
                assert not operation.done()
                cleanup.assert_not_called()
            else:
                assert not operation.done()
        finally:
            release.set()
            if cancel:
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(operation, timeout=3)
            else:
                result = await asyncio.wait_for(operation, timeout=3)
                assert result["ok"] and result["output"] == "packages"
        cleanup.assert_called_once()
        assert finished.is_set()

    asyncio.run(exercise())


def test_cancelled_ssh_connect_closes_after_worker_returns(monkeypatch):
    import paramiko

    started, release = threading.Event(), threading.Event()
    client = MagicMock()
    monkeypatch.setattr(paramiko, "SSHClient", lambda: client)

    def connect(*args, **kwargs):
        started.set()
        if not release.wait(4):
            raise RuntimeError("test connect was not released")

    client.connect.side_effect = connect

    async def exercise():
        conn = connector_for(SimpleNamespace(ip="192.0.2.10"), mode="ssh",
                             credentials={"username": "test-user"})
        task = asyncio.create_task(conn.connect())
        try:
            await _wait_for_worker(started)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
            client.close.assert_not_called()
        finally:
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=3)
        client.close.assert_called_once()
        assert not (await conn.run("list_packages")).ok

    asyncio.run(exercise())


def test_transport_saturation_refuses_submission_and_keeps_cancelled_slot(monkeypatch):
    import connectors
    import paramiko

    release = threading.Event()
    all_started = threading.Event()
    guard = threading.Lock()
    started = 0
    clients = []

    def factory():
        client = MagicMock()
        clients.append(client)
        def connect(*args, **kwargs):
            nonlocal started
            with guard:
                started += 1
                if started == connectors._TRANSPORT_WORKERS:
                    all_started.set()
            if not release.wait(8):
                raise RuntimeError("test worker was not released")
        client.connect.side_effect = connect
        return client

    monkeypatch.setattr(paramiko, "SSHClient", factory)

    async def exercise():
        host = SimpleNamespace(ip="192.0.2.10")
        def new_connector():
            return connector_for(host, mode="ssh", credentials={"username": "fixture"})
        active = [new_connector() for _ in range(connectors._TRANSPORT_WORKERS)]
        tasks = [asyncio.create_task(conn.connect()) for conn in active]
        rejected = new_connector()
        try:
            await _wait_for_worker(all_started)
            for _ in range(32):
                with pytest.raises(connectors.TransportBusyError):
                    await asyncio.wait_for(rejected.connect(), timeout=0.25)
            # Failed admission must not wait for a slot just to clean up.
            await asyncio.wait_for(rejected.close(), timeout=0.25)
            tasks[0].cancel()
            await asyncio.sleep(0)
            assert not tasks[0].done()
            with pytest.raises(connectors.TransportBusyError):
                await asyncio.wait_for(rejected.connect(), timeout=0.25)
            assert len(clients) == connectors._TRANSPORT_WORKERS
        finally:
            release.set()
            await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=5)
            await asyncio.gather(*(conn.close() for conn in active))
        assert await rejected.connect()
        await rejected.close()

    asyncio.run(exercise())
