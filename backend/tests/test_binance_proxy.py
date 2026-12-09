from app import binance_proxy


def test_normalize_binance_ticker_accepts_fresh_btcusdt_event():
    now_ms = 1_800_000_000_500
    payload = {
        "e": "24hrTicker",
        "E": now_ms - 100,
        "s": "BTCUSDT",
        "c": "74500.12",
        "b": "74499.90",
        "a": "74500.30",
        "L": 123456,
    }

    tick = binance_proxy.normalize_binance_ticker(payload, now_ms=now_ms)

    assert tick is not None
    assert tick["s"] == "BTCUSDT"
    assert tick["c"] == "74500.12"
    assert tick["E"] == now_ms - 100


def test_normalize_binance_ticker_rejects_wrong_symbol_stale_and_crossed_quotes():
    now_ms = 1_800_000_000_500
    payload = {
        "e": "24hrTicker", "E": now_ms - 100, "s": "BTCUSDT",
        "c": "74500", "b": "74501", "a": "74500", "L": 123,
    }
    assert binance_proxy.normalize_binance_ticker(payload, now_ms=now_ms) is None
    assert binance_proxy.normalize_binance_ticker({**payload, "b": "74499", "a": "74501", "s": "ETHUSDT"}, now_ms=now_ms) is None
    assert binance_proxy.normalize_binance_ticker({**payload, "b": "74499", "a": "74501", "E": now_ms - 31_000}, now_ms=now_ms) is None


def test_normalize_binance_ticker_rejects_malformed_frames():
    assert binance_proxy.normalize_binance_ticker("not-json", now_ms=1_800_000_000_500) is None
    assert binance_proxy.normalize_binance_ticker({"e": "trade", "s": "BTCUSDT"}, now_ms=1_800_000_000_500) is None


def test_quote_uses_a_fresh_relay_tick_before_rest(monkeypatch):
    now_ms = 1_800_000_000_500
    monkeypatch.setattr(binance_proxy.time, "time", lambda: now_ms / 1000)
    monkeypatch.setattr(binance_proxy, "_latest_tick", {
        "e": "24hrTicker", "E": now_ms - 100, "s": "BTCUSDT",
        "c": "74500.12", "b": "74499.90", "a": "74500.30", "L": 123,
    })
    monkeypatch.setattr(binance_proxy, "_latest_rest_quote", None)
    monkeypatch.setattr(binance_proxy.urllib.request, "urlopen", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("REST should not be called")))

    assert binance_proxy.btc_quote() == {"symbol": "BTCUSDT", "price": "74500.12"}


def test_quote_returns_cached_rest_snapshot_without_second_provider_call(monkeypatch):
    now = 1_800_000_000.5
    monkeypatch.setattr(binance_proxy.time, "time", lambda: now)
    monkeypatch.setattr(binance_proxy, "_latest_tick", None)
    monkeypatch.setattr(binance_proxy, "_latest_rest_quote", {"symbol": "BTCUSDT", "price": "74500.12"})
    monkeypatch.setattr(binance_proxy, "_latest_rest_quote_at", now - 1)
    monkeypatch.setattr(binance_proxy.urllib.request, "urlopen", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("cached quote should be used")))

    assert binance_proxy.btc_quote() == {"symbol": "BTCUSDT", "price": "74500.12"}



def test_btc_stream_status_exposes_safe_diagnostics_without_client_identifiers(monkeypatch):
    monkeypatch.setattr(binance_proxy, "_status", {
        "status": "CONNECTED",
        "connected": True,
        "detail": "Fresh validated Binance BTCUSDT ticker received.",
        "last_attempt_at": "2026-12-09T18:00:00+00:00",
        "last_attempt_host": "stream.binance.com:9443",
        "last_tick_at": "2026-12-09T18:00:01+00:00",
        "ticks_received": 42,
    })
    monkeypatch.setattr(binance_proxy, "_clients", {"private-client-token": {}})
    monkeypatch.setattr(binance_proxy, "_worker_thread", None)

    status = binance_proxy.btc_stream_status()

    assert status["symbol"] == "BTCUSDT"
    assert status["status"] == "CONNECTED"
    assert status["connected"] is True
    assert status["ticks_received"] == 42
    assert status["active_clients"] == 1
    assert status["worker_running"] is False
    assert "private-client-token" not in repr(status)
