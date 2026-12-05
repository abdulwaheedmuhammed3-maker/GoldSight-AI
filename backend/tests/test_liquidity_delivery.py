from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math

import pytest

from app.liquidity_delivery import (
    _confirmed_pivots,
    _liquidity_pools,
    analyze_liquidity_delivery,
)


def _down_bars(count: int, start: float, step: float, seconds: int, now: datetime) -> list[dict]:
    result = []
    for index in range(count):
        base = start - step * index
        # Strong enough cyclical swings to produce confirmed weekly pivots
        # while the overall swing highs and swing lows continue descending.
        wave = math.sin(index * math.pi / 6) * 2.0
        opening = base + 0.05
        close = base - 0.05
        high = max(opening, close) + 0.25 + max(wave, 0.0)
        low = min(opening, close) - 0.25 - max(-wave, 0.0)
        stamp = int((now - timedelta(seconds=seconds * (count - index + 1))).timestamp())
        result.append({
            "time": stamp, "open": opening, "high": high,
            "low": low, "close": close, "closed": True,
        })
    return result


def _candidate_inputs(now: datetime):
    frames = {
        "1M": _down_bars(80, 160.0, 0.75, 2_678_400, now),
        "1w": _down_bars(80, 145.0, 0.55, 604800, now),
        "1d": _down_bars(100, 120.0, 0.14, 86400, now),
        "4h": _down_bars(100, 113.0, 0.11, 14400, now),
        "1h": _down_bars(100, 111.0, 0.085, 3600, now),
        "15m": _down_bars(100, 108.0, 0.06, 900, now),
        "5m": _down_bars(100, 106.0, 0.035, 300, now),
    }
    last = frames["5m"][-1]
    last.update({
        "open": 103.45, "high": 103.75, "low": 102.25, "close": 102.55,
    })
    quote = {
        "status": "LIVE", "price": 103.99, "bid": 103.98,
        "ask": 104.00, "spread": 0.02,
        "updated_at": now.isoformat(), "provider": "TestProvider",
    }
    return frames, quote


def test_confirmed_pivots_never_use_unconfirmed_right_edge():
    bars = [
        {"time": i, "open": value, "high": value, "low": value - 2, "close": value - 1}
        for i, value in enumerate([1, 3, 6, 4, 2, 5, 4])
    ]
    pivots = _confirmed_pivots(bars, left=1, right=2)
    assert pivots["highs"][0]["price"] == 6
    assert all(pivot["time"] <= bars[-3]["time"] for pivot in pivots["highs"])


def test_liquidity_pools_group_equal_lows_and_keep_single_swing_labels():
    bars = []
    lows = [105, 104, 103, 104, 105, 104, 103.02, 104, 105, 103,
            101, 102, 103, 102, 101.03, 102, 103, 101, 99, 100,
            101, 100, 99.01, 100, 101]
    for index, low in enumerate(lows):
        bars.append({
            "time": index, "open": low + 1, "high": low + 3,
            "low": low, "close": low + 2,
        })
    pools = _liquidity_pools(bars, direction="SELL", current_price=110, atr=1)
    assert any(pool["pool_type"] == "EQUAL_LOWS" and pool["pivot_count"] >= 2 for pool in pools)
    assert all(pool["side"] == "SELL_SIDE_LIQUIDITY" for pool in pools)


def test_liquidity_delivery_requires_fresh_complete_five_timeframe_context():
    now = datetime.now(timezone.utc)
    frames, quote = _candidate_inputs(now)
    statuses = {tf: "LIVE" for tf in frames}
    statuses["1w"] = "STALE"

    result = analyze_liquidity_delivery(
        symbol="BTCUSD", candles_by_timeframe=frames,
        timeframe_statuses=statuses, quote=quote, now=now,
    )

    assert result["status"] == "WAITING_FOR_DATA"
    assert result["research_only"] is True
    assert result["execution_enabled"] is False
    assert result["timeframe_alignment"]["1w"]["trend"] != "UNKNOWN"
    assert result["timeframe_alignment"]["1w"]["status"] == "STALE"
    assert result["reference_price"] == pytest.approx(quote["price"])
    assert result["price_basis"] == "LIVE_QUOTE"
    assert any("1W" in reason for reason in result["pending_conditions"])


