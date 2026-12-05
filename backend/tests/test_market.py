import pytest
from app.market import analyze, no_setup


def test_liquidity_sweep_evidence_reports_level_and_wick_reclaim():
    from app.market import _liquidity_sweep_evidence

    bars = [
        {"time": i, "open": 100, "high": 102, "low": 99, "close": 100}
        for i in range(10)
    ]
    bars.append({"time": 10, "open": 99.2, "high": 101, "low": 98,
                 "close": 99.5})

    evidence = _liquidity_sweep_evidence(bars, lookback=10)

    assert evidence["bullish"] is True
    assert evidence["bearish"] is False
    assert evidence["sell_side_level"] == 99
    assert evidence["swept_low"] == 98
    assert evidence["bullish_reclaim_distance"] == 0.5


def test_liquidity_sweep_requires_reclaim_and_sufficient_history():
    from app.market import _liquidity_sweep_evidence

    bars = [
        {"time": i, "open": 100, "high": 102, "low": 99, "close": 100}
        for i in range(10)
    ]
    bars.append({"time": 10, "open": 99, "high": 101, "low": 98,
                 "close": 98.5})
    assert _liquidity_sweep_evidence(bars)["bullish"] is False
    assert _liquidity_sweep_evidence(bars[:5])["bullish"] is False


def test_no_setup_is_explicit_and_has_no_fake_prices():
    result = no_setup("feed offline")
    assert result["status"] == "NO SETUP"
    assert result["entry"] is None


def test_chart_candles_without_live_spread_cannot_create_trade_setup():
    from app.main import _require_live_spread

    result = _require_live_spread(
        {"status": "BUY", "entry": 100, "stop_loss": 99, "take_profits": [101]},
        {"candles": [{"time": 1}], "quote_status": "OFFLINE", "spread": None},
    )

    assert result["status"] == "NO SETUP"
    assert result["entry"] is None
    assert result["quote_status"] == "OFFLINE"
    assert "chart only" in result["reasons"][0]
    assert result["stop_loss"] is None
    assert result["take_profits"] == []


def test_insufficient_candles_never_generates_signal():
    candles = [{"time": i, "open": 100, "high": 101, "low": 99, "close": 100} for i in range(10)]
    result = analyze(candles, "XAUUSD", "15m", 0.1)
    assert result["status"] == "NO SETUP"
    assert result["entry"] is None


def test_signal_engine_never_claims_confidence_is_probability():
    candles = [{"time": i*900, "open": 100, "high": 101, "low": 99, "close": 100} for i in range(50)]
    result = analyze(candles, "XAUUSD", "15m", 0.01)
    assert result["status"] == "NO SETUP"


def _candles_with_trend(count, start_time, seconds, rising):
    candles = []
    for i in range(count):
        base = 100 + i * (0.2 if rising else -0.2)
        candles.append({
            "time": start_time + i * seconds,
            "open": base - 0.05,
            "high": base + 0.3,
            "low": base - 0.2,
            "close": base + 0.1,
            "volume": 100,
        })
    return candles


def test_lower_timeframe_requires_higher_timeframe_context_after_zone_reaction(monkeypatch):
    context = {
        "side": "DEMAND", "status": "NEAR_ZONE",
        "nearest_zone": {"lower": 110.0, "upper": 111.0, "strength_score": 60},
        "distance_atr": 0.5,
    }
    _patch_signal_candidate(monkeypatch, context)
    result = analyze(
        _signal_candidate_candles(), "XAUUSD", "15m", 0.1,
        include_last_completed=True,
    )
    assert result["status"] == "NO SETUP"
    assert "higher-timeframe candles are not available" in result["reasons"][0].lower()
    assert result["candidate_side"] == "BUY"
    assert result["setup_state"] == "DEVELOPING"


def test_higher_timeframe_disagreement_is_context_not_zone_signal_veto(monkeypatch):
    context = {
        "side": "DEMAND", "status": "NEAR_ZONE",
        "nearest_zone": {"lower": 110.0, "upper": 111.0, "strength_score": 60},
        "distance_atr": 0.5,
    }
    _patch_signal_candidate(monkeypatch, context)
    higher_candles = _candles_with_trend(60, 1_800_000_000, 3600, rising=False)
    result = analyze(
        _signal_candidate_candles(), "XAUUSD", "15m", 0.1, higher_candles,
        include_last_completed=True,
    )
    assert result["status"] == "BUY"
    assert result["higher_timeframe_trend"] == "BEARISH"
    assert result["entry"] is not None
    assert any("counter to the local" in item.lower() or "higher-timeframe trend is bearish" in item.lower() for item in result["reasons"])
    assert result.get("pending_conditions", []) == []


def test_four_hour_analysis_does_not_require_unavailable_higher_timeframe():
    candles = _candles_with_trend(60, 1_800_000_000, 14400, rising=True)
    result = analyze(candles, "XAUUSD", "4h", 0.1)
    assert "Higher-timeframe confirmation is unavailable" not in result["reasons"][0]



def test_normalize_candles_sorts_and_deduplicates_latest_timestamp():
    from app.market import normalize_candles

    def candle(time, close):
        return {"time": time, "open": close - 0.2, "high": close + 0.5,
                "low": close - 0.5, "close": close}

    candles = [candle(1800, 3), candle(900, 1), candle(1800, 4), candle(0, 2)]
    normalized = normalize_candles(candles)
    assert [row["time"] for row in normalized] == [0, 900, 1800]
    assert normalized[-1]["close"] == 4


def test_completed_candles_excludes_forming_and_future_bars():
    from app.market import completed_candles

    candles = [
        {"time": 2700, "open": 3.5, "high": 4.5, "low": 3, "close": 4},
        {"time": 900, "open": 1.5, "high": 2.5, "low": 1, "close": 2},
        {"time": 1800, "open": 2.5, "high": 3.5, "low": 2, "close": 3},
        {"time": 3600, "open": 4.5, "high": 5.5, "low": 4, "close": 5},
    ]
    # At 00:52:30, bars beginning at 00:15 and 00:30 are complete;
    # the 00:45 bar is still forming and the 01:00 bar is in the future.
    result = completed_candles(candles, "15m", now_ts=3150)
    assert [row["time"] for row in result] == [900, 1800]


def test_completed_candles_respects_explicit_unclosed_flag():
    from app.market import completed_candles

    candles = [
        {"time": 0, "open": 1, "high": 2, "low": 0.5, "close": 1.5, "closed": True},
        {"time": 900, "open": 1, "high": 2, "low": 0.5, "close": 1.5, "closed": False},
    ]
    result = completed_candles(candles, "15m", now_ts=2000)
    assert [row["time"] for row in result] == [0]


def _utc_iso_for_test(stamp):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat()


def test_live_analysis_uses_latest_verified_completed_bar():
    from app.market import analyze

    candles = _candles_with_trend(60, 1_800_000_000, 900, rising=True)
    # Explicit live mode consumes the full list supplied by the timestamp gate,
    # rather than dropping its newest already-completed candle a second time.
    result = analyze(candles, "XAUUSD", "4h", 0.1, include_last_completed=True)
    assert result["signal_time"] == _utc_iso_for_test(candles[-1]["time"])



def test_major_fx_symbols_reach_provider_instead_of_being_rejected(monkeypatch):
    from app import main
    from app.market import MarketUnavailable

    def unavailable(symbol, timeframe):
        raise MarketUnavailable("test provider offline")

    monkeypatch.setattr(main, "fetch_timeframe_market", unavailable)
    main._MARKET_SCAN_BATCH_CACHE.clear()
    monkeypatch.setattr(
        main,
        "instrument_market_status",
        lambda symbol, provider=None: {
            "market_status": "OPEN", "market_phase": "TRADING",
            "next_open_at": None, "schedule_timezone": "UTC",
            "schedule_source": "test session",
        },
    )
    for symbol in ("EURUSD", "GBPUSD"):
        response = main.market(symbol, "15m")
        assert response.status_code == 503
        assert symbol.encode() in response.body
        assert b"test provider offline" in response.body



def test_mt5_symbol_resolves_common_fx_broker_suffixes(monkeypatch):
    from app.market import _mt5_symbol

    class FakeMT5:
        def __init__(self, available):
            self.available = set(available)
            self.selected = []

        def symbol_info(self, name):
            return type("Info", (), {"visible": name in self.selected})() if name in self.available else None

        def symbol_select(self, name, visible):
            self.selected.append(name)
            return True

    for available, expected in [
        ({"EURUSDm"}, "EURUSDm"),
        ({"GBPUSD.a"}, "GBPUSD.a"),
    ]:
        mt5 = FakeMT5(available)
        assert _mt5_symbol(mt5, expected[:6]) == expected


def test_normalize_candles_drops_invalid_ohlc_geometry_and_non_finite_prices():
    from app.market import normalize_candles

    candles = [
        {"time": 1, "open": 10, "high": 12, "low": 9, "close": 11},
        {"time": 2, "open": 10, "high": 9, "low": 8, "close": 11},
        {"time": 3, "open": 10, "high": float("nan"), "low": 9, "close": 11},
        {"time": 4, "open": 10, "high": 12, "low": 9, "close": -1},
        {"time": 5, "open": 10, "high": 12, "low": 9, "close": 11},
    ]

    normalized = normalize_candles(candles)

    assert [row["time"] for row in normalized] == [1, 5]


def test_normalize_candles_rejects_boolean_timestamp_and_prices():
    from app.market import normalize_candles

    valid = {"time": 100, "open": 10, "high": 12, "low": 9, "close": 11}
    boolean_timestamp = {"time": True, "open": 10, "high": 12, "low": 9, "close": 11}
    boolean_open = {"time": 200, "open": True, "high": 12, "low": 9, "close": 11}
    boolean_close = {"time": 300, "open": 10, "high": 12, "low": 9, "close": False}

    normalized = normalize_candles([valid, boolean_timestamp, boolean_open, boolean_close])

    assert [row["time"] for row in normalized] == [100]


@pytest.mark.parametrize("raw_bid,raw_ask", [(None, "2.0"), ("not-a-price", "2.0"), (True, 2.0), ("2.0", "bad")])
def test_provider_quote_pair_rejects_malformed_fields(raw_bid, raw_ask):
    from app.market import MarketUnavailable, _parse_quote_pair

    with pytest.raises(MarketUnavailable, match="invalid bid/ask"):
        _parse_quote_pair(raw_bid, raw_ask, "test provider")


def test_provider_quote_pair_accepts_valid_numeric_strings():
    from app.market import _parse_quote_pair

    assert _parse_quote_pair("1.25", "1.30", "test provider") == (1.25, 1.30)


