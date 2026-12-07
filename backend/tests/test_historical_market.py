from datetime import datetime, timezone

import pytest

from app import historical_market as history
from app.market import MarketUnavailable


def _bars():
    return [
        {"time": 1_750_000_000, "open": 100.0, "high": 102.0, "low": 99.0,
         "close": 101.0, "volume": 10}
    ]


def test_range_validation_rejects_bad_ranges():
    with pytest.raises(MarketUnavailable):
        history._range_check("XAUUSD", "15m", 200, 100)
    with pytest.raises(MarketUnavailable):
        history._range_check("UNKNOWN", "15m", 100, 200)


def test_exness_history_keeps_provider_and_filters_window(monkeypatch):
    monkeypatch.setattr(history, "_provider_for", lambda symbol: "exness")
    monkeypatch.setattr(history, "_exness", lambda *args: _bars())
    result = history.fetch_historical_candles(
        "XAUUSD", "15m", 1_749_999_900, 1_750_001_000,
    )
    assert result["provider"] == "exness"
    assert result["provider_symbol"] == "XAUUSD"
    assert result["count"] == 1
    assert result["candles"][0]["time"] == 1_750_000_000


def test_biquote_date_range_is_explicitly_unsupported(monkeypatch):
    monkeypatch.setattr(history, "_provider_for", lambda symbol: "biquote")
    with pytest.raises(MarketUnavailable, match="date-range history is not supported"):
        history.fetch_historical_candles(
            "USDNGN", "1h", 1_749_999_900, 1_750_001_000,
        )


def test_no_cross_provider_fallback_when_primary_history_fails(monkeypatch):
    monkeypatch.setattr(history, "_provider_for", lambda symbol: "exness")

    def fail(*args, **kwargs):
        raise MarketUnavailable("primary unavailable")

    monkeypatch.setattr(history, "_exness", fail)
    with pytest.raises(MarketUnavailable, match="primary unavailable"):
        history.fetch_historical_candles(
            "BTCUSD", "15m", 1_749_999_900, 1_750_001_000,
        )


