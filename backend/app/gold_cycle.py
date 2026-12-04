"""Transparent, research-only Gold Cycle Index for XAUUSD.

This is an original, reproducible cycle gauge inspired by publicly described
six-month gold-cycle research. It is not a reproduction of any proprietary GCI.
All inputs are completed weekly OHLC candles and all historical points are
calculated using only data available at that point in time.
"""
from __future__ import annotations

from math import cos, exp, isfinite, pi
from statistics import median, stdev
from typing import Any


MIN_HISTORY_WEEKS = 52
DEFAULT_CYCLE_WEEKS = 26
MIN_CYCLE_WEEKS = 17
MAX_CYCLE_WEEKS = 39
PIVOT_LEFT = 2
PIVOT_RIGHT = 2


def _valid_weekly_candles(candles: list[dict[str, Any]]) -> list[dict[str, float | int]]:
    """Validate and order weekly candles without coercing timestamps or bad prices."""
    by_time: dict[int, dict[str, float | int]] = {}
    for candle in candles:
        try:
            raw_time = candle["time"]
            if isinstance(raw_time, bool) or not isinstance(raw_time, (int, float)):
                continue
            if not isfinite(float(raw_time)) or int(raw_time) != raw_time or raw_time < 0:
                continue
            values = [candle[key] for key in ("open", "high", "low", "close")]
            if any(isinstance(value, bool) for value in values):
                continue
            opening, high, low, close = (float(value) for value in values)
            if not all(isfinite(value) and value > 0 for value in (opening, high, low, close)):
                continue
            if high < max(opening, close, low) or low > min(opening, close, high):
                continue
            stamp = int(raw_time)
            by_time[stamp] = {
                "time": stamp, "open": opening, "high": high,
                "low": low, "close": close,
            }
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    return [by_time[stamp] for stamp in sorted(by_time)]


def _sma(values: list[float], period: int) -> float:
    if period < 1 or len(values) < period:
        raise ValueError("Insufficient values for moving average.")
    return sum(values[-period:]) / period


def _confirmed_cycle_lows(bars: list[dict[str, Any]]) -> list[int]:
    """Find confirmed weekly troughs; the latest two right-hand bars confirm each one."""
    pivots: list[int] = []
    for index in range(PIVOT_LEFT, len(bars) - PIVOT_RIGHT):
        candidate = float(bars[index]["low"])
        left = [float(bars[index - offset]["low"]) for offset in range(1, PIVOT_LEFT + 1)]
        right = [float(bars[index + offset]["low"]) for offset in range(1, PIVOT_RIGHT + 1)]
        if all(candidate < value for value in left) and all(candidate <= value for value in right):
            pivots.append(index)
    return pivots


def _estimate_cycle_weeks(bars: list[dict[str, Any]]) -> tuple[int, list[int], str]:
    pivots = _confirmed_cycle_lows(bars)
    intervals = [
        right - left for left, right in zip(pivots, pivots[1:])
        if MIN_CYCLE_WEEKS <= right - left <= MAX_CYCLE_WEEKS
    ]
    if len(intervals) >= 3:
        return int(round(median(intervals[-4:]))), pivots, "HIGH"
    if len(intervals) >= 1:
        return int(round(median(intervals))), pivots, "MEDIUM"
    return DEFAULT_CYCLE_WEEKS, pivots, "LOW"


def _trend_regime(closes: list[float]) -> tuple[str, dict[str, float]]:
    if len(closes) < 52:
        return "INSUFFICIENT_HISTORY", {}
    sma26 = _sma(closes, 26)
    sma52 = _sma(closes, 52)
    prior_sma26 = sum(closes[-39:-13]) / 26
    # Use the relationship and slope of the medium/long averages rather
    # than requiring price to sit above the 26W average. That allows an
    # ordinary cyclical pullback inside a still-rising long-term regime.
    if sma26 > sma52 and sma26 > prior_sma26 and closes[-1] > sma52:
        regime = "BULL"
    elif sma26 < sma52 and sma26 < prior_sma26 and closes[-1] < sma52:
        regime = "BEAR"
    else:
        regime = "TRANSITION"
    return regime, {
        "sma_26w": round(sma26, 4),
        "sma_52w": round(sma52, 4),
        "sma_26w_13w_ago": round(prior_sma26, 4),
    }


