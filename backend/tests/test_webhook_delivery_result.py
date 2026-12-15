"""Regression checks for strict webhook delivery result classification."""
import asyncio

import httpx

from api.webhook_retry import deliver_with_retry, WebhookRetryConfig


def test_webhook_redirect_not_reported_as_delivered(monkeypatch):
    original = httpx.AsyncClient

    def factory(**kwargs):
        return original(transport=httpx.MockTransport(
            lambda request: httpx.Response(302, headers={"Location": "https://example.test/other"})),
            **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    ok, status, attempts = asyncio.run(deliver_with_retry(
        "https://example.test/webhook", {}, config=WebhookRetryConfig(max_retries=1)))
    assert not ok
    assert status == 302
    assert attempts[0]["success"] is False
