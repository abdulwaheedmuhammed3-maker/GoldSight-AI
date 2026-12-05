from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app import market


def test_oanda_weekly_history_does_not_require_live_pricing(monkeypatch) -> None:
    now = datetime.now(timezone.utc)
    rows = []
    for index in range(90):
        stamp = now - timedelta(weeks=91 - index)
        rows.append({
            "time": stamp.isoformat().replace("+00:00", "Z"),
            "complete": True,
            "volume": 100,
            "mid": {
                "o": "1.1000", "h": "1.1050",
                "l": "1.0950", "c": "1.1010",
            },
        })
    monkeypatch.setenv("OANDA_API_TOKEN", "test-token")
    monkeypatch.setenv("OANDA_ACCOUNT_ID", "123456")
    monkeypatch.setattr(market, "_oanda_available_instruments", lambda account: frozenset({"EUR_USD"}))
    calls = []

    def fake_oanda_json(path, params=None):
        calls.append((path, params))
        return {"candles": rows}

    monkeypatch.setattr(market, "_oanda_json", fake_oanda_json)
    result = market._oanda_weekly_history("EURUSD", limit=100)

    assert result["status"] == "HISTORY_ONLY"
    assert result["timeframe"] == "1w"
    assert len(result["candles"]) == 90
    assert all(bar["closed"] is True for bar in result["candles"])
    assert len(calls) == 1
    assert "/candles" in calls[0][0]
    assert calls[0][1]["granularity"] == "W"
    assert calls[0][1]["price"] == "M"
    assert "/pricing" not in calls[0][0]


def test_biquote_weekly_history_aggregates_real_daily_bars_without_quote(monkeypatch) -> None:
    now = datetime.now(timezone.utc)
    daily_rows = []
    for index in range(160):
        stamp = now - timedelta(days=161 - index)
        opening = 1500 + index
        daily_rows.append({
            "openTime": stamp.isoformat().replace("+00:00", "Z"),
            "open": opening,
            "high": opening + 10,
            "low": opening - 10,
            "close": opening + 2,
            "tickVolume": 50,
            "isOpen": False,
        })
    monkeypatch.setattr(
        market, "_http_json",
        lambda url: {"symbol": "USDNGN", "bars": daily_rows},
    )
    monkeypatch.setattr(
        market, "biquote_quote",
        lambda symbol: (_ for _ in ()).throw(AssertionError("MCI history must not request a quote")),
    )
    result = market._biquote_weekly_history(limit=100)

    assert result["status"] == "HISTORY_ONLY"
    assert result["provider"].startswith("BiQuote daily OHLC")
    assert result["timeframe"] == "1w"
    assert len(result["candles"]) >= 20
    assert all(bar["closed"] is True for bar in result["candles"])
    assert all(bar["high"] >= bar["close"] >= bar["low"] for bar in result["candles"])


def test_binance_weekly_history_uses_public_klines_without_ticker(monkeypatch) -> None:
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    week_ms = 7 * 24 * 60 * 60 * 1000
    rows = []
    for index in range(90):
        stamp = now_ms - (92 - index) * week_ms
        close_time = stamp + week_ms - 1
        opening = 40000 + index * 100
        rows.append([
            stamp, str(opening), str(opening + 200),
            str(opening - 200), str(opening + 50), "12.5", close_time,
        ])
    monkeypatch.setattr(market, "_binance_base_urls", lambda: ("https://test.binance",))
    calls = []

    def fake_http_json(url):
        calls.append(url)
        assert "/api/v3/klines?" in url
        return rows

    monkeypatch.setattr(market, "_http_json", fake_http_json)
    result = market._binance_weekly_history(limit=100)

    assert result["status"] == "HISTORY_ONLY"
    assert result["provider"].startswith("Binance public spot weekly")
    assert len(result["candles"]) == 90
    assert all(bar["closed"] is True for bar in result["candles"])
    assert len(calls) == 1
    assert "interval=1w" in calls[0]
