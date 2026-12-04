"""Transparent, research-only Gold Cycle Index for XAUUSD.

This is an original, reproducible cycle gauge inspired by publicly described
six-month gold-cycle research. It is not a reproduction of any proprietary GCI.
All inputs are completed weekly OHLC candles and all historical points are
calculated using only data available at that point in time.
"""
from __future__ import annotations

from math import cos, exp, isfinite, pi
from statistics import mean, median, stdev
from typing import Any


MIN_HISTORY_WEEKS = 52
DEFAULT_CYCLE_WEEKS = 26
MIN_CYCLE_WEEKS = 17
MAX_CYCLE_WEEKS = 39
PIVOT_LEFT = 2
PIVOT_RIGHT = 2
WEEK_SECONDS = 7 * 24 * 60 * 60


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
        (int(bars[right]["time"]) - int(bars[left]["time"])) / WEEK_SECONDS
        for left, right in zip(pivots, pivots[1:])
        if MIN_CYCLE_WEEKS <= (int(bars[right]["time"]) - int(bars[left]["time"])) / WEEK_SECONDS <= MAX_CYCLE_WEEKS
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
    # Regime is defined by the medium/long average relationship and slope.
    # A cyclical pullback does not immediately relabel the primary regime;
    # price weakness is captured separately by range position and momentum.
    if sma26 > sma52 and sma26 > prior_sma26:
        regime = "BULL"
    elif sma26 < sma52 and sma26 < prior_sma26:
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
    weeks_since_low = (
        max(0, (int(bars[-1]["time"]) - int(bars[last_pivot]["time"])) // WEEK_SECONDS)
        if last_pivot is not None else None
    )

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
        cycle_status = "EXTENDED" if weeks_since_low > cycle_weeks * 1.20 else "IN_CYCLE"
        if cycle_status == "EXTENDED":
            # Do not wrap an overdue cycle back to an artificial bottom reading.
            # Neutralize the phase component until a new trough is confirmed.
            phase_position = None
            cycle_phase_score = 225.0
        else:
            phase_position = min(1.0, max(0.0, weeks_since_low / cycle_weeks))
            # Smooth full-cycle oscillator: trough -> mid-cycle peak -> next trough.
            cycle_phase_score = 225.0 * (1.0 - cos(2.0 * pi * phase_position))

    score = round(min(450.0, max(0.0,
        0.50 * (450.0 * range_position)
        + 0.30 * (450.0 * momentum_position)
        + 0.20 * cycle_phase_score
    )), 1)
    band, band_range = _band(score)
    valid_cycle_intervals = [
        (int(bars[right]["time"]) - int(bars[left]["time"])) / WEEK_SECONDS
        for left, right in zip(pivots, pivots[1:])
        if MIN_CYCLE_WEEKS <= (int(bars[right]["time"]) - int(bars[left]["time"])) / WEEK_SECONDS <= MAX_CYCLE_WEEKS
    ]
    if len(valid_cycle_intervals) >= 3 and len(bars) >= 104:
        confidence = "HIGH"
    elif len(valid_cycle_intervals) >= 1 and len(bars) >= 78:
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



def _summarize_validation_rows(rows: list[dict[str, Any]], direction: str) -> dict[str, Any]:
    if not rows:
        return {
            "samples": 0, "direction": direction, "directional_hit_rate_pct": None,
            "mean_directional_return_pct": None, "median_directional_return_pct": None,
            "median_max_favourable_excursion_pct": None,
            "median_max_adverse_excursion_pct": None,
        }
    sign = 1.0 if direction == "LONG" else -1.0
    directional_returns = [sign * float(row["forward_return_pct"]) for row in rows]
    favourable_excursions = [float(row["max_favourable_excursion_pct"]) for row in rows]
    adverse_excursions = [float(row["max_adverse_excursion_pct"]) for row in rows]
    return {
        "samples": len(rows),
        "direction": direction,
        "directional_hit_rate_pct": round(100.0 * sum(value > 0 for value in directional_returns) / len(rows), 1),
        "mean_directional_return_pct": round(mean(directional_returns), 3),
        "median_directional_return_pct": round(median(directional_returns), 3),
        "median_max_favourable_excursion_pct": round(median(favourable_excursions), 3),
        "median_max_adverse_excursion_pct": round(median(adverse_excursions), 3),
        "regime_counts": {
            regime: sum(1 for row in rows if row["regime"] == regime)
            for regime in ("BULL", "BEAR", "TRANSITION")
        },
    }


def validate_gold_cycle_index(
    candles: list[dict[str, Any]],
    *,
    symbol: str = "XAUUSD",
    forward_weeks: int = 13,
    max_evaluations: int = 156,
) -> dict[str, Any]:
    """Walk-forward descriptive validation of GCI extremes.

    Each score is calculated from the weekly history available on that date.
    Only subsequent weekly bars are used to measure the outcome. This is not
    a trade simulation and excludes spread, slippage, entries and execution.
    """
    normalized = _valid_weekly_candles(candles)
    if symbol.upper() != "XAUUSD":
        return {"status": "UNSUPPORTED_SYMBOL", "symbol": symbol.upper(), "research_only": True}
    if isinstance(forward_weeks, bool) or not isinstance(forward_weeks, int) or not 4 <= forward_weeks <= 26:
        raise ValueError("forward_weeks must be an integer between 4 and 26.")
    if isinstance(max_evaluations, bool) or not isinstance(max_evaluations, int) or not 12 <= max_evaluations <= 520:
        raise ValueError("max_evaluations must be an integer between 12 and 520.")

    minimum = MIN_HISTORY_WEEKS + forward_weeks
    if len(normalized) < minimum:
        return {
            "status": "INSUFFICIENT_HISTORY",
            "symbol": "XAUUSD",
            "forward_weeks": forward_weeks,
            "history_weeks": len(normalized),
            "minimum_weeks_required": minimum,
            "research_only": True,
            "trade_signal": False,
            "reason": f"At least {minimum} completed weekly bars are required for a {forward_weeks}-week forward test.",
        }

    first_index = max(MIN_HISTORY_WEEKS - 1, len(normalized) - max_evaluations - forward_weeks)
    evaluated: list[dict[str, Any]] = []
    for index in range(first_index, len(normalized) - forward_weeks):
        prefix = normalized[:index + 1]
        snapshot = _calculate_snapshot(prefix)
        if snapshot.get("status") != "READY":
            continue
        future = normalized[index + 1:index + 1 + forward_weeks]
        if len(future) != forward_weeks:
            continue
        entry = float(prefix[-1]["close"])
        future_close = float(future[-1]["close"])
        future_high = max(float(bar["high"]) for bar in future)
        future_low = min(float(bar["low"]) for bar in future)
        forward_return = (future_close / entry - 1.0) * 100.0
        score = float(snapshot["score"])
        direction = "LONG" if score <= 99 else "SHORT" if score >= 350 else "NONE"
        if direction == "LONG":
            mfe = (future_high / entry - 1.0) * 100.0
            mae = (future_low / entry - 1.0) * 100.0
        elif direction == "SHORT":
            mfe = (1.0 - future_low / entry) * 100.0
            mae = (1.0 - future_high / entry) * 100.0
        else:
            mfe = mae = 0.0
        evaluated.append({
            "time": int(prefix[-1]["time"]),
            "score": score,
            "band": snapshot["band"],
            "regime": snapshot["regime"],
            "direction": direction,
            "forward_return_pct": forward_return,
            "max_favourable_excursion_pct": mfe,
            "max_adverse_excursion_pct": mae,
        })

    if not evaluated:
        return {
            "status": "NO_EVALUATIONS",
            "symbol": "XAUUSD",
            "forward_weeks": forward_weeks,
            "history_weeks": len(normalized),
            "research_only": True,
            "trade_signal": False,
        }

    bottoming = [row for row in evaluated if row["direction"] == "LONG"]
    topping = [row for row in evaluated if row["direction"] == "SHORT"]
    neutral = [row for row in evaluated if row["direction"] == "NONE"]
    split = max(1, int(len(evaluated) * 0.70))
    holdout = evaluated[split:]
    holdout_bottom = [row for row in holdout if row["direction"] == "LONG"]
    holdout_top = [row for row in holdout if row["direction"] == "SHORT"]
    baseline = {
        "samples": len(evaluated),
        "positive_forward_return_rate_pct": round(100.0 * sum(row["forward_return_pct"] > 0 for row in evaluated) / len(evaluated), 1),
        "negative_forward_return_rate_pct": round(100.0 * sum(row["forward_return_pct"] < 0 for row in evaluated) / len(evaluated), 1),
        "mean_forward_return_pct": round(mean(row["forward_return_pct"] for row in evaluated), 3),
        "median_forward_return_pct": round(median(row["forward_return_pct"] for row in evaluated), 3),
    }
    gap_days = [
        (int(right["time"]) - int(left["time"])) / 86400.0
        for left, right in zip(normalized, normalized[1:])
    ]
    gaps_over_10_days = sum(gap > 10.0 for gap in gap_days)
    sample_confidence = "LOW" if len(holdout_bottom) < 10 or len(holdout_top) < 10 else "MEDIUM" if len(holdout_bottom) < 30 or len(holdout_top) < 30 else "HIGH"

    def by_band(rows: list[dict[str, Any]], direction: str) -> dict[str, Any]:
        return {
            band: _summarize_validation_rows([row for row in rows if row["band"] == band], direction)
            for band in ("MAXIMUM BOTTOMING", "MINIMUM BOTTOMING", "MINIMUM TOPPING", "MAXIMUM TOPPING")
        }

    return {
        "status": "READY",
        "symbol": "XAUUSD",
        "timeframe": "1w",
        "forward_weeks": forward_weeks,
        "history_weeks": len(normalized),
        "evaluations": len(evaluated),
        "period": {
            "first_evaluated_at": evaluated[0]["time"],
            "last_evaluated_at": evaluated[-1]["time"],
            "holdout_start_at": holdout[0]["time"] if holdout else None,
            "holdout_samples": len(holdout),
            "holdout_method": "Chronological final 30%; thresholds and weights were not fitted on the holdout.",
        },
        "baseline": baseline,
        "bottoming": {
            **_summarize_validation_rows(bottoming, "LONG"),
            "by_band": by_band(bottoming, "LONG"),
        },
        "topping": {
            **_summarize_validation_rows(topping, "SHORT"),
            "by_band": by_band(topping, "SHORT"),
        },
        "holdout": {
            "bottoming": _summarize_validation_rows(holdout_bottom, "LONG"),
            "topping": _summarize_validation_rows(holdout_top, "SHORT"),
        },
        "neutral_samples": len(neutral),
        "data_quality": {
            "unique_weekly_bars": len(normalized),
            "gaps_over_10_days": gaps_over_10_days,
            "max_observed_gap_days": round(max(gap_days), 2) if gap_days else None,
        },
        "confidence": sample_confidence,
        "caveats": [
            "This is a descriptive forward-return study, not a trade backtest.",
            "No spread, commission, slippage, entry trigger, stop-loss or target execution is simulated.",
            "Scores use only information available on each evaluation date; future bars are used only for outcome measurement.",
            "The 0–50, 51–99, 100–349, 350–400 and 401–450 thresholds are provisional reference bands; their suitability for this independent formula is not established.",
            "Low and high bands are tested as cycle-context observations, not automatic buy or sell instructions.",
            "Small holdout samples have low statistical reliability.",
        ],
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
            "cycle_detection": "Confirmed weekly swing lows using two bars on each side; median valid trough spacing measured in elapsed calendar weeks.",
            "regime": "26-week and 52-week simple moving averages with 13-week 26W-SMA slope.",
            "thresholds": "Provisional reference bands adapted from publicly described GCI ranges; not calibrated or validated for this independent TradeSight formula.",
            "validation": "13-week forward-return study with a chronological 30% holdout; descriptive only, no simulated trading costs or execution.",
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