def test_liquidity_delivery_never_uses_an_old_or_missing_quote():
    now = datetime.now(timezone.utc)
    frames, quote = _candidate_inputs(now)
    quote["updated_at"] = (now - timedelta(minutes=2)).isoformat()

    statuses = {tf: "LIVE" for tf in frames}
    statuses["1w"] = "STALE"
    result = analyze_liquidity_delivery(
        symbol="BTCUSD", candles_by_timeframe=frames,
        timeframe_statuses=statuses,
        quote=quote, now=now,
    )

    assert result["status"] == "WAITING_FOR_DATA"
    assert result["price_basis"] == "LAST_COMPLETED_5M_CLOSE"
    assert result["quote_status"] == "STALE_OR_OFFLINE"
    assert result["reference_price"] == pytest.approx(frames["5m"][-1]["close"])
    assert result["timeframe_alignment"]["1w"]["trend"] != "UNKNOWN"


@pytest.mark.parametrize("symbol", [
    "XAUUSD", "BTCUSD", "EURUSD", "GBPUSD", "USDJPY",
    "AUDUSD", "USDCAD", "USDCHF", "NZDUSD", "USDNGN", "EURGBP",
])
def test_liquidity_delivery_candidate_is_research_only_and_maps_dols(monkeypatch, symbol):
    now = datetime.now(timezone.utc)
    frames, quote = _candidate_inputs(now)
    monkeypatch.setattr(
        "app.liquidity_delivery.detect_supply_demand_zones",
        lambda *args, **kwargs: {
            "supply": [{
                "lower": 103.7, "upper": 104.2, "midpoint": 103.95,
                "strength_score": 80, "pivot_count": 3, "touch_count": 2,
                "freshness": "FRESH", "zone_status": "ACTIVE", "invalidated": False,
            }],
            "demand": [],
        },
    )

    result = analyze_liquidity_delivery(
        symbol=symbol, candles_by_timeframe=frames,
        timeframe_statuses={tf: "LIVE" for tf in frames},
        quote=quote, now=now,
    )

    assert result["symbol"] == symbol
    assert result["side"] == "SELL"
    assert set(result["timeframe_alignment"]) == {"1M", "1w", "1d", "4h"}
    assert result["timeframe_alignment"]["1M"]["trend"] in {"BULLISH", "BEARISH", "RANGE"}
    assert result["timeframe_alignment"]["1M"]["status"] == "LIVE"
    assert result["timeframe_alignment"]["1d"]["trend"] in {"BULLISH", "BEARISH", "RANGE"}
    assert result["timeframe_alignment"]["1d"]["status"] == "LIVE"
    assert result["timeframe_alignment"]["1w"]["trend"] == "BEARISH"
    assert result["timeframe_alignment"]["4h"]["trend"] == "BEARISH"
    assert set(result["data_coverage"]["candle_counts"]) == {"1w", "4h", "1h", "15m", "5m"}
    assert result["primary_dol"] is not None
    assert result["secondary_dol"] is not None
    assert result["poi"]["source_timeframe"] == "1h"
    assert result["confirmation"]["poi_revisited"] is True
    assert result["status"] in {"RESEARCH_CANDIDATE", "WATCHING"}
    assert result["research_only"] is True
    assert result["execution_enabled"] is False
    assert result["persisted_to_setup_history"] is False
    assert result["sends_notifications"] is False
    assert result["demo_eligible"] is False
    if result["status"] == "RESEARCH_CANDIDATE":
        assert result["entry"] is not None
        assert result["stop_loss"] > result["entry"]
        assert len(result["take_profits"]) >= 2
        assert all(price < result["entry"] for price in result["take_profits"])
        assert result["rr"][0] >= 1.0


def test_liquidity_delivery_stays_watching_without_a_matching_poi(monkeypatch):
    now = datetime.now(timezone.utc)
    frames, quote = _candidate_inputs(now)
    monkeypatch.setattr(
        "app.liquidity_delivery.detect_supply_demand_zones",
        lambda *args, **kwargs: {"supply": [], "demand": []},
    )

    result = analyze_liquidity_delivery(
        symbol="BTCUSD", candles_by_timeframe=frames,
        timeframe_statuses={tf: "LIVE" for tf in frames},
        quote=quote, now=now,
    )

    assert result["status"] == "WATCHING"
    assert result["entry"] is None
    assert result["stop_loss"] is None
    assert result["take_profits"] == []
    assert any("POI" in item for item in result["pending_conditions"])


