import io
import json
import urllib.error
from email.message import Message

import pytest

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import siftingio_proxy as proxy
from app.main import app


client = TestClient(app)


def test_forex_snapshot_uses_one_batched_gzip_request_and_preserves_requested_order(monkeypatch):
    calls = []
    stamp = 1_800_000_000_000

    def fake_provider(path, api_key, params=None, **kwargs):
        calls.append((path, api_key, params, kwargs))
        # Provider order intentionally differs from the requested order.
        return {
            "data": [
                {"s": "GBPUSD", "p": "1.2710", "b": "1.2709", "a": "1.2711", "t": stamp},
                {"s": "EURUSD", "p": "1.0843", "b": "1.0842", "a": "1.0844", "t": stamp},
            ],
            "meta": {"as_of": stamp},
        }

    monkeypatch.setattr(proxy, "_provider_json", fake_provider)

    response = client.get(
        "/api/v1/direct-feed/siftingio/snapshot/forex",
        params={"symbols": "EURUSD,GBPUSD"},
        headers={"X-API-Key": "sft_test_key"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert [row["s"] for row in payload["data"]] == ["EURUSD", "GBPUSD"]
    assert payload["data"][0]["b"] == "1.0842"
    assert payload["data"][0]["a"] == "1.0844"
    assert payload["errors"] == {}
    assert calls == [(
        "/v1/snapshot/forex",
        "sft_test_key",
        {"symbols": "EURUSD,GBPUSD"},
        {"compressed": True},
    )]
    assert "sft_test_key" not in response.text


def test_forex_snapshot_returns_partial_data_and_identifies_missing_symbols(monkeypatch):
    stamp = 1_800_000_000_000
    monkeypatch.setattr(proxy, "_provider_json", lambda *args, **kwargs: {
        "data": [
            {"s": "EURUSD", "b": "1.0842", "a": "1.0844", "t": stamp},
            {"s": "GBPUSD", "b": "0", "a": "1.2700", "t": stamp},
        ],
    })

    response = client.get(
        "/api/v1/direct-feed/siftingio/snapshot/forex",
        params={"symbols": "EURUSD,GBPUSD"},
        headers={"X-API-Key": "sft_test_key"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert [row["s"] for row in payload["data"]] == ["EURUSD"]
    assert "GBPUSD" in payload["errors"]


def test_commodity_quote_uses_allowlisted_official_quote_endpoint(monkeypatch):
    calls = []
    stamp = 1_800_000_000_000

    def fake_provider(path, api_key, params=None, **kwargs):
        calls.append((path, api_key))
        return {"s": "XAUUSD", "b": "4073.40", "a": "4073.50", "t": stamp}

    monkeypatch.setattr(proxy, "_provider_json", fake_provider)

    response = client.get(
        "/api/v1/direct-feed/siftingio/quote/commodities/XAUUSD",
        headers={"X-API-Key": "sft_test_key"},
    )

    assert response.status_code == 200
    assert response.json() == {
        "s": "XAUUSD", "b": "4073.40", "a": "4073.50", "t": stamp,
    }
    assert calls == [("/v1/last/quote/commodities/XAUUSD", "sft_test_key")]


def test_history_routes_forex_and_commodity_symbols_to_the_matching_provider_path(monkeypatch):
    calls = []

    def fake_provider(path, api_key, params=None, **kwargs):
        calls.append((path, api_key, params, kwargs))
        return {"data": [{"t": 1_800_000_000_000, "o": "1", "h": "2", "l": "1", "c": "2"}]}

    monkeypatch.setattr(proxy, "_provider_json", fake_provider)
    headers = {"X-API-Key": "sft_test_key"}
    common = {
        "start": "2026-12-01T00:00:00Z",
        "end": "2026-12-02T00:00:00Z",
        "interval": "1h",
        "limit": "100",
        "order": "desc",
    }

    fx = client.get("/api/v1/direct-feed/siftingio/history/EURUSD", params=common, headers=headers)
    commodity = client.get("/api/v1/direct-feed/siftingio/history/XAUUSD", params=common, headers=headers)

    assert fx.status_code == 200
    assert commodity.status_code == 200
    assert calls[0][0] == "/v1/hist/forex/EURUSD/bars"
    assert calls[1][0] == "/v1/hist/commodities/XAUUSD/bars"
    for call in calls:
        assert call[2] == common
        assert call[3] == {"timeout": proxy.HISTORY_TIMEOUT_SECONDS, "compressed": True}


def test_proxy_rejects_unsupported_symbols_before_calling_provider(monkeypatch):
    def unexpected_provider_call(*args, **kwargs):
        raise AssertionError("Provider must not be called for unsupported symbols.")

    monkeypatch.setattr(proxy, "_provider_json", unexpected_provider_call)

    response = client.get(
        "/api/v1/direct-feed/siftingio/quote/commodities/NOTREAL",
        headers={"X-API-Key": "sft_test_key"},
    )

    assert response.status_code == 404


def test_proxy_requires_user_supplied_api_key():
    response = client.get(
        "/api/v1/direct-feed/siftingio/quote/commodities/XAUUSD",
    )
    assert response.status_code == 422


def test_proxy_preserves_burst_rate_limit_code_and_retry_after(monkeypatch):
    headers = Message()
    headers["Retry-After"] = "17"
    headers["X-RateLimit-Limit"] = "60"
    headers["X-RateLimit-Remaining"] = "0"
    error = urllib.error.HTTPError(
        "https://api.sifting.io/v1/snapshot/forex",
        429,
        "Too Many Requests",
        headers,
        io.BytesIO(json.dumps({
            "error": "rate_limit_exceeded",
            "message": "Burst limit exhausted",
            "retry_after": 17,
        }).encode()),
    )

    def raise_provider_error(*args, **kwargs):
        raise error

    monkeypatch.setattr(proxy.urllib.request, "urlopen", raise_provider_error)

    with pytest.raises(HTTPException) as raised:
        proxy._provider_json("/v1/snapshot/forex", "sft_test_key")

    assert raised.value.status_code == 429
    assert "REST rate limit reached" in raised.value.detail
    assert "17 seconds" in raised.value.detail
    assert raised.value.headers["Retry-After"] == "17"
    assert raised.value.headers["X-RateLimit-Remaining"] == "0"


def test_proxy_distinguishes_exhausted_monthly_quota_from_burst_rate_limit(monkeypatch):
    headers = Message()
    headers["Retry-After"] = "86400"
    headers["X-Quota-Limit"] = "10000"
    headers["X-Quota-Used"] = "10000"
    headers["X-Quota-Remaining"] = "0"
    error = urllib.error.HTTPError(
        "https://api.sifting.io/v1/last/quote/commodities/XAUUSD",
        429,
        "Too Many Requests",
        headers,
        io.BytesIO(json.dumps({
            "error": "monthly_quota_exceeded",
            "message": "Monthly REST allowance exhausted",
            "quota": 10000,
            "used": 10000,
            "retry_after": 86400,
        }).encode()),
    )

    def raise_provider_error(*args, **kwargs):
        raise error

    monkeypatch.setattr(proxy.urllib.request, "urlopen", raise_provider_error)

    with pytest.raises(HTTPException) as raised:
        proxy._provider_json("/v1/last/quote/commodities/XAUUSD", "sft_test_key")

    assert raised.value.status_code == 429
    assert "monthly REST quota exhausted" in raised.value.detail
    assert "10000/10000" in raised.value.detail
    assert raised.value.headers["Retry-After"] == "86400"
    assert raised.value.headers["X-Quota-Remaining"] == "0"


def test_provider_quote_validation_rejects_crossed_or_wrong_symbol_quotes():
    with pytest.raises(HTTPException):
        proxy._validate_quote(
            {"s": "EURUSD", "b": "1.2", "a": "1.1", "t": 1_800_000_000_000},
            "EURUSD",
        )



def test_stream_session_returns_short_lived_ticket_without_echoing_key(monkeypatch):
    calls = []
    monkeypatch.setattr(
        proxy,
        "create_v2_relay_session",
        lambda key, symbols, loop: calls.append((key, symbols, loop)) or "opaque-test-ticket",
    )
    response = client.post(
        "/api/v1/direct-feed/siftingio/stream-session",
        json={"symbols": ["XAUUSD", "EURUSD"]},
        headers={"X-API-Key": "sft_personal_test_key"},
    )
    assert response.status_code == 200
    assert response.json() == {
        "ticket": "opaque-test-ticket",
        "expires_in_seconds": 60,
        "symbols": ["XAUUSD", "EURUSD"],
        "transport": "BACKEND_RELAY",
    }
    assert calls[0][0] == "sft_personal_test_key"
    assert calls[0][1] == ["XAUUSD", "EURUSD"]
    assert "sft_personal_test_key" not in response.text


def test_stream_session_rejects_device_key_that_differs_from_backend_key(monkeypatch):
    def reject_key(*args, **kwargs):
        raise PermissionError("The device key does not match the backend key.")

    monkeypatch.setattr(proxy, "create_v2_relay_session", reject_key)
    response = client.post(
        "/api/v1/direct-feed/siftingio/stream-session",
        json={"symbols": ["XAUUSD", "EURUSD"]},
        headers={"X-API-Key": "sft_different_key"},
    )
    assert response.status_code == 403
    assert "does not match" in response.json()["detail"]
    assert "sft_different_key" not in response.text


def test_history_proxy_accepts_one_minute_bars(monkeypatch):
    calls = []

    def fake_provider(path, api_key, params=None, **kwargs):
        calls.append((path, params))
        return {"data": [{"t": 1_800_000_000_000, "o": "1", "h": "2", "l": "1", "c": "2"}]}

    monkeypatch.setattr(proxy, "_provider_json", fake_provider)
    response = client.get(
        "/api/v1/direct-feed/siftingio/history/EURUSD",
        params={
            "start": "2026-12-01T00:00:00Z",
            "end": "2026-12-02T00:00:00Z",
            "interval": "1m",
            "limit": "100",
        },
        headers={"X-API-Key": "sft_test_key"},
    )
    assert response.status_code == 200
    assert calls[0][0] == "/v1/hist/forex/EURUSD/bars"
    assert calls[0][1]["interval"] == "1m"


def test_shared_stream_uses_ticket_subprotocol_and_relays_provider_events(monkeypatch):
    import asyncio

    ticket = "one-time-relay-ticket-123456789"
    queue = asyncio.Queue(maxsize=8)
    queue.put_nowait({
        "f": "tick", "s": "EURUSD", "p": "1.08425",
        "b": "1.08420", "a": "1.08430", "t": 1_800_000_000_000,
        "initial": True,
    })
    claimed = []
    released = []
    monkeypatch.setattr(
        proxy,
        "claim_v2_relay_session",
        lambda value: claimed.append(value) or {"symbols": ["EURUSD"], "queue": queue}
        if value == ticket else None,
    )
    monkeypatch.setattr(proxy, "release_v2_relay_session", lambda value: released.append(value))

    with client.websocket_connect(
        "/api/v1/direct-feed/siftingio/stream",
        subprotocols=["tradesight-relay", "tradesight-ticket." + ticket],
    ) as websocket:
        assert websocket.accepted_subprotocol == "tradesight-relay"
        assert websocket.receive_json()["op"] == "auth"
        connecting = websocket.receive_json()
        assert connecting["f"] == "status"
        assert connecting["status"] == "CONNECTING"
        tick = websocket.receive_json()
        assert tick["f"] == "tick"
        assert tick["s"] == "EURUSD"
        assert tick["initial"] is True
        websocket.send_json({"op": "ping"})
        assert websocket.receive_json()["f"] == "pong"

    assert claimed == [ticket]
    assert released == [ticket]


def test_shared_stream_rejects_missing_ticket_subprotocol():
    with pytest.raises(Exception):
        with client.websocket_connect(
            "/api/v1/direct-feed/siftingio/stream",
            subprotocols=["tradesight-relay"],
        ):
            pass
