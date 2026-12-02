import asyncio
import json

from app import direct_feed


class FakeProviderResponse:
    def __init__(self, status_code, payload, headers=None):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self.is_success = 200 <= status_code < 300

    def json(self):
        return self._payload


class FakeAsyncClient:
    def __init__(self, response, captured):
        self.response = response
        self.captured = captured

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return False

    async def get(self, url, *, params=None, headers=None):
        self.captured.update({"url": url, "params": params, "headers": headers})
        return self.response


def test_direct_feed_preserves_invalid_key_status_and_never_exposes_key(monkeypatch):
    captured = {}
    secret = "sft_test_secret_value"
    provider = FakeProviderResponse(401, {"error": "invalid api key"})
    monkeypatch.setattr(
        direct_feed.httpx,
        "AsyncClient",
        lambda **kwargs: FakeAsyncClient(provider, captured),
    )

    response = asyncio.run(direct_feed._get_provider_json(
        "https://api.sifting.io/v1/snapshot/forex",
        secret,
        {"symbols": "EURUSD"},
    ))

    assert response.status_code == 401
    assert json.loads(response.body) == {"error": "invalid api key"}
    assert captured["headers"]["X-API-Key"] == secret
    assert secret.encode() not in response.body


def test_direct_feed_preserves_rate_limit_and_retry_after(monkeypatch):
    captured = {}
    provider = FakeProviderResponse(
        429,
        {"code": "rate_limit_exceeded", "message": "slow down"},
        {"Retry-After": "12", "X-RateLimit-Limit": "60", "X-RateLimit-Remaining": "0"},
    )
    monkeypatch.setattr(
        direct_feed.httpx,
        "AsyncClient",
        lambda **kwargs: FakeAsyncClient(provider, captured),
    )

    response = asyncio.run(direct_feed._get_provider_json(
        "https://api.sifting.io/v1/snapshot/forex",
        "sft_test_secret_value",
        {"symbols": "EURUSD"},
    ))

    assert response.status_code == 429
    assert response.headers["retry-after"] == "12"
    assert response.headers["x-ratelimit-limit"] == "60"
    assert response.headers["x-ratelimit-remaining"] == "0"
    assert json.loads(response.body)["code"] == "rate_limit_exceeded"

def test_siftingio_history_proxy_forwards_provider_cursor(monkeypatch):
    captured = {}

    async def fake_get_provider_json(url, key, params=None):
        captured.update({"url": url, "key": key, "params": params})
        from fastapi.responses import JSONResponse
        return JSONResponse(content={"data": []})

    monkeypatch.setattr(direct_feed, "_get_provider_json", fake_get_provider_json)
    response = asyncio.run(direct_feed.siftingio_history(
        symbol="XAUUSD",
        start="2025-10-01T00:00:00Z",
        end="2026-12-01T00:00:00Z",
        interval="1h",
        limit=2000,
        cursor="provider-next-page",
        x_api_key="sft_test_secret_value",
    ))

    assert response.status_code == 200
    assert captured["params"]["cursor"] == "provider-next-page"
    assert captured["params"]["interval"] == "1h"
    assert captured["params"]["limit"] == 2000