def _band(score: float) -> tuple[str, str]:
    if score <= 50:
        return "MAXIMUM BOTTOMING", "0–50"
    if score <= 99:
        return "MINIMUM BOTTOMING", "51–99"
    if score < 350:
        return "NEUTRAL", "100–349"
    if score <= 400:
        return "MINIMUM TOPPING", "350–400"
    return "MAXIMUM TOPPING", "401–450"


def _interpretation(regime: str, band: str) -> str:
    if regime == "BULL":
        if "BOTTOMING" in band:
            return (
                "Cycle weakness inside a bullish long-term regime may be an accumulation watch area. "
                "Wait for price structure and risk confirmation; this is not a buy signal."
            )
        if "TOPPING" in band:
            return (
                "Gold is extended within a bullish regime. Strong bull cycles can remain elevated; "
                "do not treat this reading as an automatic short."
            )
        return "The cycle is in its middle range while the longer-term trend remains bullish."
    if regime == "BEAR":
        if "BOTTOMING" in band:
            return (
                "Gold is weak within a bearish long-term regime. A low cycle score does not confirm "
                "a durable bottom; wait for a structural reversal."
            )
        if "TOPPING" in band:
            return (
                "A cyclical rally is extended within a bearish regime. Watch for confirmed rejection "
                "and bearish structure; the index is not a sell signal."
            )
        return "The cycle is in its middle range while the longer-term trend remains bearish."
    if "BOTTOMING" in band:
        return "Potential cycle-low conditions, but the long-term regime is transitional; await confirmation."
    if "TOPPING" in band:
        return "Potential cycle-high conditions, but the long-term regime is transitional; await confirmation."
    return "No strong cycle extreme is present and the long-term regime is transitional."


def _calculate_snapshot(bars: list[dict[str, Any]]) -> dict[str, Any]:
    closes = [float(bar["close"]) for bar in bars]
    if len(bars) < MIN_HISTORY_WEEKS:
        return {
            "status": "INSUFFICIENT_HISTORY",
            "score": None,
            "regime": "UNKNOWN",
            "band": "UNAVAILABLE",
            "history_weeks": len(bars),
            "minimum_history_weeks": MIN_HISTORY_WEEKS,
            "research_only": True,
            "trade_signal": False,
            "reason": f"At least {MIN_HISTORY_WEEKS} completed weekly candles are required.",
        }

    regime, moving_averages = _trend_regime(closes)
    cycle_weeks, pivots, cycle_confidence = _estimate_cycle_weeks(bars)
    last_pivot = pivots[-1] if pivots else None
    weeks_since_low = len(bars) - 1 - last_pivot if last_pivot is not None else None

    range_bars = bars[-cycle_weeks:]
    range_low = min(float(bar["low"]) for bar in range_bars)
    range_high = max(float(bar["high"]) for bar in range_bars)
    range_width = range_high - range_low
    range_position = (
        min(1.0, max(0.0, (closes[-1] - range_low) / range_width))
        if range_width > 0 else 0.5
    )

    weekly_returns = [
        (closes[index] / closes[index - 1]) - 1.0
        for index in range(max(1, len(closes) - 26), len(closes))
        if closes[index - 1] > 0
    ]
    momentum_z = 0.0
    if len(weekly_returns) >= 8:
        volatility = stdev(weekly_returns)
        six_week_return = (closes[-1] / closes[-7]) - 1.0
        if volatility > 1e-12:
            momentum_z = six_week_return / (volatility * (6 ** 0.5))
    momentum_z = min(4.0, max(-4.0, momentum_z))
    momentum_position = 1.0 / (1.0 + exp(-momentum_z))

    if weeks_since_low is None:
        cycle_phase_score = 225.0
        phase_position = None
        cycle_status = "UNCONFIRMED"
    else:
        phase_position = min(1.0, max(0.0, weeks_since_low / cycle_weeks))
        # A smooth full-cycle oscillator: low at a confirmed trough, high
        # halfway through the cycle, and low again near the next expected trough.
        cycle_phase_score = 225.0 * (1.0 - cos(2.0 * pi * phase_position))
        cycle_status = "EXTENDED" if weeks_since_low > cycle_weeks * 1.20 else "IN_CYCLE"

    score = round(min(450.0, max(0.0,
        0.50 * (450.0 * range_position)
        + 0.30 * (450.0 * momentum_position)
        + 0.20 * cycle_phase_score
    )), 1)
    band, band_range = _band(score)
    if len([right - left for left, right in zip(pivots, pivots[1:])
            if MIN_CYCLE_WEEKS <= right - left <= MAX_CYCLE_WEEKS]) >= 3 and len(bars) >= 104:
        confidence = "HIGH"
    elif len(bars) >= 78 and len(pivots) >= 2:
        confidence = "MEDIUM"
    else:
        confidence = "LOW"

    return {
        "status": "READY",
        "score": score,
        "scale_min": 0,
        "scale_max": 450,
        "band": band,
        "band_range": band_range,
        "regime": regime,
        "interpretation": _interpretation(regime, band),
        "cycle": {
            "estimated_length_weeks": cycle_weeks,
            "reference_length_weeks": DEFAULT_CYCLE_WEEKS,
            "weeks_since_last_confirmed_low": weeks_since_low,
            "phase_position": round(phase_position, 4) if phase_position is not None else None,
            "status": cycle_status,
            "confirmed_trough_count": len(pivots),
            "confidence": confidence,
            "estimator_confidence": cycle_confidence,
        },
        "components": {
            "range_position": round(range_position, 4),
            "momentum_z": round(momentum_z, 4),
            "momentum_position": round(momentum_position, 4),
            "cycle_phase_score": round(cycle_phase_score, 2),
            "weights": {"cycle_range": 0.50, "momentum": 0.30, "cycle_phase": 0.20},
        },
        "moving_averages": moving_averages,
        "price": closes[-1],
        "as_of": int(bars[-1]["time"]),
        "history_weeks": len(bars),
        "minimum_history_weeks": MIN_HISTORY_WEEKS,
        "research_only": True,
        "trade_signal": False,
    }


