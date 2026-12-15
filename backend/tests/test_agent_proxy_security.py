"""Regression tests for direct agent destination and redirect safety."""
import asyncio
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import HTTPException

from api import agent_proxy as proxy


@pytest.mark.parametrize("address", ["999.1.1.1", "127.0.0.1@other.example", "localhost",
                                      "fe80::1%eth0", "10.0.0.1/path", "10.0.0.1\n"])
def test_invalid_agent_destination(address):
    assert not proxy._is_valid_ip(address)
    with pytest.raises(HTTPException):
        proxy._agent_url_with_port(address, 8080, "/health")


def test_ipv6_destination_uses_brackets():
    assert proxy._agent_url_with_port("2001:db8::1", 8080, "/health") == "http://[2001:db8::1]:8080/health"
    with pytest.raises(HTTPException):
        proxy._agent_url_with_port("192.0.2.1", 65536, "/health")


def test_snapshot_download_refuses_redirect(monkeypatch):
    monkeypatch.setattr(proxy, "_validate_host_ip", AsyncMock())
    monkeypatch.setattr(proxy, "_candidate_agent_urls", AsyncMock(return_value=["http://192.0.2.1:8080/snapshot/archive/example"]))
    original = httpx.AsyncClient
    requests = []

    def handler(request):
        requests.append(str(request.url))
        return httpx.Response(302, headers={"Location": "http://198.51.100.1/"})

    def client(**kwargs):
        assert kwargs["trust_env"] is False
        assert kwargs["follow_redirects"] is False
        return original(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(proxy.httpx, "AsyncClient", client)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(proxy._get_stream("192.0.2.1", "/snapshot/archive/example", MagicMock(), host=MagicMock(agent_token="fixture")))
    assert exc.value.status_code == 502
    assert len(requests) == 1


def test_system_actions_pass_database_context(monkeypatch):
    monkeypatch.setattr(proxy, "_validate_host_ip", AsyncMock())
    post = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(proxy, "_post", post)
    db = MagicMock()
    asyncio.run(proxy.reboot_host("192.0.2.1", db=db, user=MagicMock()))
    assert post.await_args.kwargs["db"] is db