def test_liquidity_delivery_keeps_higher_timeframe_map_when_5m_feed_is_missing(monkeypatch):
    now = datetime.now(timezone.utc)
    frames, quote = _candidate_inputs(now)
    statuses = {tf: "LIVE" for tf in frames}
    statuses["5m"] = "OFFLINE"

    monkeypatch.setattr(
        "app.liquidity_delivery.detect_supply_demand_zones",
        lambda *args, **kwargs: {
            "supply": [{
                "lower": 103.7, "upper": 104.2, "midpoint": 103.95,
                "strength_score": 80, "pivot_count": 3, "touch_count": 2,
                "freshness": "FRESH", "zone_status": "ACTIVE", "invalidated": False,
            }],
            "demand": [],
        },
    )

    result = analyze_liquidity_delivery(
        symbol="XAUUSD", candles_by_timeframe=frames,
        timeframe_statuses=statuses, quote=quote, now=now,
    )

    assert result["status"] == "WAITING_FOR_DATA"
    assert result["reference_price"] == pytest.approx(quote["price"])
    assert result["timeframe_alignment"]["1w"]["trend"] == "BEARISH"
    assert result["timeframe_alignment"]["4h"]["trend"] == "BEARISH"
    assert result["primary_dol"] is not None
    assert result["secondary_dol"] is not None
    assert result["poi"] is not None
    assert result["confirmation"]["confirmed"] is False
    assert "5m" in result["data_coverage"]["missing_timeframes"]


def test_liquidity_delivery_uses_last_available_completed_close_when_5m_is_missing(monkeypatch):
    now = datetime.now(timezone.utc)
    frames, quote = _candidate_inputs(now)
    frames["5m"] = []
    quote["updated_at"] = (now - timedelta(minutes=3)).isoformat()
    statuses = {tf: "LIVE" for tf in frames}
    statuses["5m"] = "OFFLINE"

    monkeypatch.setattr(
        "app.liquidity_delivery.detect_supply_demand_zones",
        lambda *args, **kwargs: {
            "supply": [{
                "lower": 103.7, "upper": 104.2, "midpoint": 103.95,
                "strength_score": 80, "pivot_count": 3, "touch_count": 2,
                "freshness": "FRESH", "zone_status": "ACTIVE", "invalidated": False,
            }],
            "demand": [],
        },
    )

    result = analyze_liquidity_delivery(
        symbol="XAUUSD", candles_by_timeframe=frames,
        timeframe_statuses=statuses, quote=quote, now=now,
    )

    assert result["reference_price"] == pytest.approx(frames["15m"][-1]["close"])
    assert result["reference_timeframe"] == "15m"
    assert result["price_basis"] == "LAST_COMPLETED_15M_CLOSE"
    assert result["status"] in {"WAITING_FOR_DATA", "WATCHING"}
    assert result["execution_enabled"] is False
    assert result["research_only"] is True
    assert result["primary_dol"] is not None


def test_monthly_and_daily_context_are_separate_from_liquidity_execution_requirements(monkeypatch):
    now = datetime.now(timezone.utc)
    frames, quote = _candidate_inputs(now)
    frames["1M"] = []
    frames["1d"] = []
    statuses = {tf: "LIVE" for tf in frames}
    statuses["1M"] = "INSUFFICIENT"
    statuses["1d"] = "INSUFFICIENT"

    monkeypatch.setattr(
        "app.liquidity_delivery.detect_supply_demand_zones",
        lambda *args, **kwargs: {
            "supply": [{
                "lower": 103.7, "upper": 104.2, "midpoint": 103.95,
                "strength_score": 80, "pivot_count": 3, "touch_count": 2,
                "freshness": "FRESH", "zone_status": "ACTIVE", "invalidated": False,
            }],
            "demand": [],
        },
    )

    result = analyze_liquidity_delivery(
        symbol="BTCUSD", candles_by_timeframe=frames,
        timeframe_statuses=statuses, quote=quote, now=now,
    )

    assert result["timeframe_alignment"]["1M"]["status"] == "INSUFFICIENT"
    assert result["timeframe_alignment"]["1d"]["status"] == "INSUFFICIENT"
    assert result["timeframe_alignment"]["1M"]["trend"] == "UNKNOWN"
    assert result["timeframe_alignment"]["1d"]["trend"] == "UNKNOWN"
    # Missing optional context rows do not erase otherwise valid execution research.
    assert result["data_coverage"]["missing_timeframes"] == []
    assert result["primary_dol"] is not None
    assert result["secondary_dol"] is not None
    assert result["poi"] is not None
    assert result["timeframe_alignment"].keys() == {"1M", "1w", "1d", "4h"}
