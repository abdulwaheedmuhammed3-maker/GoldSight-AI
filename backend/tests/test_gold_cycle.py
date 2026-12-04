import math

from app.gold_cycle import (
    _band,
    _estimate_cycle_weeks,
    calculate_gold_cycle_index,
)


def _weekly_bars(count: int = 156, *, trend_per_week: float = 2.0):
    bars = []
    start = 1_700_000_000
    for index in range(count):
        center = 2_000.0 + trend_per_week * index - 80.0 * math.cos(2.0 * math.pi * index / 26.0)
        bars.append({
            "time": start + index * 7 * 24 * 60 * 60,
            "open": center - 1.0,
            "high": center + 4.0,
            "low": center - 4.0,
            "close": center,
        })
    return bars


def test_gold_cycle_index_requires_52_completed_weekly_bars():
    result = calculate_gold_cycle_index(_weekly_bars(51))
    assert result["status"] == "INSUFFICIENT_HISTORY"
    assert result["score"] is None
    assert result["research_only"] is True
    assert result["trade_signal"] is False


def test_gold_cycle_index_estimates_six_month_cycle_from_confirmed_troughs():
    bars = _weekly_bars()
    length, pivots, confidence = _estimate_cycle_weeks(bars)
    assert length == 26
    assert len(pivots) >= 4
    assert confidence == "HIGH"


def test_gold_cycle_index_is_bounded_explainable_and_research_only():
    result = calculate_gold_cycle_index(_weekly_bars(), provider="test-fixture")
    assert result["status"] == "READY"
    assert 0 <= result["score"] <= 450
    assert result["scale_min"] == 0
    assert result["scale_max"] == 450
    assert result["symbol"] == "XAUUSD"
    assert result["timeframe"] == "1w"
    assert result["provider"] == "test-fixture"
    assert result["research_only"] is True
    assert result["trade_signal"] is False
    assert result["cycle"]["estimated_length_weeks"] == 26
    assert result["cycle"]["confidence"] == "HIGH"
    assert result["method"]["formula"]
    assert result["components"]["weights"] == {
        "cycle_range": 0.50,
        "momentum": 0.30,
        "cycle_phase": 0.20,
    }


def test_gold_cycle_historical_series_has_no_lookahead():
    bars = _weekly_bars()
    result = calculate_gold_cycle_index(bars)
    point = next(item for item in result["history"] if item["time"] == bars[100]["time"])
    prefix = calculate_gold_cycle_index(bars[:101])
    assert point["score"] == prefix["score"]
    assert point["regime"] == prefix["regime"]
    assert result["history"][-1]["time"] == bars[-1]["time"]


def test_gold_cycle_regime_changes_interpretation_not_signal_permission():
    bull = calculate_gold_cycle_index(_weekly_bars(trend_per_week=2.0))
    bear = calculate_gold_cycle_index(_weekly_bars(trend_per_week=-2.0))
    assert bull["regime"] == "BULL"
    assert bear["regime"] == "BEAR"
    assert bull["trade_signal"] is False
    assert bear["trade_signal"] is False
    assert bull["interpretation"] != bear["interpretation"]


def test_gold_cycle_band_boundaries_match_published_reference_bands():
    assert _band(0) == ("MAXIMUM BOTTOMING", "0–50")
    assert _band(50) == ("MAXIMUM BOTTOMING", "0–50")
    assert _band(51) == ("MINIMUM BOTTOMING", "51–99")
    assert _band(99) == ("MINIMUM BOTTOMING", "51–99")
    assert _band(100) == ("NEUTRAL", "100–349")
    assert _band(349) == ("NEUTRAL", "100–349")
    assert _band(350) == ("MINIMUM TOPPING", "350–400")
    assert _band(400) == ("MINIMUM TOPPING", "350–400")
    assert _band(401) == ("MAXIMUM TOPPING", "401–450")
    assert _band(450) == ("MAXIMUM TOPPING", "401–450")


def test_gold_cycle_rejects_non_xauusd_symbols():
    result = calculate_gold_cycle_index(_weekly_bars(), symbol="BTCUSD")
    assert result["status"] == "UNSUPPORTED_SYMBOL"
    assert result["trade_signal"] is False
