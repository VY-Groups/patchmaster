"""Connector abstraction (S2-2): unified transport interface."""

from __future__ import annotations

import base64
import ipaddress
import os

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class CommandResult:
    exit_code: int = 0
    stdout: str = ""
    stderr: str = ""
    duration_seconds: float = 0.0
    ok: bool = True


class Connector(ABC):
    def __init__(self, host=None, timeout: int = 60):
        self.host = host
        self.timeout = timeout

    @abstractmethod
    async def connect(self) -> bool:
        ...

    @abstractmethod
    async def run(self, template: str, params: Optional[dict] = None) -> CommandResult:
        ...

    @abstractmethod
    async def put_file(self, local: str, remote: str) -> bool:
        ...

    @abstractmethod
    async def get_file(self, remote: str, local: str) -> bool:
        ...

    @abstractmethod
    async def facts(self) -> dict:
        ...

    @abstractmethod
    async def close(self) -> None:
        ...


class UnavailableConnector(Connector):
    """Fail closed until a transport has a real execution implementation."""

    transport = "unavailable"

    async def connect(self) -> bool:
        return False

    async def run(self, template, params=None) -> CommandResult:
        return CommandResult(exit_code=1, ok=False,
                             stderr=f"{self.transport} execution unavailable")

    async def put_file(self, local, remote) -> bool:
        return False

    async def get_file(self, remote, local) -> bool:
        return False

    async def facts(self) -> dict:
        return {"transport": self.transport, "available": False}

    async def close(self) -> None:
        return None


class AgentConnector(UnavailableConnector):
    """Authenticated Linux/Windows agent read operations over a configured TLS endpoint.

    Existing agents listen on HTTP; operators must provision a trusted TLS
    reverse proxy on each managed host before enabling this connector.
    """
    transport = "agent"

    def __init__(self, host=None, timeout: int = 60):
        super().__init__(host, timeout)
        self._client = None
        self._family = None

    async def connect(self) -> bool:
        await self.close()
        token = getattr(self.host, "agent_token", None)
        if not getattr(self.host, "id", None) or not isinstance(token, str) or not token.strip():
            return False
        from agentless import _host_family
        try:
            family = _host_family(self.host)
        except ValueError:
            return False
        self._family = family
        try:
            import httpx
            address = ipaddress.ip_address(self.host.ip)
            port = int(os.environ["PM_AGENT_HTTPS_PORT"])
            if not 1 <= port <= 65535:
                return False
            authority = f"[{address}]" if address.version == 6 else str(address)
            self._client = httpx.AsyncClient(
                base_url=f"https://{authority}:{port}", verify=True,
                trust_env=False, follow_redirects=False, timeout=self.timeout,
                headers={"Authorization": f"Bearer {token.strip()}"})
            probe = await self._execute("echo patchmaster-ready")
            if probe.ok and probe.stdout.strip() == "patchmaster-ready":
                return True
        except Exception:
            pass
        await self.close()
        return False

    async def _execute(self, command: str) -> CommandResult:
        if self._client is None:
            return CommandResult(exit_code=1, ok=False, stderr="Agent connection unavailable")
        try:
            timeout = min(300, max(1, self.timeout - 5))
            response = await self._client.post("/run", json={"command": command, "timeout": timeout})
            if response.status_code == 200:
                body = response.json()
                rc, output = body.get("rc"), body.get("output")
                if type(rc) is int and isinstance(output, str):
                    return CommandResult(exit_code=rc, stdout=output, ok=rc == 0)
        except Exception:
            pass
        return CommandResult(exit_code=1, ok=False, stderr="Agent request failed")

    async def run(self, template, params=None) -> CommandResult:
        from command_templates import get_template
        if self._family not in ("linux", "windows"):
            return CommandResult(exit_code=1, ok=False, stderr="Agent connection unavailable")
        allowed = {get_template(self._family, name)
                   for name in ("list_packages", "reboot_required")}
        if template not in allowed or params:
            return CommandResult(exit_code=1, ok=False,
                                 stderr="Agent operation not enabled")
        if self._family == "windows":
            # The existing /run API uses cmd.exe on Windows. Encode only
            # fixed allowlisted scripts, never caller-provided PowerShell.
            script = "$ErrorActionPreference = 'Stop'; " + template
            encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
            return await self._execute("powershell.exe -NoProfile -NonInteractive -EncodedCommand " + encoded)
        return await self._execute(template)

    async def facts(self) -> dict:
        return {"transport": "agent", "available": self._client is not None}

    async def close(self) -> None:
        client, self._client = self._client, None
        self._family = None
        if client is not None:
            await client.aclose()


