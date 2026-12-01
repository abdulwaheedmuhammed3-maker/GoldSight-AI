import pytest
from concurrent.futures import ThreadPoolExecutor
from app import market


@pytest.fixture(autouse=True)
def use_fresh_stream_quote_for_historical_adapter_tests(monkeypatch):
    # Historical adapter unit tests isolate REST parsing from the live WS lifecycle.
    monkeypatch.setattr(market, "_siftingio_stream_quote", lambda: {
        "symbol": "XAUUSD", "provider_symbol": "XAUUSD",
        "provider": "SiftingIO WebSocket com ticks", "status": "LIVE",
        "price": 4344.1, "bid": 4344.0, "ask": 4344.2, "spread": 0.2,
        "digits": 2, "updated_at": market.datetime.now(market.timezone.utc).isoformat(),
        "quote_type": "live_websocket_tick", "provider_role": "PRIMARY",
    })
    monkeypatch.setattr(market, "_merge_siftingio_stream_candles", lambda candles, timeframe: (candles, 0))
    monkeypatch.setattr(market, "XAU_STREAM_CANDLE_MAX_AGE_SECONDS", {
        timeframe: 10**9 for timeframe in market.TIMEFRAME_SECONDS
    })
    def fresh_completed_stream(timeframe, limit=2):
        seconds = market.TIMEFRAME_SECONDS[timeframe]
        now_ts = market.datetime.now(market.timezone.utc).timestamp()
        stamp = int(now_ts // seconds) * seconds - seconds
        return {"candles": [{
            "time": stamp, "open": 4340.0, "high": 4345.0,
            "low": 4338.0, "close": 4344.0, "closed": True,
            "tick_count": 25,
        }], "active_candle": None}
    from app import siftingio_stream
    monkeypatch.setattr(siftingio_stream, "get_xau_stream_candles", fresh_completed_stream)


@pytest.fixture(autouse=True)
def clear_siftingio_quote_cache():
    market._SIFTINGIO_QUOTE_CACHE.clear()
    yield
    market._SIFTINGIO_QUOTE_CACHE.clear()


def test_exness_is_primary_for_btc_cfd_candles(monkeypatch):
    monkeypatch.delenv("MARKET_DATA_PROVIDER_BTCUSD", raising=False)
    monkeypatch.setenv("MARKET_DATA_PROVIDER", "exness")
    candles = [
        {"time": 1_800_000_000, "open": 2000, "high": 2001, "low": 1999, "close": 2000},
        {"time": 1_800_000_900, "open": 2000, "high": 2002, "low": 1999, "close": 2001},
    ]
    expected = {
        "symbol": "BTCUSD", "provider": "Exness Trader API",
        "status": "LIVE", "candles": candles,
    }
    monkeypatch.setattr("app.exness.exness_market", lambda symbol, timeframe, limit=240: expected)

    btc = market._fetch_market_unchecked("BTCUSD", "15m", limit=120)

    assert btc is expected
    assert btc["provider"] == "Exness Trader API"


def test_live_quote_uses_exness_for_btc_cfd_primary(monkeypatch):
    monkeypatch.delenv("MARKET_DATA_PROVIDER_BTCUSD", raising=False)
    monkeypatch.setenv("MARKET_DATA_PROVIDER", "exness")
    monkeypatch.setattr("app.exness.exness_quote", lambda symbol: {
        "symbol": symbol, "provider": "Exness Trader API · tick feed",
        "status": "LIVE", "price": 74500.0, "bid": 74499.0, "ask": 74501.0,
        "spread": 2.0, "updated_at": market.datetime.now(market.timezone.utc).isoformat(),
    })

    quote = market.fetch_live_quote("BTCUSD")

    assert quote["provider"] == "Exness Trader API · tick feed"
    assert quote["status"] == "LIVE"


def test_xau_quote_uses_siftingio_when_explicit_override_is_set(monkeypatch):
    monkeypatch.setenv("MARKET_DATA_PROVIDER_XAUUSD", "siftingio")
    monkeypatch.setenv("MARKET_DATA_PROVIDER", "oanda")
    monkeypatch.setattr(market, "_siftingio_stream_quote", lambda: {
        "symbol": "XAUUSD", "provider": "SiftingIO WebSocket com ticks",
        "status": "LIVE", "price": 4321.3, "bid": 4321.2, "ask": 4321.4,
        "spread": 0.2, "updated_at": market.datetime.now(market.timezone.utc).isoformat(),
    })

    quote = market.fetch_live_quote("XAUUSD")

    assert quote["provider"] == "SiftingIO WebSocket com ticks"
    assert quote["status"] == "LIVE"
    assert quote["bid"] == 4321.2
    assert quote["ask"] == 4321.4


def test_siftingio_quote_cache_deduplicates_and_expires(monkeypatch):
    market.SIFTINGIO_QUOTE_CACHE.clear()
    clock = iter([100.0, 100.0, 104.0, 106.0, 106.0])
    calls = []

    def fake_monotonic():
        return next(clock)

    def fake_json(path, params=None):
        calls.append(path)
        return {
            "s": "XAUUSD", "b": "4321.20", "a": "4321.40",
            "t": int(market.datetime.now(market.timezone.utc).timestamp() * 1000),
        }

    monkeypatch.setattr(market, "_siftingio_cache_clock", fake_monotonic)
    monkeypatch.setattr(market, "_siftingio_json", fake_json)

    first = market._siftingio_quote()
    second = market._siftingio_quote()
    assert first == second
    assert len(calls) == 1

    third = market._siftingio_quote()
    assert third["status"] == "LIVE"
    assert len(calls) == 2
    market.SIFTINGIO_QUOTE_CACHE.clear()


def test_siftingio_quote_rejects_stale_data(monkeypatch):
    monkeypatch.setattr(market, "_siftingio_json", lambda path, params=None: {
        "s": "XAUUSD", "b": "4321.20", "a": "4321.40", "t": 1000,
    })
    with pytest.raises(market.MarketUnavailable, match="stale"):
        market._siftingio_quote()



def test_siftingio_history_diagnostics_report_freshness_and_cursor(monkeypatch):
    now = market.datetime.now(market.timezone.utc)
    now_ms = int(now.timestamp() * 1000)
    base = (now_ms // 900000) * 900000 - 60 * 900000
    rows = []
    for index in range(45):
        price = 4300 + index
        rows.append({"t": base + index * 900000, "o": price, "h": price + 2,
                     "l": price - 2, "c": price + 1, "v": 12})

    def fake(path, params=None):
        if "/hist/" in path:
            return {"data": list(reversed(rows)), "meta": {
                "as_of": "provider-as-of", "next_cursor": "next-page-token",
            }}
        return {"s": "XAUUSD", "b": "4344.0", "a": "4344.2", "t": now_ms}

    monkeypatch.setattr(market, "_siftingio_json", fake)
    result = market._siftingio_market("15m", limit=120)
    diagnostics = result["history_diagnostics"]

    assert diagnostics["provider_as_of"] == "provider-as-of"
    assert diagnostics["provider_next_cursor"] == "next-page-token"
    assert diagnostics["newest_candle_at"] == diagnostics["final_newest_candle_at"]
    assert diagnostics["newest_candle_age_seconds"] >= 0
    assert diagnostics["requested_end_to_newest_candle_seconds"] >= 0
    from datetime import datetime
    requested_end = datetime.fromisoformat(diagnostics["requested_end"].replace("Z", "+00:00"))
    assert abs((requested_end - now).total_seconds()) < 1


def test_siftingio_market_normalizes_historical_bars(monkeypatch):
    now_ms = int(market.datetime.now(market.timezone.utc).timestamp() * 1000)
    base = (now_ms // 900000) * 900000 - 60 * 900000
    rows = []
    for index in range(45):
        price = 4300 + index
        rows.append({"t": base + index * 900000, "o": price, "h": price + 2,
                     "l": price - 2, "c": price + 1, "v": 12})
    def fake(path, params=None):
        if "/hist/" in path:
            assert params["interval"] == "15m"
            assert params.get("start")
            assert params.get("end")
            assert params.get("order") == "desc"
            return {"data": list(reversed(rows)), "meta": {"as_of": "provider-test-as-of"}}
        return {"s": "XAUUSD", "b": "4344.0", "a": "4344.2", "t": now_ms}
    monkeypatch.setattr(market, "_siftingio_json", fake)
    result = market._siftingio_market("15m", limit=120)
    assert len(result["candles"]) == 45
    assert result["candles"][-1]["close"] == 4345
    assert result["provider"].startswith("SiftingIO")
    diagnostics = result["history_diagnostics"]
    assert diagnostics["requested_interval"] == "15m"
    assert diagnostics["returned_rows"] == 45
    assert diagnostics["valid_unique_candles"] == 45
    assert diagnostics["provider_as_of"] == "provider-test-as-of"
    assert diagnostics["newest_candle_at"] == market._utc_iso(rows[-1]["t"] // 1000)
    assert diagnostics["final_newest_candle_at"] == diagnostics["newest_candle_at"]


def test_btc_exness_failure_falls_back_to_binance_chart_quote(monkeypatch):
    monkeypatch.delenv("MARKET_DATA_PROVIDER_BTCUSD", raising=False)
    monkeypatch.setenv("MARKET_DATA_PROVIDER", "exness")
    def exness_unavailable(symbol):
        raise market.MarketUnavailable("Exness BTCUSD CFD is unavailable for this account.")

    monkeypatch.setattr("app.exness.exness_quote", exness_unavailable)
    monkeypatch.setattr(market, "binance_quote", lambda symbol: {
        "symbol": "BTCUSD", "provider": "Binance public spot API · book ticker",
        "status": "LIVE", "price": 74500.0, "bid": 74499.0, "ask": 74501.0,
        "spread": 2.0, "updated_at": market.datetime.now(market.timezone.utc).isoformat(),
    })

    quote = market.fetch_live_quote("BTCUSD")

    assert quote["provider"] == "Binance public spot API · book ticker"
    assert quote["status"] == "LIVE"
    assert quote["provider_role"] == "FALLBACK"
    assert quote["primary_provider"] == "exness"


def test_binance_quote_rejects_non_btc_symbol():
    try:
        market.binance_quote("XAUUSD")
    except market.MarketUnavailable as exc:
        assert "supports BTCUSD only" in str(exc)
    else:
        raise AssertionError("Binance quote adapter must reject non-BTC symbols")



def test_xaus_quote_returns_indicative_reference_quote(monkeypatch):
    monkeypatch.setattr(market, "_http_json", lambda url: {
        "spot_usd_oz": 4321.25,
        "price_as_of": "2026-11-09T12:00:00+00:00",
        "data_state": {"status": "fresh", "age_seconds": 45},
        "updated_at": "2026-11-09T12:00:00+00:00",
    })

    quote = market.xaus_quote("XAUUSD")

    assert quote["provider"] == "XAUS indicative spot API"
    assert quote["quote_type"] == "INDICATIVE_REFERENCE"
    assert quote["provider_role"] == "FALLBACK"
    assert quote["price"] == 4321.25
    assert quote["bid"] == quote["ask"] == 4321.25
    assert quote["spread"] == 0.0


def test_xaus_quote_rejects_stale_reference_data(monkeypatch):
    monkeypatch.setattr(market, "_http_json", lambda url: {
        "spot_usd_oz": 4321.25,
        "price_as_of": "2026-11-09T10:00:00+00:00",
        "data_state": {"status": "stale", "age_seconds": 7200},
        "updated_at": "2026-11-09T10:00:00+00:00",
    })

    with pytest.raises(market.MarketUnavailable, match="stale"):
        market.xaus_quote("XAUUSD")


def test_xauusd_siftingio_override_is_honored_without_cross_provider_fallback(monkeypatch):
    monkeypatch.setenv("MARKET_DATA_PROVIDER_XAUUSD", "siftingio")
    monkeypatch.setenv("MARKET_DATA_PROVIDER", "oanda")
    monkeypatch.setenv("MARKET_DATA_FALLBACK_PROVIDER", "oanda")
    assert market._primary_provider("XAUUSD") == "siftingio"
    assert market._fallback_quote_provider("XAUUSD") == ""
    assert market._fallback_provider("XAUUSD") == ""


def test_exness_is_primary_for_xau_quotes(monkeypatch):
    monkeypatch.delenv("MARKET_DATA_PROVIDER_XAUUSD", raising=False)
    monkeypatch.setattr("app.exness.exness_quote", lambda symbol: {
        "symbol": symbol, "provider": "Exness Trader API · tick feed",
        "status": "LIVE", "price": 4321.25, "bid": 4321.2, "ask": 4321.3,
        "spread": 0.1, "updated_at": market.datetime.now(market.timezone.utc).isoformat(),
    })
    quote = market.fetch_live_quote("XAUUSD")
    assert quote["provider"] == "Exness Trader API · tick feed"
    assert quote["status"] == "LIVE"


def test_exness_is_primary_for_xau_candles(monkeypatch):
    monkeypatch.delenv("MARKET_DATA_PROVIDER_XAUUSD", raising=False)
    expected = {"symbol": "XAUUSD", "provider": "Exness Trader API",
                "status": "LIVE", "candles": []}
    monkeypatch.setattr("app.exness.exness_market", lambda symbol, timeframe, limit=240: expected)
    result = market._market_from_provider("XAUUSD", "1h", 120, "exness")
    assert result is expected


def test_parallel_siftingio_timeframes_share_one_quote_request(monkeypatch):
    now_ms = int(market.datetime.now(market.timezone.utc).timestamp() * 1000)
    base = (now_ms // 900000) * 900000 - 60 * 900000
    rows = [
        {"t": base + index * 900000, "o": 4300 + index, "h": 4302 + index,
         "l": 4298 + index, "c": 4301 + index, "v": 12}
        for index in range(45)
    ]
    def fake(path, params=None):
        if "/hist/" in path:
            return {"data": list(reversed(rows)), "meta": {"as_of": "provider-test-as-of"}}
        raise AssertionError("XAUUSD market candles must not request the REST quote endpoint")

    monkeypatch.setattr(market, "_siftingio_json", fake)
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(lambda tf: market._siftingio_market(tf, limit=120),
                                    ("5m", "15m", "1h", "5m")))

    assert all(result["status"] == "LIVE" for result in results)
    assert all(result["provider"] == "SiftingIO WebSocket com ticks" for result in results)
    assert all(result["spread"] == pytest.approx(0.2) for result in results)


def test_siftingio_market_supports_native_30m_candles(monkeypatch):
    now_ms = int(market.datetime.now(market.timezone.utc).timestamp() * 1000)
    base = (now_ms // 1800000) * 1800000 - 60 * 1800000
    rows = []
    for index in range(45):
        price = 4300 + index
        rows.append({"t": base + index * 1800000, "o": price, "h": price + 2,
                     "l": price - 2, "c": price + 1, "v": 12})

    def fake(path, params=None):
        if "/hist/" in path:
            assert params["interval"] == "30m"
            assert params.get("start")
            assert params.get("end")
            assert params.get("order") == "desc"
            return {"data": list(reversed(rows)), "meta": {"as_of": "provider-test-as-of"}}
        return {"s": "XAUUSD", "b": "4344.0", "a": "4344.2", "t": now_ms}

    monkeypatch.setattr(market, "_siftingio_json", fake)
    result = market._siftingio_market("30m", limit=120)
    assert len(result["candles"]) == 45
    assert result["candles"][-1]["close"] == 4345
    assert result["history_diagnostics"]["requested_interval"] == "30m"
    assert result["history_diagnostics"]["final_newest_candle_at"] == market._utc_iso(rows[-1]["t"] // 1000)



def test_xau_primary_provider_allows_explicit_siftingio(monkeypatch):
    from app.market import _primary_provider

    monkeypatch.setenv("MARKET_DATA_PROVIDER_XAUUSD", "siftingio")

    assert _primary_provider("XAUUSD") == "siftingio"


def test_siftingio_xau_quote_falls_back_to_same_provider_rest_snapshot(monkeypatch):
    from app import market

    expected = {
        "symbol": "XAUUSD",
        "provider": "SiftingIO aggregated commodities reference feed",
        "status": "LIVE",
        "price": 2300.0,
        "bid": 2299.9,
        "ask": 2300.1,
        "spread": 0.2,
        "updated_at": "2026-11-30T12:00:00+00:00",
    }
    monkeypatch.setattr(
        market, "_siftingio_stream_quote",
        lambda: (_ for _ in ()).throw(market.MarketUnavailable("stream offline")),
    )
    monkeypatch.setattr(market, "_siftingio_quote", lambda symbol: dict(expected))

    result = market._quote_from_provider("XAUUSD", "siftingio")

    assert result["price"] == 2300.0
    assert "REST top-of-book snapshot" in result["provider_note"]
    assert result["status"] == "STALE"
    assert result["quote_status"] == "SNAPSHOT"
    assert result["quote_transport"] == "REST_SNAPSHOT"


def test_setup_cooldown_fails_open_when_database_is_unreachable(monkeypatch):
    from app import setup_history

    monkeypatch.setattr(setup_history, "database_configured", lambda: True)
    monkeypatch.setattr(
        setup_history, "_get_pool",
        lambda: (_ for _ in ()).throw(RuntimeError("database DNS unavailable")),
    )

    assert setup_history.is_symbol_in_setup_cooldown("XAUUSD", 10) is False



def test_btc_exness_auth_rejection_uses_binance_during_cooldown(monkeypatch):
    market._PROVIDER_AUTH_FAILURES.clear()
    monkeypatch.delenv("MARKET_DATA_PROVIDER_BTCUSD", raising=False)
    monkeypatch.delenv("MARKET_DATA_FALLBACK_PROVIDER_BTCUSD", raising=False)
    monkeypatch.setenv("MARKET_DATA_FALLBACK_PROVIDER", "oanda")
    exness_calls = []

    def rejected_exness(symbol):
        exness_calls.append(symbol)
        raise market.MarketUnavailable(
            "Exness REST authentication failed (HTTP 401, provider_code=AUTH_INVALID_API_KEY)."
        )

    monkeypatch.setattr("app.exness.exness_quote", rejected_exness)
    monkeypatch.setattr(market, "binance_quote", lambda symbol: {
        "symbol": symbol, "provider": "Binance public spot API · book ticker",
        "status": "LIVE", "price": 74500.0, "bid": 74499.0, "ask": 74501.0,
        "spread": 2.0, "updated_at": market.datetime.now(market.timezone.utc).isoformat(),
    })

    first = market.fetch_live_quote("BTCUSD")
    second = market.fetch_live_quote("BTCUSD")

    assert first["provider_role"] == "FALLBACK"
    assert second["provider"] == "Binance public spot API · book ticker"
    assert exness_calls == ["BTCUSD"]
    market._PROVIDER_AUTH_FAILURES.clear()