def calculate_gold_cycle_index(
    candles: list[dict[str, Any]],
    *,
    symbol: str = "XAUUSD",
    provider: str | None = None,
    max_history_points: int = 104,
) -> dict[str, Any]:
    """Calculate GCI and a no-lookahead historical series from completed weekly bars."""
    normalized = _valid_weekly_candles(candles)
    if symbol.upper() != "XAUUSD":
        return {
            "status": "UNSUPPORTED_SYMBOL", "symbol": symbol.upper(),
            "research_only": True, "trade_signal": False,
        }

    snapshot = _calculate_snapshot(normalized)
    response: dict[str, Any] = {
        **snapshot,
        "symbol": "XAUUSD",
        "timeframe": "1w",
        "provider": provider,
        "method": {
            "name": "TradeSight Gold Cycle Index",
            "version": "0.1.0",
            "description": (
                "Original transparent cycle gauge inspired by public six-month gold-cycle research; "
                "not a reproduction of any proprietary indicator."
            ),
            "cycle_window": f"{MIN_CYCLE_WEEKS}–{MAX_CYCLE_WEEKS} weekly bars, default {DEFAULT_CYCLE_WEEKS}",
            "formula": "50% rolling cycle-range position + 30% volatility-normalized six-week momentum + 20% phase oscillator",
            "cycle_detection": "Confirmed weekly swing lows using two bars on each side; median valid trough spacing.",
            "regime": "26-week and 52-week simple moving averages with 13-week 26W-SMA slope.",
        },
        "history": [],
    }
    if snapshot.get("status") != "READY":
        return response

    start = max(MIN_HISTORY_WEEKS - 1, len(normalized) - max(1, min(max_history_points, 156)))
    history: list[dict[str, Any]] = []
    # Recalculate on each prefix to avoid look-ahead in the historical series.
    for end in range(start, len(normalized)):
        point = _calculate_snapshot(normalized[:end + 1])
        if point.get("status") == "READY":
            history.append({
                "time": point["as_of"],
                "score": point["score"],
                "regime": point["regime"],
                "band": point["band"],
            })
    response["history"] = history
    return response
