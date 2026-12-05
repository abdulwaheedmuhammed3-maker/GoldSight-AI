from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.multi_asset_cycle import (
    ASSET_PROFILES,
    MIN_HISTORY_WEEKS,
    WEEK_SECONDS,
    calculate_multi_asset_cycle_index,
)


def _weekly_bars(count: int = 160) -> list[dict]:
    now = int(datetime.now(timezone.utc).timestamp())
    first = now - (count + 3) * WEEK_SECONDS
    bars = []
    for index in range(count):
        # A smooth rising series with a 26-week oscillation gives the cycle
        # detector confirmed troughs without inventing missing timestamps.
        close = 2_000.0 + index * 2.0 - 75.0 * __import__("math").cos(
            2.0 * __import__("math").pi * index / 26.0
        )
        bars.append({
            "time": first + index * WEEK_SECONDS,
            "open": close - 1.0,
            "high": close + 5.0,
            "low": close - 5.0,
            "close": close,
            "closed": True,
        })
    return bars


@pytest.mark.parametrize("symbol", list(ASSET_PROFILES))
def test_mci_returns_normalized_research_score_for_supported_instruments(symbol: str) -> None:
    result = calculate_multi_asset_cycle_index(
        _weekly_bars(), symbol=symbol, provider="test weekly history",
    )

    assert result["status"] == "READY"
    assert result["symbol"] == symbol
    assert result["timeframe"] == "1w"
    assert 0 <= result["score"] <= 100
    assert result["research_only"] is True
    assert result["trade_signal"] is False
    assert result["asset_class"] == ASSET_PROFILES[symbol]["asset_class"]
    assert result["history"][-1]["time"] == result["as_of"]


def test_mci_requires_52_completed_weekly_bars() -> None:
    result = calculate_multi_asset_cycle_index(
        _weekly_bars(MIN_HISTORY_WEEKS - 1), symbol="EURUSD",
    )
    assert result["status"] == "INSUFFICIENT_HISTORY"
    assert result["score"] is None
    assert result["history_weeks"] == MIN_HISTORY_WEEKS - 1


def test_mci_excludes_incomplete_weekly_candle() -> None:
    bars = _weekly_bars()
    bars[-1]["closed"] = False
    result = calculate_multi_asset_cycle_index(bars, symbol="EURUSD")
    assert result["history_weeks"] == len(bars) - 1
    assert result["as_of"] == bars[-2]["time"]


def test_mci_keeps_gold_on_the_separate_gci_model() -> None:
    result = calculate_multi_asset_cycle_index(_weekly_bars(), symbol="XAUUSD")
    assert result["status"] == "UNSUPPORTED_SYMBOL"
    assert result["trade_signal"] is False


def test_mci_uses_distinct_crypto_and_fx_profiles() -> None:
    btc = ASSET_PROFILES["BTCUSD"]
    fx = ASSET_PROFILES["EURUSD"]
    assert btc["range_lookback_weeks"] > fx["range_lookback_weeks"]
    assert btc["maximum_cycle_weeks"] > fx["maximum_cycle_weeks"]
    assert btc["weights"] != fx["weights"]


def test_mci_score_is_based_on_current_prefix_without_lookahead() -> None:
    bars = _weekly_bars()
    result = calculate_multi_asset_cycle_index(bars, symbol="GBPUSD")
    assert all(point["time"] <= result["as_of"] for point in result["history"])
    assert result["history"][-1]["score"] == result["score"]