class SshConnector(Connector):
    def __init__(self, host=None, timeout: int = 60, credentials: Optional[dict] = None):
        super().__init__(host, timeout)
        self.credentials = credentials or {}
        self._client = None

    async def connect(self) -> bool:
        await self.close()
        ip = getattr(self.host, "ip", None) if self.host is not None else None
        if not ip or not self.credentials.get("username"):
            return False
        client = None
        try:
            import paramiko
            client = paramiko.SSHClient()
            # Trust only host keys provisioned out of band for the controller
            # service account. Unknown and changed keys must fail closed.
            client.load_system_host_keys()
            client.set_missing_host_key_policy(paramiko.RejectPolicy())
            client.connect(ip, username=self.credentials["username"],
                          password=self.credentials.get("password"),
                          key_filename=self.credentials.get("key_filename"),
                          timeout=self.timeout, banner_timeout=self.timeout)
            self._client = client
            return True
        except Exception:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass
            return False

    async def run(self, template, params=None) -> CommandResult:
        if self._client is None:
            return CommandResult(ok=False, stderr="SSH connection unavailable", exit_code=1)
        try:
            stdin, stdout, stderr = self._client.exec_command(template, timeout=self.timeout)
            out = stdout.read().decode("utf-8", "replace")
            err = stderr.read().decode("utf-8", "replace")
            rc = stdout.channel.recv_exit_status()
            return CommandResult(exit_code=rc, stdout=out, stderr=err, ok=(rc == 0))
        except Exception as e:
            return CommandResult(ok=False, stderr=str(e), exit_code=1)

    async def put_file(self, local, remote) -> bool:
        if self._client is None:
            return False
        try:
            with self._client.open_sftp() as sftp:
                sftp.put(local, remote)
            return True
        except Exception:
            return False

    async def get_file(self, remote, local) -> bool:
        if self._client is None:
            return False
        try:
            with self._client.open_sftp() as sftp:
                sftp.get(remote, local)
            return True
        except Exception:
            return False

    async def facts(self) -> dict:
        return {"transport": "ssh"}

    async def close(self) -> None:
        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                pass
            self._client = None


class WinRmConnector(Connector):
    def __init__(self, host=None, timeout: int = 60, credentials: Optional[dict] = None):
        super().__init__(host, timeout)
        self.credentials = credentials or {}
        self._session = None
        self._psrp = None

    async def connect(self) -> bool:
        await self.close()
        ip = getattr(self.host, "ip", None) if self.host is not None else None
        if not ip or self.credentials.get("cert_validation") is False:
            return False
        transport = self.credentials.get("transport", "negotiate")
        user = self.credentials.get("username")
        password = self.credentials.get("password", "")
        if transport != "certificate" and (not isinstance(user, str) or not user.strip()):
            return False
        try:
            if transport == "negotiate":
                from pypsrp.client import Client
                self._psrp = Client(ip, username=user, password=password,
                                    ssl=True, port=5986, auth="negotiate",
                                    cert_validation=True, connection_timeout=self.timeout)
            else:
                import winrm
                if transport == "ldap":
                    domain = self.credentials.get("domain", "")
                    if not isinstance(user, str) or not user:
                        return False
                    if domain and "\\" not in user and "@" not in user:
                        user = f"{domain}\\{user}"
                    transport = "ntlm"
                if transport not in ("ntlm", "kerberos", "certificate"):
                    return False
                if transport == "certificate":
                    cert = self.credentials.get("cert_pem")
                    key = self.credentials.get("key_pem")
                    if not cert or not key:
                        return False
                    auth = (None, None)
                    options = {"cert_pem": cert, "cert_key_pem": key}
                else:
                    auth = (user, password)
                    options = {}
                address = f"[{ip}]" if ":" in ip else ip
                operation_timeout = max(1, self.timeout)
                self._session = winrm.Session(
                    f"https://{address}:5986/wsman", auth=auth,
                    transport=transport, server_cert_validation="validate",
                    operation_timeout_sec=operation_timeout,
                    read_timeout_sec=operation_timeout + 10, **options)
            # Client constructors are lazy; establish and verify the session
            # by executing a harmless probe before reporting availability.
            probe = await self.run("Write-Output 'patchmaster-ready'")
            if probe.ok and probe.stdout.strip() == "patchmaster-ready":
                return True
        except Exception:
            pass
        await self.close()
        return False

    async def run(self, template, params=None) -> CommandResult:
        try:
            if self._psrp is not None:
                out, streams, had_errors = self._psrp.execute_ps(template)
                failed = bool(had_errors or getattr(streams, "had_errors", False))
                return CommandResult(exit_code=1 if failed else 0,
                                     stdout=str(out or ""), ok=not failed,
                                     stderr=str(streams) if failed else "")
            if self._session is not None:
                r = self._session.run_ps(template)
                return CommandResult(exit_code=r.status_code,
                                     stdout=r.std_out.decode("utf-8", "replace"),
                                     stderr=r.std_err.decode("utf-8", "replace"),
                                     ok=r.status_code == 0)
        except Exception:
            return CommandResult(exit_code=1, ok=False, stderr="WinRM execution failed")
        return CommandResult(exit_code=1, ok=False, stderr="WinRM connection unavailable")

    async def put_file(self, local, remote) -> bool:
        # No verified transfer implementation for this transport yet.
        return False

    async def get_file(self, remote, local) -> bool:
        return False

    async def facts(self) -> dict:
        return {"transport": "winrm",
                "available": self._session is not None or self._psrp is not None}

    async def close(self) -> None:
        self._session = None
        self._psrp = None


class RelayConnector(UnavailableConnector):
    transport = "relay"


def connector_for(host, mode: str = "agent", credentials: dict = None) -> Connector:
    mode = (mode or "agent").lower()
    creds = credentials or {}
    if mode == "ssh":
        return SshConnector(host, credentials=creds)
    if mode == "winrm":
        return WinRmConnector(host, credentials=creds)
    if mode == "relay":
        return RelayConnector(host)
    if mode == "agent":
        return AgentConnector(host)
    raise ValueError("Unsupported connector mode")