@pytest.mark.parametrize("bid,ask", [(1e308, 1e308), (1e308, 1.7e308)])
def test_quote_midpoint_or_spread_rejects_non_finite_arithmetic(bid, ask):
    from app.market import MarketUnavailable, _quote_midpoint_spread

    with pytest.raises(MarketUnavailable, match="midpoint or spread is non-finite"):
        _quote_midpoint_spread(bid, ask, "test provider")


def test_quote_midpoint_and_spread_accept_finite_derived_values():
    import math
    from app.market import _quote_midpoint_spread

    midpoint, spread = _quote_midpoint_spread(1.0, 1e308, "test provider")

    assert math.isfinite(midpoint)
    assert math.isfinite(spread)


def test_calculate_trend_returns_unknown_when_candle_prices_are_invalid():
    from app.market import calculate_trend

    candles = [{"time": 1_700_000_000 + i * 300, "open": "bad",
                "high": 12, "low": 9, "close": 11} for i in range(50)]

    assert calculate_trend(candles, "5m") == "UNKNOWN"


@pytest.mark.parametrize("bad_quote", [
    {"bidPrice": "NaN", "askPrice": "2001"},
    {"bidPrice": "2000", "askPrice": "Infinity"},
])
def test_binance_market_rejects_non_finite_bid_ask(monkeypatch, bad_quote):
    import pytest
    from app import market

    rows = [[i * 300_000, "2000", "2002", "1998", "2001", "10", (i + 1) * 300_000] for i in range(40)]

    def fake_http_json(url):
        if "klines" in url:
            return rows
        return bad_quote

    monkeypatch.setattr(market, "_http_json", fake_http_json)
    with pytest.raises(market.MarketUnavailable, match="All Binance BTC data hosts failed"):
        market.binance_market("5m", limit=45)


def test_btc_quote_uses_exness_primary_even_when_legacy_provider_is_set(monkeypatch):
    from app import market

    monkeypatch.delenv("MARKET_DATA_PROVIDER_BTCUSD", raising=False)
    monkeypatch.setenv("MARKET_DATA_PROVIDER", "exness")
    monkeypatch.setenv("BTC_MARKET_DATA_PROVIDER", "exness")
    monkeypatch.setattr("app.exness.exness_quote", lambda symbol: {
        "symbol": symbol, "provider": "Exness Trader API", "status": "LIVE",
        "price": 74500.0, "bid": 74499.0, "ask": 74501.0, "spread": 2.0,
        "updated_at": market.datetime.now(market.timezone.utc).isoformat(),
    })
    monkeypatch.setattr(market, "binance_quote", lambda symbol: {
        "symbol": symbol, "provider": "Binance public spot API · book ticker",
        "status": "LIVE", "price": 74500.0, "bid": 74499.0, "ask": 74501.0,
        "spread": 2.0, "updated_at": market.datetime.now(market.timezone.utc).isoformat(),
    })

    quote = market.fetch_live_quote("BTCUSD")

    assert quote["provider"] == "Exness Trader API"
    assert quote["status"] == "LIVE"


@pytest.mark.parametrize("bad_price", ["NaN", "Infinity"])
def test_oanda_quote_rejects_non_finite_bid_ask(monkeypatch, bad_price):
    from app import market

    monkeypatch.setenv("OANDA_API_TOKEN", "test-token")
    monkeypatch.setenv("OANDA_ACCOUNT_ID", "test-account")
    monkeypatch.setenv("OANDA_ENVIRONMENT", "practice")

    def fake_oanda_json(path, params=None):
        if path.endswith("/instruments"):
            return {"instruments": [{"name": "XAU_USD"}]}
        return {"prices": [{
            "bids": [{"price": bad_price}],
            "asks": [{"price": "2001"}],
            "time": "2026-11-03T12:00:00Z",
        }]}

    monkeypatch.setattr(market, "_oanda_json", fake_oanda_json)
    with pytest.raises(market.MarketUnavailable, match="invalid bid/ask"):
        market._oanda_quote("XAUUSD")


@pytest.mark.parametrize("bad_component", [
    {"o": "NaN", "h": "2002", "l": "1998", "c": "2001"},
    {"o": "2000", "h": "1999", "l": "1998", "c": "2001"},
    {"o": "2000", "h": "2002", "l": "-1", "c": "2001"},
])
def test_oanda_historical_candle_rejects_invalid_ohlc(bad_component):
    from app.market import _validated_oanda_candle

    row = {"time": "2026-11-03T12:00:00Z", "mid": bad_component, "volume": 12}
    with pytest.raises(ValueError):
        _validated_oanda_candle(row)


def test_oanda_historical_candle_rejects_timezone_naive_timestamp():
    from app.market import _validated_oanda_candle

    row = {
        "time": "2026-11-03T12:00:00",
        "mid": {"o": "2000", "h": "2002", "l": "1998", "c": "2001"},
        "volume": 12,
    }
    with pytest.raises(ValueError, match="timezone"):
        _validated_oanda_candle(row)


def test_binance_market_requires_distinct_valid_historical_candles(monkeypatch):
    from app import market

    stamp_ms = 1_700_000_000_000
    duplicate_rows = [
        [stamp_ms, "2000", "2002", "1998", "2001", "10", stamp_ms + 299_999]
        for _ in range(40)
    ]

    def fake_http_json(url):
        if "klines" in url:
            return duplicate_rows
        return {"bidPrice": "2000", "askPrice": "2001"}

    monkeypatch.setattr(market, "_http_json", fake_http_json)
    with pytest.raises(market.MarketUnavailable, match="40 distinct valid BTCUSDT candles"):
        market.binance_market("5m", limit=45)


@pytest.mark.parametrize("bad_row", [
    [1_700_000_000_000, "NaN", "2002", "1998", "2001", "10", 1_700_000_299_999],
    [1_700_000_000_000, "2000", "1999", "1998", "2001", "10", 1_700_000_299_999],
    [1_700_000_000_000, "2000", "2002", "1998", "2001", "-1", 1_700_000_299_999],
])
def test_binance_market_rejects_invalid_historical_candle_values(monkeypatch, bad_row):
    from app import market

    rows = [bad_row] * 40

    def fake_http_json(url):
        if "klines" in url:
            return rows
        return {"bidPrice": "2000", "askPrice": "2001"}

    monkeypatch.setattr(market, "_http_json", fake_http_json)
    with pytest.raises(market.MarketUnavailable, match="40 distinct valid BTCUSDT candles"):
        market.binance_market("5m", limit=45)


@pytest.mark.parametrize("bad_volume", [float("nan"), float("inf"), -1, True, "NaN"])
def test_normalize_candles_rejects_invalid_volume(bad_volume):
    from app.market import normalize_candles

    candle = {
        "time": 1_700_000_000,
        "open": 2000,
        "high": 2002,
        "low": 1998,
        "close": 2001,
        "volume": bad_volume,
    }

    assert normalize_candles([candle]) == []


def test_normalize_candles_preserves_finite_nonnegative_volume():
    from app.market import normalize_candles

    candle = {
        "time": 1_700_000_000,
        "open": 2000,
        "high": 2002,
        "low": 1998,
        "close": 2001,
        "volume": 12.5,
    }

    normalized = normalize_candles([candle])

    assert len(normalized) == 1
    assert normalized[0]["volume"] == 12.5


@pytest.mark.parametrize("bad_quote", [
    {"bid": "NaN", "ask": "2001"},
    {"bid": "2000", "ask": "Infinity"},
])
def test_oanda_market_rejects_non_finite_bid_ask(monkeypatch, bad_quote):
    from datetime import datetime, timedelta, timezone
    from app import market

    monkeypatch.setenv("OANDA_API_TOKEN", "test-token")
    monkeypatch.setenv("OANDA_ACCOUNT_ID", "test-account")
    monkeypatch.setenv("OANDA_ENVIRONMENT", "practice")
    quote_stamp = datetime.now(timezone.utc).isoformat()
    candle_start = datetime.now(timezone.utc) - timedelta(minutes=15 * 40)
    candle_rows = [{
        "time": (candle_start + timedelta(minutes=15 * i)).isoformat(),
        "mid": {"o": "2000", "h": "2002", "l": "1998", "c": "2001"},
        "volume": 12,
        "complete": True,
    } for i in range(40)]

    def fake_oanda_json(path, params=None):
        if path.endswith("/instruments"):
            return {"instruments": [{"name": "XAU_USD"}]}
        if path.endswith("/candles"):
            return {"candles": candle_rows}
        return {"prices": [{
            "bids": [{"price": bad_quote["bid"]}],
            "asks": [{"price": bad_quote["ask"]}],
            "time": quote_stamp,
        }]}

    monkeypatch.setattr(market, "_oanda_json", fake_oanda_json)
    with pytest.raises(market.MarketUnavailable, match="invalid bid/ask"):
        market._oanda_market("XAUUSD", "15m", limit=45)


def test_aggregate_45m_candles_requires_three_real_aligned_15m_bars():
    from app.market import aggregate_45m_candles

    first_bucket = (1_700_000_000 // 2700) * 2700
    source = [
        {
            "time": first_bucket + index * 900,
            "open": 100.0 + index, "high": 103.0 + index,
            "low": 99.0 + index, "close": 101.0 + index,
            "volume": 10, "closed": True,
        }
        for index in range(6)
    ]

    result = aggregate_45m_candles(source, now_ts=first_bucket + 5400)

    assert len(result) == 2
    assert result[0] == {
        "time": first_bucket, "open": 100.0, "high": 105.0,
        "low": 99.0, "close": 103.0, "volume": 30.0, "closed": True,
    }
    assert result[1]["time"] == first_bucket + 2700
    assert result[1]["volume"] == 30.0
    assert result[1]["closed"] is True


def test_aggregate_45m_candles_omits_incomplete_groups_with_missing_source_bars():
    from app.market import aggregate_45m_candles

    first_bucket = (1_700_000_000 // 2700) * 2700
    source = [
        {
            "time": first_bucket + index * 900,
            "open": 100.0, "high": 102.0, "low": 99.0,
            "close": 101.0, "volume": 1, "closed": True,
        }
        for index in range(6) if index != 1
    ]

    result = aggregate_45m_candles(source, now_ts=first_bucket + 5400)

    assert len(result) == 1
    assert result[0]["time"] == first_bucket + 2700

def test_mt5_market_rejects_future_historical_candles(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from app import market

    future_start = int((datetime.now(timezone.utc) + timedelta(days=30)).timestamp())

    class FakeMT5:
        TIMEFRAME_M1 = 1
        TIMEFRAME_M5 = 5
        TIMEFRAME_M15 = 15
        TIMEFRAME_M30 = 30
        TIMEFRAME_H1 = 60
        TIMEFRAME_H2 = 120
        TIMEFRAME_H4 = 240
        TIMEFRAME_D1 = 1440
        TIMEFRAME_W1 = 10080
        TIMEFRAME_MN1 = 43200

        def copy_rates_from_pos(self, symbol, timeframe, start, count):
            return [
                {"time": future_start + i * 300, "open": 2000.0, "high": 2002.0,
                 "low": 1998.0, "close": 2001.0, "tick_volume": 10}
                for i in range(40)
            ]

        def shutdown(self):
            pass

    monkeypatch.setattr(market, "_mt5", lambda: FakeMT5())
    monkeypatch.setattr(market, "_mt5_symbol", lambda mt5, symbol: symbol)
    with pytest.raises(market.MarketUnavailable, match="fewer than 40 distinct valid"):
        market._mt5_market_locked("XAUUSD", "5m")


@pytest.mark.parametrize("bad_tick_time", [float("nan"), float("inf"), float("-inf"), True, None, "invalid"])
def test_mt5_market_rejects_non_finite_tick_timestamp(monkeypatch, bad_tick_time):
    from app import market

    class FakeMT5:
        TIMEFRAME_M1 = 1
        TIMEFRAME_M5 = 5
        TIMEFRAME_M15 = 15
        TIMEFRAME_M30 = 30
        TIMEFRAME_H1 = 60
        TIMEFRAME_H2 = 120
        TIMEFRAME_H4 = 240
        TIMEFRAME_D1 = 1440
        TIMEFRAME_W1 = 10080
        TIMEFRAME_MN1 = 43200

        def copy_rates_from_pos(self, symbol, timeframe, start, count):
            return [
                {"time": 1_700_000_000 + i * 300, "open": 2000.0, "high": 2002.0,
                 "low": 1998.0, "close": 2001.0, "tick_volume": 10}
                for i in range(40)
            ]

        def symbol_info_tick(self, symbol):
            return type("Tick", (), {"time": bad_tick_time, "bid": 2000.0, "ask": 2001.0})()

        def symbol_info(self, symbol):
            return type("Info", (), {"digits": 2})()

        def shutdown(self):
            pass

    monkeypatch.setattr(market, "_mt5", lambda: FakeMT5())
    monkeypatch.setattr(market, "_mt5_symbol", lambda mt5, symbol: symbol)
    with pytest.raises(market.MarketUnavailable, match="invalid tick timestamp"):
        market._mt5_market_locked("XAUUSD", "5m")


@pytest.mark.parametrize("bid,ask", [(1e308, 1e308)])
def test_mt5_quote_rejects_non_finite_midpoint_or_spread(monkeypatch, bid, ask):
    from datetime import datetime, timezone
    from app import market

    class FakeMT5:
        def symbol_info_tick(self, symbol):
            return type("Tick", (), {"time": datetime.now(timezone.utc).timestamp(),
                                     "bid": bid, "ask": ask})()

        def symbol_info(self, symbol):
            return type("Info", (), {"digits": 2})()

        def shutdown(self):
            pass

    monkeypatch.setattr(market, "_mt5", lambda: FakeMT5())
    monkeypatch.setattr(market, "_mt5_symbol", lambda mt5, symbol: symbol)
    with pytest.raises(market.MarketUnavailable, match="non-finite"):
        market.mt5_quote("XAUUSD")


@pytest.mark.parametrize("bad_tick_time", [float("nan"), float("inf"), float("-inf")])
def test_mt5_quote_rejects_non_finite_tick_timestamp(monkeypatch, bad_tick_time):
    from app import market

    class FakeMT5:
        def symbol_info_tick(self, symbol):
            return type("Tick", (), {"time": bad_tick_time, "bid": 2000.0, "ask": 2001.0})()

        def symbol_info(self, symbol):
            return type("Info", (), {"digits": 2})()

        def shutdown(self):
            pass

    monkeypatch.setattr(market, "_mt5", lambda: FakeMT5())
    monkeypatch.setattr(market, "_mt5_symbol", lambda mt5, symbol: symbol)
    with pytest.raises(market.MarketUnavailable, match="invalid tick timestamp"):
        market.mt5_quote("XAUUSD")


@pytest.mark.parametrize(("bid", "ask"), [(True, 2001.0), (2000.0, "bad"), ("NaN", 2001.0), (2001.0, 2000.0)])
def test_mt5_quote_rejects_malformed_bid_ask(monkeypatch, bid, ask):
    from datetime import datetime, timezone
    from app import market

    class FakeMT5:
        def symbol_info_tick(self, symbol):
            return type("Tick", (), {"time": datetime.now(timezone.utc).timestamp(), "bid": bid, "ask": ask})()
        def symbol_info(self, symbol):
            return type("Info", (), {"digits": 2})()
        def shutdown(self):
            pass

    monkeypatch.setattr(market, "_mt5", lambda: FakeMT5())
    monkeypatch.setattr(market, "_mt5_symbol", lambda mt5, symbol: symbol)
    with pytest.raises(market.MarketUnavailable, match="invalid bid/ask"):
        market.mt5_quote("XAUUSD")


@pytest.mark.parametrize("bad_timestamp", [
    None,
    1234567890,
    "",
    "not-an-iso-timestamp",
    "2026-11-03T12:00:00",
    "2026-11-03T12:00:00+99:99",
])
def test_oanda_live_quote_rejects_malformed_timestamp(monkeypatch, bad_timestamp):
    from app import market

    monkeypatch.setenv("OANDA_API_TOKEN", "test-token")
    monkeypatch.setenv("OANDA_ACCOUNT_ID", "test-account")
    monkeypatch.setenv("OANDA_ENVIRONMENT", "practice")

    def fake_oanda_json(path, params=None):
        if path.endswith("/instruments"):
            return {"instruments": [{"name": "XAU_USD"}]}
        return {"prices": [{
            "bids": [{"price": "2000"}],
            "asks": [{"price": "2001"}],
            "time": bad_timestamp,
        }]}

    monkeypatch.setattr(market, "_oanda_json", fake_oanda_json)
    with pytest.raises(market.MarketUnavailable, match="invalid quote timestamp"):
        market._oanda_quote("XAUUSD")


@pytest.mark.parametrize("bad_timestamp", [
    None,
    1234567890,
    "",
    "not-an-iso-timestamp",
    "2026-11-03T12:00:00",
    "2026-11-03T12:00:00+99:99",
])
def test_oanda_quote_age_rejects_malformed_or_timezone_naive_timestamp(bad_timestamp):
    from app.market import MarketUnavailable, _oanda_quote_age

    with pytest.raises(MarketUnavailable, match="invalid quote timestamp"):
        _oanda_quote_age(bad_timestamp)


def test_oanda_quote_age_accepts_timezone_aware_fresh_timestamp():
    from datetime import datetime, timezone
    from app.market import _oanda_quote_age

    timestamp = datetime.now(timezone.utc).isoformat()
    assert -30 <= _oanda_quote_age(timestamp) <= 180


@pytest.mark.parametrize("offset_seconds", [181, -31])
def test_oanda_quote_age_rejects_stale_or_future_timestamp(offset_seconds):
    from datetime import datetime, timedelta, timezone
    from app.market import MarketUnavailable, _oanda_quote_age

    timestamp = (datetime.now(timezone.utc) - timedelta(seconds=offset_seconds)).isoformat()
    with pytest.raises(MarketUnavailable, match="stale"):
        _oanda_quote_age(timestamp)



@pytest.mark.parametrize("bad_rate", [
    {"time": True, "open": 2000, "high": 2002, "low": 1998, "close": 2001, "tick_volume": 10},
    {"time": 1_700_000_000, "open": 2000, "high": float("nan"), "low": 1998, "close": 2001, "tick_volume": 10},
    {"time": 1_700_000_000, "open": 2000, "high": 1999, "low": 1998, "close": 2001, "tick_volume": 10},
    {"time": 1_700_000_000, "open": 2000, "high": 2002, "low": 1998, "close": 2001, "tick_volume": float("inf")},
    {"time": 1_700_000_000, "open": 2000, "high": 2002, "low": 1998, "close": 2001, "tick_volume": -1},
])
def test_mt5_historical_candle_rejects_invalid_timestamp_ohlc_or_volume(bad_rate):
    from app.market import _validated_mt5_candle

    with pytest.raises((ValueError, TypeError, KeyError)):
        _validated_mt5_candle(bad_rate)


def test_mt5_historical_candle_preserves_valid_rate_fields():
    from app.market import _validated_mt5_candle

    rate = {
        "time": 1_700_000_000, "open": 2000, "high": 2002,
        "low": 1998, "close": 2001, "tick_volume": 12,
    }

    assert _validated_mt5_candle(rate) == {
        "time": 1_700_000_000, "open": 2000.0, "high": 2002.0,
        "low": 1998.0, "close": 2001.0, "volume": 12,
    }


@pytest.mark.parametrize("volume", [12, 12.5, "12.5"])
def test_normalize_candles_returns_volume_as_numeric_float(volume):
    from app.market import normalize_candles

    candle = {"time": 1_700_000_000, "open": 2000, "high": 2002,
              "low": 1998, "close": 2001, "volume": volume}
    normalized = normalize_candles([candle])

    assert len(normalized) == 1
    assert normalized[0]["volume"] == float(volume)
    assert isinstance(normalized[0]["volume"], float)


def test_normalize_candles_rejects_negative_timestamp():
    from app.market import normalize_candles

    candle = {"time": -1, "open": 2000, "high": 2002,
              "low": 1998, "close": 2001, "volume": 12}

    assert normalize_candles([candle]) == []


@pytest.mark.parametrize("bad_volume", [float("nan"), float("inf"), -1, True, 2.5, "NaN"])
def test_oanda_historical_candle_rejects_invalid_volume(bad_volume):
    from app.market import _validated_oanda_candle

    row = {
        "time": "2026-11-03T12:00:00Z",
        "mid": {"o": "2000", "h": "2002", "l": "1998", "c": "2001"},
        "volume": bad_volume,
    }

    with pytest.raises(ValueError, match="volume"):
        _validated_oanda_candle(row)


def test_oanda_historical_candle_accepts_integer_volume():
    from app.market import _validated_oanda_candle

    row = {
        "time": "2026-11-03T12:00:00Z",
        "mid": {"o": "2000", "h": "2002", "l": "1998", "c": "2001"},
        "volume": "12",
    }

    assert _validated_oanda_candle(row)["volume"] == 12


@pytest.mark.parametrize("bad_timestamp", [
    True,
    1_700_000_000_000.5,
    float("nan"),
    float("inf"),
    "1700000000000",
])
def test_binance_market_rejects_invalid_candle_timestamps(monkeypatch, bad_timestamp):
    from app import market

    stamp_ms = 1_700_000_000_000
    rows = [
        [bad_timestamp, "2000", "2002", "1998", "2001", "10", stamp_ms + 299_999]
        for _ in range(40)
    ]

    def fake_http_json(url):
        if "klines" in url:
            return rows
        return {"bidPrice": "2000", "askPrice": "2001"}

    monkeypatch.setattr(market, "_http_json", fake_http_json)
    with pytest.raises(market.MarketUnavailable, match="40 distinct valid BTCUSDT candles"):
        market.binance_market("5m", limit=45)


@pytest.mark.parametrize("bad_close_timestamp", [
    False,
    1_700_000_299_999.5,
    float("nan"),
    "1700000299999",
])
def test_binance_market_rejects_invalid_candle_close_timestamp(monkeypatch, bad_close_timestamp):
    from app import market

    stamp_ms = 1_700_000_000_000
    rows = [
        [stamp_ms + i * 300_000, "2000", "2002", "1998", "2001", "10", bad_close_timestamp]
        for i in range(40)
    ]

    def fake_http_json(url):
        if "klines" in url:
            return rows
        return {"bidPrice": "2000", "askPrice": "2001"}

    monkeypatch.setattr(market, "_http_json", fake_http_json)
    with pytest.raises(market.MarketUnavailable, match="40 distinct valid BTCUSDT candles"):
        market.binance_market("5m", limit=45)


def test_binance_market_rejects_future_opening_candle_timestamps(monkeypatch):
    from app import market

    future_stamp_ms = 9_999_999_999_000
    rows = [
        [future_stamp_ms + i * 300_000, "2000", "2002", "1998", "2001", "10",
         future_stamp_ms + i * 300_000 + 299_999]
        for i in range(40)
    ]

    def fake_http_json(url):
        if "klines" in url:
            return rows
        return {"bidPrice": "2000", "askPrice": "2001"}

    monkeypatch.setattr(market, "_http_json", fake_http_json)
    with pytest.raises(market.MarketUnavailable, match="40 distinct valid BTCUSDT candles"):
        market.binance_market("5m", limit=45)


def test_oanda_market_rejects_future_candle_timestamps(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from app import market

    future = datetime.now(timezone.utc) + timedelta(days=30)
    candle_rows = [{
        "time": (future + timedelta(minutes=15 * i)).isoformat(),
        "mid": {"o": "2000", "h": "2002", "l": "1998", "c": "2001"},
        "volume": 12,
        "complete": True,
    } for i in range(40)]
    stamp = datetime.now(timezone.utc).isoformat()

    monkeypatch.setenv("OANDA_API_TOKEN", "test-token")
    monkeypatch.setenv("OANDA_ACCOUNT_ID", "test-account")
    monkeypatch.setenv("OANDA_ENVIRONMENT", "practice")

    def fake_oanda_json(path, params=None):
        if path.endswith("/instruments"):
            return {"instruments": [{"name": "XAU_USD"}]}
        if path.endswith("/candles"):
            return {"candles": candle_rows}
        return {"prices": [{
            "bids": [{"price": "2000"}],
            "asks": [{"price": "2001"}],
            "time": stamp,
        }]}

    monkeypatch.setattr(market, "_oanda_json", fake_oanda_json)
    with pytest.raises(market.MarketUnavailable, match="at least 40 are required"):
        market._oanda_market("XAUUSD", "15m", limit=45)



def test_oanda_standalone_quote_normalizes_offset_timestamp_to_utc(monkeypatch):
    from datetime import datetime, timezone, timedelta
    from app import market

    monkeypatch.setenv("OANDA_API_TOKEN", "test-token")
    monkeypatch.setenv("OANDA_ACCOUNT_ID", "test-account")
    monkeypatch.setenv("OANDA_ENVIRONMENT", "practice")
    offset = timezone(timedelta(hours=5, minutes=30))
    stamp = datetime.now(offset).isoformat()

    def fake_oanda_json(path, params=None):
        if path.endswith("/instruments"):
            return {"instruments": [{"name": "XAU_USD"}]}
        return {"prices": [{
            "bids": [{"price": "2000"}],
            "asks": [{"price": "2001"}],
            "time": stamp,
        }]}

    monkeypatch.setattr(market, "_oanda_json", fake_oanda_json)
    quote = market._oanda_quote("XAUUSD")

    assert quote["updated_at"].endswith("+00:00")
    assert datetime.fromisoformat(quote["updated_at"]).utcoffset() == timedelta(0)
    assert datetime.fromisoformat(quote["updated_at"]).astimezone(timezone.utc).timestamp() == pytest.approx(
        datetime.fromisoformat(stamp).astimezone(timezone.utc).timestamp()
    )


@pytest.mark.parametrize("field", ["open", "high", "low", "close"])
def test_mt5_candle_rejects_boolean_ohlc(field):
    from app.market import _validated_mt5_candle

    rate = {
        "time": 1_700_000_000, "open": 2000, "high": 2002,
        "low": 1998, "close": 2001, "tick_volume": 12,
    }
    rate[field] = True
    with pytest.raises(ValueError, match="boolean"):
        _validated_mt5_candle(rate)


@pytest.mark.parametrize("field", ["o", "h", "l", "c"])
def test_oanda_candle_rejects_boolean_ohlc(field):
    from app.market import _validated_oanda_candle

    row = {
        "time": "2026-11-03T12:00:00Z",
        "mid": {"o": "2000", "h": "2002", "l": "1998", "c": "2001"},
        "volume": 12,
    }
    row["mid"][field] = True
    with pytest.raises(ValueError, match="boolean"):
        _validated_oanda_candle(row)


@pytest.mark.parametrize("index", [1, 2, 3, 4, 5])
def test_binance_market_rejects_boolean_ohlcv_fields(monkeypatch, index):
    from app import market

    rows = []
    stamp = 1_700_000_000_000
    for i in range(40):
        row = [stamp + i * 300_000, "2000", "2002", "1998", "2001", "10", stamp + i * 300_000 + 299_999]
        row[index] = True
        rows.append(row)

    def fake_http_json(url):
        if "klines" in url:
            return rows
        return {"bidPrice": "2000", "askPrice": "2001"}

    monkeypatch.setattr(market, "_http_json", fake_http_json)
    with pytest.raises(market.MarketUnavailable, match="40 distinct valid BTCUSDT candles"):
        market.binance_market("5m", limit=45)


def test_candle_continuity_preserves_real_fx_bars_across_provider_gaps():
    from app.market import validate_candle_continuity
    candles = [
        {"time": 1_800_000_000, "open": 100, "high": 102, "low": 99, "close": 101},
        {"time": 1_800_000_600, "open": 101, "high": 103, "low": 100, "close": 102},
    ]
    # No flat candles are synthesized for provider intervals with no trades.
    validate_candle_continuity(candles, "5m", "XAUUSD")


def test_candle_continuity_allows_fx_weekend_closure():
    from app.market import validate_candle_continuity
    # Friday 20:55 UTC to Sunday 21:00 UTC: a legitimate FX market closure.
    friday = 1_800_000_000
    sunday = friday + 48 * 60 * 60
    candles = [
        {"time": friday, "open": 100, "high": 102, "low": 99, "close": 101},
        {"time": sunday, "open": 101, "high": 103, "low": 100, "close": 102},
    ]
    validate_candle_continuity(candles, "5m", "XAUUSD")


def test_candle_continuity_requires_continuous_crypto_bars_even_for_long_gap():
    from app.market import MarketUnavailable, validate_candle_continuity
    candles = [
        {"time": 1_800_000_000, "open": 100, "high": 102, "low": 99, "close": 101},
        {"time": 1_800_000_000 + 3600, "open": 101, "high": 103, "low": 100, "close": 102},
    ]
    with pytest.raises(MarketUnavailable, match="Missing 5m candle interval"):
        validate_candle_continuity(candles, "5m", "BTCUSD")


def test_candle_continuity_accepts_regular_sequence():
    from app.market import validate_candle_continuity
    candles = [
        {"time": 1_800_000_000 + i * 300, "open": 100, "high": 102, "low": 99, "close": 101}
        for i in range(4)
    ]
    validate_candle_continuity(candles, "5m", "XAUUSD")



@pytest.mark.parametrize(("previous_close", "high", "low", "expected"), [
    (100.0, 105.0, 103.0, 5.0),  # upward gap: high - prior close dominates
    (100.0, 98.0, 95.0, 5.0),    # downward gap: prior close - low dominates
    (100.0, 102.0, 98.0, 4.0),   # no gap: high - low dominates
])
def test_average_true_range_includes_previous_close_gaps(previous_close, high, low, expected):
    from app.market import _average_true_range

    bars = [
        {"time": 1_700_000_000, "open": previous_close, "high": previous_close,
         "low": previous_close, "close": previous_close},
        {"time": 1_700_000_300, "open": high, "high": high, "low": low, "close": low},
    ]

    assert _average_true_range(bars, period=1) == pytest.approx(expected)


def test_average_true_range_averages_latest_period_true_ranges_only():
    from app.market import _average_true_range

    bars = [
        {"time": 1_700_000_000 + i * 300, "open": 100.0, "high": 101.0,
         "low": 99.0, "close": 100.0}
        for i in range(4)
    ]
    # Each of the latest three TRs is 2.0; an older large bar is excluded.
    bars[1]["high"] = 110.0
    bars[1]["close"] = 100.0
    assert _average_true_range(bars, period=2) == pytest.approx(2.0)


def test_average_true_range_requires_period_plus_one_bars():
    from app.market import _average_true_range

    bars = [{"time": 1_700_000_000, "open": 100.0, "high": 101.0,
             "low": 99.0, "close": 100.0}]
    with pytest.raises(ValueError, match=r"period \+ 1"):
        _average_true_range(bars, period=1)



def test_confirmed_swing_structure_detects_bos_only_after_pivot_confirmation():
    from app.market import _confirmed_swing_structure

    highs = [8, 9, 10, 9, 8, 9, 11]
    closes = [7.5, 8.5, 9.5, 8.5, 8.0, 9.0, 10.5]
    bars = [
        {"time": i, "open": close - 0.1, "high": high,
         "low": close - 0.5, "close": close}
        for i, (high, close) in enumerate(zip(highs, closes))
    ]

    structure = _confirmed_swing_structure(bars)

    assert structure["swing_high"] == 10
    assert structure["bullish_bos"] is True
    assert structure["bearish_bos"] is False
    assert structure["bullish_choch"] is False


def test_confirmed_swing_structure_does_not_call_ema_flip_a_choch():
    from app.market import _confirmed_swing_structure

    highs = [8, 9, 10, 9, 8, 9, 9.5]
    closes = [7.5, 8.5, 9.5, 8.5, 8.0, 9.0, 9.2]
    bars = [
        {"time": i, "open": close - 0.1, "high": high,
         "low": close - 0.5, "close": close}
        for i, (high, close) in enumerate(zip(highs, closes))
    ]

    structure = _confirmed_swing_structure(bars)

    assert structure["bullish_bos"] is False
    assert structure["bullish_choch"] is False


@pytest.mark.parametrize(("side", "entry", "stop", "risk", "targets", "expected"), [
    ("BUY", 100, 99, 1, [101, 102, 103, 104], True),
    ("SELL", 100, 101, 1, [99, 98, 97, 96], True),
    ("BUY", 100, 100, 1, [101, 102, 103, 104], False),  # stop at entry
    ("SELL", 100, 99, 1, [99, 98, 97, 96], False),     # stop on wrong side
    ("BUY", 100, 99, 1, [100.5, 102, 103, 104], False), # TP1 below 1R
    ("BUY", 100, 99, 1, [101, 101.9, 103, 104], False), # TP2 below 2R
    ("SELL", 100, 101, 1, [99, 98, 97.1, 96], False),  # TP3 below 3R
    ("BUY", 100, 99, 0, [101, 102, 103, 104], False),
    ("BUY", 100, 99, 1, [101, 102, float("inf"), 104], False),
])
def test_risk_level_validation_checks_stop_direction_and_target_rr(
    side, entry, stop, risk, targets, expected,
):
    from app.market import _validate_risk_levels

    assert _validate_risk_levels(side, entry, stop, risk, targets) is expected


@pytest.mark.parametrize(("risk", "spread", "expected"), [
    (2.0, 1.0, True),    # exactly 2x buffer
    (1.99, 1.0, False),  # insufficient stop/spread buffer
    (4.0, 1.0, True),
    (1.0, 0.0, True),
    (1.0, None, True),   # absent spread is not considered a measured violation
    (1.0, -0.1, False),
    (1.0, float("nan"), False),
    (0.0, 0.1, False),
])
def test_spread_risk_validation_rejects_bad_or_excessive_spread(
    risk, spread, expected,
):
    from app.market import _validate_spread_risk

    assert _validate_spread_risk(risk, spread) is expected


@pytest.mark.parametrize(("price", "expected_status", "expected_distance"), [
    (2000.5, "IN_ZONE", 0.0),
    (2002.0, "NEAR_ZONE", 1.0),
    (2004.0, "DISTANT", 3.0),
])
def test_supply_demand_context_reports_nearest_confirmed_demand_zone(monkeypatch, price, expected_status, expected_distance):
    from app import market

    detected = {
        "demand": [{
            "lower": 1999.0, "upper": 2001.0, "midpoint": 2000.0,
            "pivot_count": 2, "touch_count": 1, "strength_score": 50,
            "last_seen": 1000.0, "last_reaction": 1100.0,
            "zone_status": "ACTIVE", "invalidated": False, "freshness": "TESTED",
        }],
        "supply": [], "evidence_label": "Historical zone-strength ranking; not win probability",
    }
    monkeypatch.setattr(market, "detect_supply_demand_zones", lambda *args, **kwargs: detected)

    context = market._supply_demand_context([], price=price, side="BUY", atr=1.0)

    assert context["side"] == "DEMAND"
    assert context["status"] == expected_status
    assert context["distance_atr"] == expected_distance
    assert context["nearest_zone"]["strength_score"] == 50
    assert "not win probability" in context["evidence_label"]


def test_supply_demand_context_does_not_invent_missing_zone(monkeypatch):
    from app import market

    monkeypatch.setattr(market, "detect_supply_demand_zones", lambda *args, **kwargs: {
        "demand": [], "supply": [], "evidence_label": "Historical zone-strength ranking; not win probability",
    })

    context = market._supply_demand_context([], price=2000.0, side="BUY", atr=1.0)

    assert context["status"] == "NO_CONFIRMED_ZONE"
    assert context["nearest_zone"] is None
    assert context["distance_atr"] is None


@pytest.mark.parametrize(("context", "expected"), [
    ({"status": "IN_ZONE", "nearest_zone": {"strength_score": 40}, "distance_atr": 0.0}, True),
    ({"status": "NEAR_ZONE", "nearest_zone": {"strength_score": 75}, "distance_atr": 1.0}, True),
    ({"status": "NEAR_ZONE", "nearest_zone": {"strength_score": 39}, "distance_atr": 0.5}, False),
    ({"status": "DISTANT", "nearest_zone": {"strength_score": 90}, "distance_atr": 1.1}, False),
    ({"status": "NO_CONFIRMED_ZONE", "nearest_zone": None, "distance_atr": None}, False),
    ({"status": "IN_ZONE", "nearest_zone": {"strength_score": True}, "distance_atr": 0.0}, False),
    ({"status": "IN_ZONE", "nearest_zone": {"strength_score": 50}, "distance_atr": float("nan")}, False),
])
def test_supply_demand_alignment_requires_matching_strong_nearby_zone(context, expected):
    from app.market import _supply_demand_alignment_passes

    assert _supply_demand_alignment_passes(context) is expected


def _signal_candidate_candles():
    """Create completed bars ending in a rejection at the demand/support zone."""
    candles = _candles_with_trend(60, 1_800_000_000, 14_400, rising=True)
    candles[-1].update({"open": 110.1, "high": 111.0, "low": 110.0, "close": 110.9})
    return candles


def _patch_signal_candidate(monkeypatch, zone_context):
    from app import market

    monkeypatch.setattr(market, "_confirmed_swing_structure", lambda bars: {
        "swing_high": bars[-2]["high"],
        "swing_low": bars[-10]["low"],
        "bullish_bos": True,
        "bearish_bos": False,
        "bullish_choch": False,
        "bearish_choch": False,
        "prior_bias": "BULLISH",
    })

    def zone_for_side(bars, *, price, side, atr):
        expected = "DEMAND" if side == "BUY" else "SUPPLY"
        if zone_context.get("side") == expected:
            return zone_context
        return {"side": expected, "status": "NO_CONFIRMED_ZONE", "nearest_zone": None,
                "distance_atr": None, "evidence_label": "test"}

    monkeypatch.setattr(market, "_supply_demand_context", zone_for_side)
    monkeypatch.setattr(market, "_structure_retest_evidence", lambda *args, **kwargs: {
        "confirmed": True, "reason": "test retest accepted",
    })


def test_analyze_blocks_structure_confirmed_buy_when_zone_is_weak(monkeypatch):
    context = {
        "side": "DEMAND", "status": "NEAR_ZONE",
        "nearest_zone": {"lower": 110.0, "upper": 111.0, "strength_score": 39},
        "distance_atr": 0.5, "evidence_label": "Historical zone-strength ranking; not win probability",
    }
    _patch_signal_candidate(monkeypatch, context)

    result = analyze(
        _signal_candidate_candles(), "XAUUSD", "4h", 0.1,
        include_last_completed=True,
    )

    assert result["status"] == "NO SETUP"
    assert result["entry"] is None
    assert "no sufficiently strong matching supply/demand zone" in result["reasons"][0].lower().lower().lower()


def test_analyze_blocks_structure_confirmed_buy_when_zone_is_distant(monkeypatch):
    context = {
        "side": "DEMAND", "status": "DISTANT",
        "nearest_zone": {"lower": 110.0, "upper": 111.0, "strength_score": 85},
        "distance_atr": 1.5, "evidence_label": "Historical zone-strength ranking; not win probability",
    }
    _patch_signal_candidate(monkeypatch, context)

    result = analyze(
        _signal_candidate_candles(), "XAUUSD", "4h", 0.1,
        include_last_completed=True,
    )

    assert result["status"] == "NO SETUP"
    assert result["entry"] is None
    assert "no sufficiently strong matching supply/demand zone" in result["reasons"][0].lower()


def _signal_candidate_sell_candles():
    """Create completed bars ending in a rejection at the supply/resistance zone."""
    candles = _candles_with_trend(60, 1_800_000_000, 14_400, rising=False)
    candles[-1].update({"open": 88.9, "high": 89.4, "low": 88.2, "close": 88.3})
    return candles


def _patch_sell_signal_candidate(monkeypatch, zone_context):
    from app import market

    monkeypatch.setattr(market, "_confirmed_swing_structure", lambda bars: {
        "swing_high": bars[-10]["high"],
        "swing_low": bars[-2]["low"],
        "bullish_bos": False,
        "bearish_bos": True,
        "bullish_choch": False,
        "bearish_choch": False,
        "prior_bias": "BEARISH",
    })
    def zone_for_side(bars, *, price, side, atr):
        expected = "DEMAND" if side == "BUY" else "SUPPLY"
        if zone_context.get("side") == expected:
            return zone_context
        return {"side": expected, "status": "NO_CONFIRMED_ZONE", "nearest_zone": None,
                "distance_atr": None, "evidence_label": "test"}

    monkeypatch.setattr(market, "_supply_demand_context", zone_for_side)
    monkeypatch.setattr(market, "_structure_retest_evidence", lambda *args, **kwargs: {
        "confirmed": True, "reason": "test retest accepted",
    })


def test_breakout_candle_conviction_filters_weak_closes():
    from app.market import _breakout_candle_has_conviction

    assert _breakout_candle_has_conviction({"open": 100.0, "high": 102.0, "low": 99.0, "close": 101.8}, "BUY") is True
    assert _breakout_candle_has_conviction({"open": 101.0, "high": 102.0, "low": 99.0, "close": 99.2}, "SELL") is True
    assert _breakout_candle_has_conviction({"open": 100.0, "high": 102.0, "low": 99.0, "close": 100.5}, "BUY") is False
    assert _breakout_candle_has_conviction({"open": 100.0, "high": 102.0, "low": 99.0, "close": 101.0}, "BUY") is False
    assert _breakout_candle_has_conviction({"open": 100.0, "high": 100.0, "low": 99.0, "close": 100.0}, "BUY") is False


def test_late_displacement_filter_rejects_oversized_candle_and_accepts_normal_range():
    from app.market import _is_late_displacement

    assert _is_late_displacement({"high": 103.0, "low": 100.0}, atr=1.0) is True
    assert _is_late_displacement({"high": 101.5, "low": 100.0}, atr=1.0) is False
    assert _is_late_displacement({"high": 101.0, "low": 100.0}, atr=0.0) is True


def test_analyze_blocks_late_entry_after_oversized_displacement(monkeypatch):
    context = {
        "side": "DEMAND", "status": "NEAR_ZONE",
        "nearest_zone": {"lower": 110.0, "upper": 111.0, "strength_score": 60},
        "distance_atr": 0.5, "evidence_label": "Historical zone-strength ranking; not win probability",
    }
    _patch_signal_candidate(monkeypatch, context)
    candles = _signal_candidate_candles()
    last = candles[-1]
    last["high"] = last["close"] + 2.0
    last["low"] = last["open"] - 2.0

    result = analyze(candles, "XAUUSD", "4h", 0.1, include_last_completed=True)

    assert result["status"] == "NO SETUP"
    assert result["entry"] is None
    assert "Late entry blocked" in result["reasons"][0]


def test_breakout_extension_filter_blocks_entry_far_beyond_confirmed_pivot(monkeypatch):
    from app import market as market_module

    context = {
        "side": "DEMAND", "status": "NEAR_ZONE",
        "nearest_zone": {"lower": 109.5, "upper": 110.5, "strength_score": 60},
        "distance_atr": 0.5, "evidence_label": "Historical zone-strength ranking; not win probability",
    }
    _patch_signal_candidate(monkeypatch, context)
    monkeypatch.setattr(market_module, "_confirmed_swing_structure", lambda bars: {
        "swing_high": bars[-10]["high"], "swing_low": bars[-2]["low"],
        "bullish_bos": True, "bearish_bos": False,
        "bullish_choch": False, "bearish_choch": False, "prior_bias": "BULLISH",
    })
    candles = _signal_candidate_candles()
    candles[-1]["close"] = candles[-10]["high"] + 10.0
    candles[-1]["open"] = candles[-1]["close"] - 0.8
    candles[-1]["high"] = candles[-1]["close"] + 0.1
    candles[-1]["low"] = candles[-1]["open"] - 0.1

    result = analyze(candles, "XAUUSD", "4h", 0.1, include_last_completed=True)

    assert result["status"] == "NO SETUP"
    assert result["entry"] is None
    assert result["candidate_side"] == "BUY"
    assert result["setup_state"] == "WATCHING"
    assert any("reject" in item.lower() or "revisit" in item.lower() for item in result["pending_conditions"])


def test_analyze_allows_structure_confirmed_sell_with_aligned_supply_zone(monkeypatch):
    context = {
        "side": "SUPPLY", "status": "NEAR_ZONE",
        "nearest_zone": {"lower": 88.0, "upper": 89.0, "strength_score": 60},
        "distance_atr": 0.5, "evidence_label": "Historical zone-strength ranking; not win probability",
    }
    _patch_sell_signal_candidate(monkeypatch, context)

    result = analyze(
        _signal_candidate_sell_candles(), "XAUUSD", "4h", 0.1,
        include_last_completed=True,
    )

    assert result["status"] == "SELL"
    assert result["entry"] is not None
    assert result["stop_loss"] > result["entry"]
    assert len(result["take_profits"]) == 4
    assert result["structure_evidence"]["confirmed_swing_high"] is not None
    assert result["structure_evidence"]["bearish_bos"] is True
    assert result["liquidity_sweep_evidence"]["lookback"] == 10
    assert "bullish" in result["liquidity_sweep_evidence"]
    assert any("Primary location" in reason for reason in result["reasons"])


def test_analyze_allows_structure_confirmed_buy_with_aligned_zone(monkeypatch):
    context = {
        "side": "DEMAND", "status": "NEAR_ZONE",
        "nearest_zone": {"lower": 109.5, "upper": 110.5, "strength_score": 60},
        "distance_atr": 0.5, "evidence_label": "Historical zone-strength ranking; not win probability",
    }
    _patch_signal_candidate(monkeypatch, context)

    result = analyze(
        _signal_candidate_candles(), "XAUUSD", "4h", 0.1,
        include_last_completed=True,
    )

    assert result["status"] == "BUY"
    assert result["entry"] is not None
    assert result["stop_loss"] < result["entry"]
    assert len(result["take_profits"]) == 4
    assert any("Primary location" in reason for reason in result["reasons"])


@pytest.mark.parametrize("raw_price,expected", [
    ("1.23456", 5),
    ("150.120", 3),
    ("149.9", 1),
    ("150", 0),
    (1.23456, 5),
    ("1e-5", 2),
    (None, 2),
    (True, 2),
    ("invalid.abc", 2),
])
def test_provider_price_digits_preserves_original_decimal_precision(raw_price, expected):
    from app.market import _provider_price_digits

    assert _provider_price_digits(raw_price) == expected


@pytest.mark.parametrize(("updated_at", "now", "expected_status", "blocked"), [
    ("2026-11-05T12:00:00+00:00", "2026-11-05T12:00:20+00:00", "LIVE", False),
    ("2026-11-05T12:00:00+00:00", "2026-11-05T12:01:01+00:00", "STALE", True),
    ("2026-11-05T12:00:00Z", "2026-11-05T12:00:30Z", "LIVE", False),
    ("2026-11-05T12:00:10Z", "2026-11-05T12:00:00Z", "STALE", True),
    ("not-a-timestamp", "2026-11-05T12:00:20Z", "STALE", True),
    (None, "2026-11-05T12:00:20Z", "STALE", True),
])
def test_live_setup_requires_recent_timestamped_quote(updated_at, now, expected_status, blocked):
    from datetime import datetime
    from app.main import _live_quote_age_seconds, _require_live_spread

    market_data = {"spread": 0.2, "quote_status": "LIVE", "updated_at": updated_at}
    current = datetime.fromisoformat(now.replace("Z", "+00:00"))
    age = _live_quote_age_seconds(market_data, now=current)
    signal = {"status": "BUY", "entry": 2000.0, "stop_loss": 1998.0, "take_profits": [2002.0]}
    # Inject a deterministic clock by testing the age helper separately, then
    # exercise the guard with an age represented relative to the current clock.
    if updated_at and expected_status == "LIVE":
        assert age is not None and age <= 60
    if blocked:
        assert age is None or age > 60
        # A missing/malformed timestamp is fail-closed in the live guard.
        guarded = _require_live_spread(signal, {"spread": 0.2, "quote_status": "LIVE", "updated_at": None})
        assert guarded["status"] == "NO SETUP"
        assert guarded["quote_status"] == "STALE"
        assert "timestamp" in guarded["reasons"][0].lower()
    else:
        assert age is not None and age <= 60


def test_live_quote_guard_blocks_timestamp_older_than_60_seconds(monkeypatch):
    from datetime import datetime, timezone, timedelta
    from app import main

    fixed_now = datetime.now(timezone.utc)
    old_stamp = (fixed_now - timedelta(seconds=61)).isoformat()
    monkeypatch.setattr(main, "_live_quote_age_seconds", lambda market_data, now=None: 61.0)
    signal = {"status": "BUY", "entry": 2000.0, "stop_loss": 1998.0, "take_profits": [2002.0]}
    guarded = main._require_live_spread(signal, {"spread": 0.2, "quote_status": "LIVE", "updated_at": old_stamp})
    assert guarded["status"] == "NO SETUP"
    assert guarded["quote_status"] == "STALE"
    assert "61.0s old" in guarded["reasons"][0]


@pytest.mark.parametrize(("age", "should_block"), [(0.0, False), (60.0, False), (60.1, True), (None, True)])
def test_live_quote_freshness_guard_enforces_age_boundary(monkeypatch, age, should_block):
    from app import main

    monkeypatch.setattr(main, "_live_quote_age_seconds", lambda market_data, now=None: age)
    signal = {"status": "BUY", "entry": 2000.0, "stop_loss": 1998.0, "take_profits": [2002.0]}
    market_data = {"spread": 0.2, "quote_status": "LIVE", "updated_at": "timestamp"}
    guarded = main._require_live_spread(signal, market_data)
    if should_block:
        assert guarded["status"] == "NO SETUP"
        assert guarded["quote_status"] == "STALE"
        assert guarded["entry"] is None
    else:
        assert guarded["status"] == "BUY"


def test_rule_alignment_score_is_weighted_and_independent_of_reason_count():
    from app.market import _rule_alignment_score

    structure = {"bullish_bos": True, "bearish_bos": False,
                 "bullish_choch": False, "bearish_choch": False}
    sweep = {"bullish": False, "bearish": False}
    candle = {"open": 100.0, "high": 102.0, "low": 99.0, "close": 101.8}
    zone = {"status": "NEAR_ZONE", "nearest_zone": {"strength_score": 60}, "distance_atr": 0.5}

    score = _rule_alignment_score("BUY", "4h", "BULLISH", "NOT_REQUIRED", structure, sweep, candle, zone, 2.0, None)

    assert score == 81
    assert isinstance(score, int)
    assert score <= 85


def test_rule_alignment_score_rewards_sweep_and_aligned_higher_timeframe():
    from app.market import _rule_alignment_score

    structure = {"bullish_bos": True, "bearish_bos": False,
                 "bullish_choch": False, "bearish_choch": False}
    candle = {"open": 100.0, "high": 102.0, "low": 99.0, "close": 101.8}
    zone = {"nearest_zone": {"strength_score": 40}, "distance_atr": 0.8}
    base = _rule_alignment_score("BUY", "15m", "BULLISH", "BULLISH", structure,
        {"bullish": False, "bearish": False}, candle, zone, 0.3, 0.1)
    stronger = _rule_alignment_score("BUY", "15m", "BULLISH", "BULLISH", structure,
        {"bullish": True, "bearish": False}, candle, zone, 0.3, 0.1)

    assert stronger > base
    assert stronger <= 85



def test_rule_alignment_score_exposes_weighted_component_breakdown():
    from app.market import _rule_alignment_components, _rule_alignment_score

    structure = {"bullish_bos": True, "bearish_bos": False,
                 "bullish_choch": False, "bearish_choch": False}
    sweep = {"bullish": True, "bearish": False}
    candle = {"open": 100.0, "high": 102.0, "low": 99.0, "close": 101.8}
    zone = {"nearest_zone": {"strength_score": 60}, "distance_atr": 0.5}

    components = _rule_alignment_components(
        "BUY", "4h", "BULLISH", "NOT_REQUIRED", structure, sweep,
        candle, zone, 2.0, 0.1,
    )

    assert components["base"] == 35
    assert components["higher_timeframe"] == 10
    assert components["structure"] == 15
    assert components["candle"] == 10
    assert components["zone_strength"] == 6
    assert components["zone_proximity"] == 5
    assert components["liquidity_sweep"] == 10
    assert components["spread_buffer"] == 10
    assert components["score"] == 85
    assert components["score"] == _rule_alignment_score(
        "BUY", "4h", "BULLISH", "NOT_REQUIRED", structure, sweep,
        candle, zone, 2.0, 0.1,
    )



def test_xauusd_defaults_to_exness_but_allows_explicit_mt5_override(monkeypatch):
    from app import market

    monkeypatch.delenv("MARKET_DATA_PROVIDER_XAUUSD", raising=False)
    assert market._primary_provider("XAUUSD") == "exness"

    monkeypatch.setenv("MARKET_DATA_PROVIDER_XAUUSD", "mt5")
    assert market._primary_provider("XAUUSD") == "mt5"


def test_batch_provider_errors_exposes_offline_independent_quote_tracker():
    from app.main import _batch_provider_errors

    errors = _batch_provider_errors(
        {"1h": "candle request timed out"},
        {"status": "OFFLINE", "detail": "Exness tick handshake rejected (401 AUTH_INVALID_API_KEY)."},
    )

    assert errors == {
        "1h": "candle request timed out",
        "live_quote_tracker": "Exness tick handshake rejected (401 AUTH_INVALID_API_KEY).",
    }


def test_batch_provider_errors_does_not_report_healthy_quote_as_failure():
    from app.main import _batch_provider_errors

    errors = _batch_provider_errors(
        {},
        {"status": "LIVE", "detail": None},
    )

    assert errors == {}


def _retest_test_bars(side):
    if side == "BUY":
        return [
            {"time": 0, "open": 98.8, "high": 99.5, "low": 98.5, "close": 99.0},
            {"time": 1, "open": 99.2, "high": 101.5, "low": 99.1, "close": 101.2},
            {"time": 2, "open": 101.1, "high": 101.8, "low": 100.7, "close": 101.4},
            {"time": 3, "open": 100.2, "high": 101.2, "low": 99.9, "close": 101.0},
        ]
    return [
        {"time": 0, "open": 101.2, "high": 101.5, "low": 100.5, "close": 101.0},
        {"time": 1, "open": 100.8, "high": 100.9, "low": 98.5, "close": 99.0},
        {"time": 2, "open": 99.1, "high": 99.4, "low": 98.2, "close": 98.6},
        {"time": 3, "open": 99.8, "high": 100.1, "low": 98.8, "close": 99.0},
    ]


@pytest.mark.parametrize("side", ["BUY", "SELL"])
def test_structure_retest_requires_a_prior_break_and_directional_rejection(side):
    from app.market import _structure_retest_evidence

    result = _structure_retest_evidence(_retest_test_bars(side), side, level=100.0, atr=1.0)

    assert result["confirmed"] is True
    assert result["breakout_age_bars"] == 2
    assert result["touched_level"] is True
    assert result["rejection_confirmed"] is True


@pytest.mark.parametrize("side", ["BUY", "SELL"])
def test_structure_retest_rejects_deep_penetration_through_the_level(side):
    from app.market import _structure_retest_evidence

    bars = _retest_test_bars(side)
    if side == "BUY":
        bars[-1].update({"open": 100.2, "high": 101.5, "low": 98.0, "close": 101.2})
    else:
        bars[-1].update({"open": 99.8, "high": 102.0, "low": 98.5, "close": 98.8})

    result = _structure_retest_evidence(bars, side, level=100.0, atr=1.0)

    assert result["confirmed"] is False


def test_structure_retest_requires_a_recent_breakout():
    from app.market import _structure_retest_evidence

    bars = _retest_test_bars("BUY")
    # The only upward cross is outside the six-bar confirmation window.
    bars = [
        {"time": i, "open": 99.0, "high": 99.4, "low": 98.8, "close": 99.0}
        for i in range(10)
    ]
    bars[1].update({"open": 99.2, "high": 101.5, "low": 99.1, "close": 101.2})
    bars[2].update({"open": 101.1, "high": 101.8, "low": 100.7, "close": 101.4})
    bars[-1].update({"open": 100.2, "high": 101.2, "low": 99.9, "close": 101.0})

    result = _structure_retest_evidence(bars, "BUY", level=100.0, atr=1.0, lookback=6)

    assert result["confirmed"] is False


def test_analyze_keeps_zone_candidate_watching_until_completed_rejection(monkeypatch):
    from app import market as market_module

    context = {
        "side": "DEMAND", "status": "NEAR_ZONE",
        "nearest_zone": {"lower": 111.0, "upper": 112.0, "strength_score": 60},
        "distance_atr": 0.5, "evidence_label": "Historical zone-strength ranking; not win probability",
    }
    _patch_signal_candidate(monkeypatch, context)
    monkeypatch.setattr(market_module, "_confirmed_swing_structure", lambda bars: {
        "swing_high": bars[-1]["close"] - 0.1,
        "swing_low": bars[-10]["low"],
        "bullish_bos": True, "bearish_bos": False,
        "bullish_choch": False, "bearish_choch": False, "prior_bias": "BULLISH",
    })
    monkeypatch.setattr(market_module, "_structure_retest_evidence", lambda *args, **kwargs: {
        "confirmed": False, "reason": "no completed retest found",
    })
    candles = _signal_candidate_candles()
    candles[-1].update({"open": 113.0, "high": 114.0, "low": 113.0, "close": 113.8})

    result = analyze(
        candles, "XAUUSD", "4h", 0.1,
        include_last_completed=True,
    )

    assert result["status"] == "NO SETUP"
    assert result["setup_state"] == "WATCHING"
    assert result["candidate_side"] == "BUY"
    assert result["entry"] is None
    assert any("zone" in item.lower() or "revisit" in item.lower() for item in result["pending_conditions"])



def test_oanda_instrument_catalog_is_cached_for_account(monkeypatch):
    from app import market

    account = "cache-test-account"
    monkeypatch.setenv("OANDA_ACCOUNT_ID", account)
    monkeypatch.setattr(market, "_oanda_base", lambda: "https://oanda-cache-test.invalid")
    cache_key = ("https://oanda-cache-test.invalid", account)
    market._OANDA_INSTRUMENT_CACHE.pop(cache_key, None)
    calls = []

    def fake_json(path, params=None):
        calls.append(path)
        return {"instruments": [{"name": "EUR_USD"}, {"name": "GBP_USD"}]}

    monkeypatch.setattr(market, "_oanda_json", fake_json)
    try:
        first = market._oanda_available_instruments(account)
        second = market._oanda_available_instruments(account)
        assert first == second == frozenset({"EUR_USD", "GBP_USD"})
        assert len(calls) == 1
    finally:
        market._OANDA_INSTRUMENT_CACHE.pop(cache_key, None)


def test_fresh_tracked_quote_rejects_wrong_provider_and_stale_quote(monkeypatch):
    from datetime import datetime, timezone, timedelta
    from app import market, market_data_manager

    fresh = {
        "symbol": "EURUSD", "status": "LIVE", "provider": "OANDA v20 API · pricing feed",
        "quote_type": "broker_quote", "bid": 1.1, "ask": 1.1002,
        "price": 1.1001, "spread": 0.0002,
        "updated_at": datetime.now(timezone.utc).isoformat(), "digits": 5,
    }
    monkeypatch.setattr(market_data_manager, "get_tracked_quote", lambda symbol: dict(fresh))
    accepted = market._fresh_tracked_quote("EURUSD", "OANDA", {"broker_quote"})
    assert accepted is not None
    assert accepted["price"] == pytest.approx(1.1001)
    assert accepted["spread"] == pytest.approx(0.0002)

    wrong_provider = {**fresh, "provider": "BiQuote REST"}
    monkeypatch.setattr(market_data_manager, "get_tracked_quote", lambda symbol: wrong_provider)
    assert market._fresh_tracked_quote("EURUSD", "OANDA", {"broker_quote"}) is None

    stale = {**fresh, "updated_at": (datetime.now(timezone.utc) - timedelta(seconds=61)).isoformat()}
    monkeypatch.setattr(market_data_manager, "get_tracked_quote", lambda symbol: stale)
    assert market._fresh_tracked_quote("EURUSD", "OANDA", {"broker_quote"}) is None


def test_fetch_market_provider_concurrency_is_globally_bounded(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Lock
    import time
    from app import market

    state_lock = Lock()
    active = 0
    maximum_active = 0

    candles = [
        {"time": 1_800_000_000 + index * 300, "open": 1.1, "high": 1.2, "low": 1.0, "close": 1.1}
        for index in range(45)
    ]

    def fake_fetch(symbol, timeframe, limit):
        nonlocal active, maximum_active
        with state_lock:
            active += 1
            maximum_active = max(maximum_active, active)
        time.sleep(0.02)
        with state_lock:
            active -= 1
        return {"candles": candles}

    monkeypatch.setattr(market, "_fetch_market_unchecked", fake_fetch)
    monkeypatch.setattr(market, "validate_candle_continuity", lambda *args: None)
    with ThreadPoolExecutor(max_workers=12) as executor:
        results = list(executor.map(lambda _: market.fetch_market("EURUSD", "5m"), range(12)))

    assert len(results) == 12
    assert 1 < maximum_active <= market.MARKET_FETCH_MAX_CONCURRENCY



def test_binance_preferred_host_is_cached_after_success(monkeypatch):
    from app import market

    market._BINANCE_HOST_CACHE.pop("btc", None)
    original_monotonic = market.monotonic
    clock = {"value": 100.0}
    monkeypatch.setattr(market, "monotonic", lambda: clock["value"])
    try:
        assert market._binance_base_urls() == market.BINANCE_REST_HOSTS
        preferred = "https://data-api.binance.vision"
        market._remember_binance_host(preferred)
        assert market._binance_base_urls() == (
            preferred, "https://api.binance.com"
        )
        clock["value"] += market.BINANCE_HOST_CACHE_SECONDS + 1
        assert market._binance_base_urls() == market.BINANCE_REST_HOSTS
    finally:
        market._BINANCE_HOST_CACHE.pop("btc", None)
        monkeypatch.setattr(market, "monotonic", original_monotonic)



def test_higher_timeframe_context_cache_reuses_recent_live_candles(monkeypatch):
    from datetime import datetime, timezone
    from app import main

    main._CONTEXT_FRAME_MARKET_CACHE.clear()
    calls = []
    candles = [{
        "time": int(datetime.now(timezone.utc).timestamp()),
        "open": 100, "high": 101, "low": 99, "close": 100,
        "closed": False,
    }]

    def fake_fetch(symbol, timeframe):
        calls.append((symbol, timeframe))
        return {"symbol": symbol, "timeframe": timeframe, "status": "LIVE", "candles": candles}

    monkeypatch.setattr(main, "fetch_market", fake_fetch)
    first = main._fetch_cached_context_market("EURUSD", "4h")
    second = main._fetch_cached_context_market("EURUSD", "4h")

    assert calls == [("EURUSD", "4h")]
    assert first is not second
    assert second["candles"] is candles

def test_higher_timeframe_context_cache_expires_at_forming_bar_close(monkeypatch):
    from datetime import datetime, timezone
    from app import main

    main._CONTEXT_FRAME_MARKET_CACHE.clear()
    now = int(datetime.now(timezone.utc).timestamp())
    expired_bar = [{
        "time": now - 14_401,
        "open": 100, "high": 101, "low": 99, "close": 100,
        "closed": False,
    }]
    calls = []

    def fake_fetch(symbol, timeframe):
        calls.append((symbol, timeframe))
        return {
            "symbol": symbol, "timeframe": timeframe, "status": "LIVE",
            "candles": [{"time": now, "open": 100, "high": 101, "low": 99, "close": 100, "closed": False}],
        }

    monkeypatch.setattr(main, "fetch_market", fake_fetch)
    main._CONTEXT_FRAME_MARKET_CACHE[("EURUSD", "4h")] = (
        main.monotonic(), {"symbol": "EURUSD", "timeframe": "4h", "status": "LIVE", "candles": expired_bar}
    )

    result = main._fetch_cached_context_market("EURUSD", "4h")

    assert calls == [("EURUSD", "4h")]
    assert result["candles"][0]["time"] == now

def test_siftingio_stale_stream_fails_before_rest_history_fetch(monkeypatch):
    from app import market

    def reject_stale_stream(*args, **kwargs):
        raise market.MarketUnavailable("stale websocket candle")

    def unexpected_history_fetch(*args, **kwargs):
        pytest.fail("REST history must not be fetched when the required live stream is stale")

    monkeypatch.setattr(market, "_require_fresh_siftingio_stream_candle", reject_stale_stream)
    monkeypatch.setattr(market, "_siftingio_history_pages", unexpected_history_fetch)

    with pytest.raises(market.MarketUnavailable, match="stale websocket candle"):
        market._siftingio_market("5m", limit=240)

def test_xauusd_provider_inherits_global_oanda_setting(monkeypatch):
    from app.market import _primary_provider

    monkeypatch.setenv("MARKET_DATA_PROVIDER", "oanda")
    monkeypatch.delenv("MARKET_DATA_PROVIDER_XAUUSD", raising=False)

    assert _primary_provider("XAUUSD") == "oanda"


def test_legacy_siftingio_xau_override_falls_back_to_global_provider(monkeypatch):
    from app.market import _primary_provider

    monkeypatch.setenv("MARKET_DATA_PROVIDER", "oanda")
    monkeypatch.setenv("MARKET_DATA_PROVIDER_XAUUSD", "siftingio")

    assert _primary_provider("XAUUSD") == "oanda"

@pytest.mark.parametrize(
    "symbol,bid,ask,quote_type",
    [
        ("XAUUSD", "4100.10", "4100.30", "market_reference"),
        ("USDNGN", "1440.10", "1441.20", "fx_reference"),
    ],
)
def test_biquote_quote_accepts_fresh_timestamped_market_reference(
    monkeypatch, symbol, bid, ask, quote_type
):
    from datetime import datetime, timezone
    from app import market

    now = datetime.now(timezone.utc)
    payload = {
        "symbol": symbol,
        "bid": bid,
        "ask": ask,
        "mid": str((float(bid) + float(ask)) / 2),
        "timestamp": now.isoformat(),
        "lastQuoteAt": now.isoformat(),
        "quoteAgeSeconds": 0,
        "marketState": "open",
        "stale": False,
        "source": "ScoreCM.com",
    }
    requests = []
    monkeypatch.setattr(market, "_http_json", lambda url: requests.append(url) or payload)

    quote = market.biquote_quote(symbol)

    assert requests == [f"https://biquote.io/api/{symbol}"]
    assert quote["status"] == "LIVE"
    assert quote["quote_type"] == quote_type
    assert quote["bid"] == float(bid)
    assert quote["ask"] == float(ask)
    assert quote["price"] == pytest.approx((float(bid) + float(ask)) / 2)
    assert quote["provider_role"] == "MARKET_DATA"


def test_biquote_quote_rejects_source_timestamp_older_than_live_window(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from app import market

    old_stamp = (datetime.now(timezone.utc) - timedelta(seconds=61)).isoformat()
    monkeypatch.setattr(market, "_http_json", lambda url: {
        "symbol": "USDNGN",
        "bid": "1440.10",
        "ask": "1441.20",
        "mid": "1440.65",
        "timestamp": old_stamp,
        "quoteAgeSeconds": 61,
        "marketState": "open",
        "stale": False,
    })

    with pytest.raises(market.MarketUnavailable, match="stale or market-closed"):
        market.biquote_quote("USDNGN")


def test_biquote_quote_rejects_closed_market_even_with_recent_cached_tick(monkeypatch):
    from datetime import datetime, timezone
    from app import market

    stamp = datetime.now(timezone.utc).isoformat()
    monkeypatch.setattr(market, "_http_json", lambda url: {
        "symbol": "USDNGN",
        "bid": "1440.10",
        "ask": "1441.20",
        "mid": "1440.65",
        "timestamp": stamp,
        "quoteAgeSeconds": 0,
        "marketState": "closed",
        "stale": False,
    })

    with pytest.raises(market.MarketUnavailable, match="stale or market-closed"):
        market.biquote_quote("USDNGN")


def test_xauusd_can_explicitly_select_biquote_reference_provider(monkeypatch):
    from app import market

    monkeypatch.setenv("MARKET_DATA_PROVIDER", "oanda")
    monkeypatch.setenv("MARKET_DATA_PROVIDER_XAUUSD", "biquote")

    assert market._primary_provider("XAUUSD") == "biquote"


def test_fetch_live_xauusd_dispatches_to_explicit_biquote_provider(monkeypatch):
    from datetime import datetime, timezone
    from app import market

    monkeypatch.setenv("MARKET_DATA_PROVIDER_XAUUSD", "biquote")
    expected = {
        "symbol": "XAUUSD",
        "provider": "BiQuote REST · XAUUSD market reference",
        "status": "LIVE",
        "price": 4100.2,
        "bid": 4100.1,
        "ask": 4100.3,
        "spread": 0.2,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "quote_type": "market_reference",
    }
    monkeypatch.setattr(market, "biquote_quote", lambda symbol: dict(expected))

    assert market.fetch_live_quote("XAUUSD") == expected


def test_biquote_market_supports_xauusd_with_real_closed_candles(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from app import market

    now = datetime.now(timezone.utc)
    first = now - timedelta(minutes=15 * 45)
    bars = []
    for index in range(45):
        stamp = first + timedelta(minutes=15 * index)
        base = 4100 + index * 0.1
        bars.append({
            "openTime": stamp.isoformat(),
            "open": base,
            "high": base + 0.3,
            "low": base - 0.2,
            "close": base + 0.1,
            "tickVolume": 12,
            "isOpen": False,
        })
    bars.append({
        "openTime": now.isoformat(),
        "open": 4105.0,
        "high": 4105.3,
        "low": 4104.8,
        "close": 4105.1,
        "tickVolume": 1,
        "isOpen": True,
    })
    requests = []
    monkeypatch.setattr(market, "_http_json", lambda url: requests.append(url) or {
        "symbol": "XAUUSD", "interval": "15m", "bars": bars,
    })
    quote_stamp = now.isoformat()
    monkeypatch.setattr(market, "_fresh_tracked_quote", lambda symbol, provider, types: {
        "symbol": symbol,
        "provider": "BiQuote REST · XAUUSD market reference",
        "status": "LIVE",
        "price": 4100.2,
        "bid": 4100.1,
        "ask": 4100.3,
        "spread": 0.2,
        "updated_at": quote_stamp,
        "quote_type": "market_reference",
    })

    result = market.biquote_market("XAUUSD", "15m", limit=45)

    assert requests == ["https://biquote.io/api/XAUUSD/ohlc?interval=15m&limit=45"]
    assert result["symbol"] == "XAUUSD"
    assert result["status"] == "LIVE"
    assert len(result["candles"]) == 45
    assert result["candles"][-1]["close"] == pytest.approx(4104.5)
    assert result["provider_role"] == "MARKET_DATA"


def test_biquote_quote_route_supports_both_repaired_symbols(monkeypatch):
    from datetime import datetime, timezone
    from app import market

    stamp = datetime.now(timezone.utc).isoformat()
    monkeypatch.setattr(market, "biquote_quote", lambda symbol: {
        "symbol": symbol, "provider": "BiQuote REST", "status": "LIVE",
        "price": 1.0, "bid": 0.9, "ask": 1.1, "spread": 0.2,
        "updated_at": stamp,
        "quote_type": "market_reference" if symbol == "XAUUSD" else "fx_reference",
    })
    monkeypatch.setenv("MARKET_DATA_PROVIDER_XAUUSD", "biquote")
    monkeypatch.setenv("MARKET_DATA_PROVIDER_USDNGN", "biquote")

    assert market._quote_from_provider("XAUUSD", "biquote")["quote_type"] == "market_reference"
    assert market._quote_from_provider("USDNGN", "biquote")["quote_type"] == "fx_reference"


def test_biquote_market_dispatch_supports_xauusd_and_usdngn(monkeypatch):
    from app import market

    calls = []
    def fake_biquote_market(symbol, timeframe, limit=240):
        calls.append((symbol, timeframe, limit))
        return {"symbol": symbol, "candles": []}

    monkeypatch.setattr(market, "biquote_market", fake_biquote_market)

    assert market._market_from_provider("XAUUSD", "15m", 90, "biquote")["symbol"] == "XAUUSD"
    assert market._market_from_provider("USDNGN", "15m", 45, "biquote")["symbol"] == "USDNGN"
    assert calls == [("XAUUSD", "15m", 90), ("USDNGN", "15m", 45)]
