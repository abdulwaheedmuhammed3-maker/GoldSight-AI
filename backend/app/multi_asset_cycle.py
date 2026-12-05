"""Multi-Asset Cycle Index (MCI): normalized, research-only weekly cycle context.

MCI is intentionally separate from the Gold Cycle Index. Each non-gold instrument
uses an asset-class profile for its range window, cycle interval envelope, and
component weights. It describes where completed weekly price history sits within
its own volatility and cycle context; it is not a trade signal.
"""
from __future__ import annotations

from math import exp, isfinite, cos, pi
from statistics import median, stdev
from typing import Any


MIN_HISTORY_WEEKS = 52
WEEK_SECONDS = 7 * 24 * 60 * 60
MAX_HISTORY_POINTS = 104

# These are initial research profiles, not fitted trading thresholds.
# BTC is treated separately because its medium-term cycle duration differs from
# the shorter oscillations typical of liquid FX pairs. USDNGN also receives a
# wider range window to reduce the influence of its longer structural moves.
ASSET_PROFILES: dict[str, dict[str, Any]] = {
    "BTCUSD": {
        "asset_class": "CRYPTO",
        "range_lookback_weeks": 52,
        "minimum_cycle_weeks": 26,
        "maximum_cycle_weeks": 260,
        "default_cycle_weeks": 156,
        "weights": {"range_position": 0.40, "momentum": 0.40, "cycle_phase": 0.20},
    },
    "EURUSD": {
        "asset_class": "FX",
        "range_lookback_weeks": 26,
        "minimum_cycle_weeks": 13,
        "maximum_cycle_weeks": 104,
        "default_cycle_weeks": 26,
        "weights": {"range_position": 0.50, "momentum": 0.30, "cycle_phase": 0.20},
    },
    "GBPUSD": {
        "asset_class": "FX",
        "range_lookback_weeks": 26,
        "minimum_cycle_weeks": 13,
        "maximum_cycle_weeks": 104,
        "default_cycle_weeks": 26,
        "weights": {"range_position": 0.50, "momentum": 0.30, "cycle_phase": 0.20},
    },
    "USDJPY": {
        "asset_class": "FX",
        "range_lookback_weeks": 26,
        "minimum_cycle_weeks": 13,
        "maximum_cycle_weeks": 104,
        "default_cycle_weeks": 26,
        "weights": {"range_position": 0.50, "momentum": 0.30, "cycle_phase": 0.20},
    },
    "AUDUSD": {
        "asset_class": "FX",
        "range_lookback_weeks": 26,
        "minimum_cycle_weeks": 13,
        "maximum_cycle_weeks": 104,
        "default_cycle_weeks": 26,
        "weights": {"range_position": 0.50, "momentum": 0.30, "cycle_phase": 0.20},
    },
    "USDCAD": {
        "asset_class": "FX",
        "range_lookback_weeks": 26,
        "minimum_cycle_weeks": 13,
        "maximum_cycle_weeks": 104,
        "default_cycle_weeks": 26,
        "weights": {"range_position": 0.50, "momentum": 0.30, "cycle_phase": 0.20},
    },
    "USDCHF": {
        "asset_class": "FX",
        "range_lookback_weeks": 26,
        "minimum_cycle_weeks": 13,
        "maximum_cycle_weeks": 104,
        "default_cycle_weeks": 26,
        "weights": {"range_position": 0.50, "momentum": 0.30, "cycle_phase": 0.20},
    },
    "NZDUSD": {
        "asset_class": "FX",
        "range_lookback_weeks": 26,
        "minimum_cycle_weeks": 13,
        "maximum_cycle_weeks": 104,
        "default_cycle_weeks": 26,
        "weights": {"range_position": 0.50, "momentum": 0.30, "cycle_phase": 0.20},
    },
    "EURGBP": {
        "asset_class": "FX",
        "range_lookback_weeks": 26,
        "minimum_cycle_weeks": 13,
        "maximum_cycle_weeks": 104,
        "default_cycle_weeks": 26,
        "weights": {"range_position": 0.50, "momentum": 0.30, "cycle_phase": 0.20},
    },
    "USDNGN": {
        "asset_class": "EMERGING_FX",
        "range_lookback_weeks": 52,
        "minimum_cycle_weeks": 26,
        "maximum_cycle_weeks": 156,
        "default_cycle_weeks": 52,
        "weights": {"range_position": 0.55, "momentum": 0.30, "cycle_phase": 0.15},
    },
}


def _valid_weekly_candles(candles: list[dict[str, Any]]) -> list[dict[str, float | int]]:
    """Validate, de-duplicate and order completed weekly OHLC candles."""
    by_time: dict[int, dict[str, float | int]] = {}
    for candle in candles:
        try:
            raw_time = candle["time"]
            if (
                isinstance(raw_time, bool)
                or not isinstance(raw_time, (int, float))
                or not isfinite(float(raw_time))
                or int(raw_time) != raw_time
                or raw_time < 0
                or candle.get("closed") is False
            ):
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
                "time": stamp,
                "open": opening,
                "high": high,
                "low": low,
                "close": close,
            }
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    return [by_time[stamp] for stamp in sorted(by_time)]


def _sma(values: list[float], period: int) -> float:
    if period < 1 or len(values) < period:
        raise ValueError("Insufficient values for moving average.")
    return sum(values[-period:]) / period


def _confirmed_cycle_lows(bars: list[dict[str, Any]]) -> list[int]:
    """Identify weekly troughs only after two bars to the right have closed."""
    pivots: list[int] = []
    for index in range(2, len(bars) - 2):
        candidate = float(bars[index]["low"])
        left = [float(bars[index - offset]["low"]) for offset in (1, 2)]
        right = [float(bars[index + offset]["low"]) for offset in (1, 2)]
        if all(candidate < value for value in left) and all(candidate <= value for value in right):
            pivots.append(index)
    return pivots


def _estimate_cycle(
    bars: list[dict[str, Any]], profile: dict[str, Any],
) -> tuple[int, list[int], list[float], str]:
    pivots = _confirmed_cycle_lows(bars)
    minimum = int(profile["minimum_cycle_weeks"])
    maximum = int(profile["maximum_cycle_weeks"])
    intervals = [
        (int(bars[right]["time"]) - int(bars[left]["time"])) / WEEK_SECONDS
        for left, right in zip(pivots, pivots[1:])
        if minimum <= (
            int(bars[right]["time"]) - int(bars[left]["time"])
        ) / WEEK_SECONDS <= maximum
    ]
    if len(intervals) >= 3:
        cycle_weeks = int(round(median(intervals[-4:])))
        confidence = "HIGH"
    elif len(intervals) >= 1:
        cycle_weeks = int(round(median(intervals)))
        confidence = "MEDIUM"
    else:
        cycle_weeks = int(profile["default_cycle_weeks"])
        confidence = "LOW"
    return cycle_weeks, pivots, intervals, confidence


def _band(score: float) -> tuple[str, str]:
    if score <= 20:
        return "DEEP LOWER CYCLE", "0–20"
    if score <= 40:
        return "LOWER CYCLE", "21–40"
    if score < 60:
        return "MID-CYCLE", "41–59"
    if score < 80:
        return "UPPER CYCLE", "60–79"
    return "DEEP UPPER CYCLE", "80–100"


def _regime(closes: list[float]) -> tuple[str, dict[str, float]]:
    if len(closes) < 52:
        return "UNKNOWN", {}
    sma26 = _sma(closes, 26)
    sma52 = _sma(closes, 52)
    prior_sma26 = sum(closes[-39:-13]) / 26
    if sma26 > sma52 and sma26 > prior_sma26:
        label = "BULL"
    elif sma26 < sma52 and sma26 < prior_sma26:
        label = "BEAR"
    else:
        label = "TRANSITION"
    return label, {
        "sma_26w": round(sma26, 8),
        "sma_52w": round(sma52, 8),
        "sma_26w_13w_ago": round(prior_sma26, 8),
    }


def _calculate_snapshot(
    bars: list[dict[str, Any]], profile: dict[str, Any],
) -> dict[str, Any]:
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

    range_period = int(profile["range_lookback_weeks"])
    range_bars = bars[-range_period:]
    range_low = min(float(bar["low"]) for bar in range_bars)
    range_high = max(float(bar["high"]) for bar in range_bars)
    range_width = range_high - range_low
    range_position = (
        min(1.0, max(0.0, (closes[-1] - range_low) / range_width))
        if range_width > 0 else 0.5
    )

    returns = [
        closes[index] / closes[index - 1] - 1.0
        for index in range(max(1, len(closes) - 26), len(closes))
        if closes[index - 1] > 0
    ]
    momentum_z = 0.0
    if len(returns) >= 8:
        volatility = stdev(returns)
        six_week_return = closes[-1] / closes[-7] - 1.0
        if volatility > 1e-12:
            momentum_z = six_week_return / (volatility * (6 ** 0.5))
    momentum_z = min(4.0, max(-4.0, momentum_z))
    momentum_position = 1.0 / (1.0 + exp(-momentum_z))

    cycle_weeks, pivots, intervals, cycle_confidence = _estimate_cycle(bars, profile)
    last_pivot = pivots[-1] if pivots else None
    weeks_since_low = (
        max(0, (int(bars[-1]["time"]) - int(bars[last_pivot]["time"])) // WEEK_SECONDS)
        if last_pivot is not None else None
    )
    if weeks_since_low is None:
        phase_position = None
        cycle_phase_position = 0.5
        cycle_status = "UNCONFIRMED"
    elif weeks_since_low > cycle_weeks * 1.20:
        phase_position = None
        cycle_phase_position = 0.5
        cycle_status = "EXTENDED"
    else:
        phase_position = min(1.0, max(0.0, weeks_since_low / cycle_weeks))
        cycle_phase_position = (1.0 - cos(2.0 * pi * phase_position)) / 2.0
        cycle_status = "IN_CYCLE"

    weights = profile["weights"]
    score = 100.0 * (
        float(weights["range_position"]) * range_position
        + float(weights["momentum"]) * momentum_position
        + float(weights["cycle_phase"]) * cycle_phase_position
    )
    score = round(min(100.0, max(0.0, score)), 1)
    band, band_range = _band(score)
    regime, moving_averages = _regime(closes)

    if len(intervals) >= 3 and len(bars) >= 156:
        confidence = "HIGH"
    elif len(intervals) >= 1 and len(bars) >= 104:
        confidence = "MEDIUM"
    else:
        confidence = "LOW"

    return {
        "status": "READY",
        "score": score,
        "scale_min": 0,
        "scale_max": 100,
        "band": band,
        "band_range": band_range,
        "regime": regime,
        "cycle": {
            "estimated_length_weeks": cycle_weeks,
            "weeks_since_last_confirmed_low": weeks_since_low,
            "phase_position": round(phase_position, 4) if phase_position is not None else None,
            "status": cycle_status,
            "confirmed_trough_count": len(pivots),
            "valid_cycle_intervals": len(intervals),
            "estimator_confidence": cycle_confidence,
        },
        "components": {
            "range_position": round(range_position, 4),
            "momentum_z": round(momentum_z, 4),
            "momentum_position": round(momentum_position, 4),
            "cycle_phase_position": round(cycle_phase_position, 4),
            "weights": dict(weights),
        },
        "moving_averages": moving_averages,
        "as_of": int(bars[-1]["time"]),
        "history_weeks": len(bars),
        "minimum_history_weeks": MIN_HISTORY_WEEKS,
        "confidence": confidence,
        "research_only": True,
        "trade_signal": False,
    }


def calculate_multi_asset_cycle_index(
    candles: list[dict[str, Any]],
    *,
    symbol: str,
    provider: str | None = None,
    max_history_points: int = MAX_HISTORY_POINTS,
) -> dict[str, Any]:
    """Calculate the MCI for one supported non-gold instrument.

    The score is a normalized weekly cycle-position measure, not a probability,
    forecast return, buy/sell signal, or cross-asset ranking.
    """
    normalized_symbol = str(symbol).upper()
    profile = ASSET_PROFILES.get(normalized_symbol)
    if profile is None:
        return {
            "status": "UNSUPPORTED_SYMBOL",
            "symbol": normalized_symbol,
            "research_only": True,
            "trade_signal": False,
            "reason": "MCI supports BTCUSD and the configured FX instruments; XAUUSD remains on GCI.",
        }

    normalized = _valid_weekly_candles(candles if isinstance(candles, list) else [])
    snapshot = _calculate_snapshot(normalized, profile)
    response: dict[str, Any] = {
        **snapshot,
        "symbol": normalized_symbol,
        "asset_class": profile["asset_class"],
        "timeframe": "1w",
        "provider": provider,
        "profile": {
            "range_lookback_weeks": profile["range_lookback_weeks"],
            "minimum_cycle_weeks": profile["minimum_cycle_weeks"],
            "maximum_cycle_weeks": profile["maximum_cycle_weeks"],
            "default_cycle_weeks": profile["default_cycle_weeks"],
            "weights": dict(profile["weights"]),
        },
        "method": {
            "name": "TradeSight Multi-Asset Cycle Index",
            "version": "0.1.0",
            "description": (
                "Normalized research gauge combining each instrument's rolling weekly range, "
                "volatility-adjusted six-week momentum, and confirmed swing-low cycle phase."
            ),
            "formula": (
                "Weighted 0–100 blend of rolling range position, volatility-normalized momentum, "
                "and a cycle-phase oscillator; component weights and lookback windows vary by asset class."
            ),
            "cycle_detection": (
                "Weekly swing lows confirmed by two completed bars on each side; valid trough spacing "
                "is estimated inside each asset-class profile."
            ),
            "regime": "26-week and 52-week simple moving averages with the 13-week slope of the 26-week average.",
            "thresholds": "20/40/60/80 descriptive bands; provisional and not calibrated as trade thresholds.",
            "validation": "Prospective research use only; historical predictive performance has not yet been established for this MCI.",
        },
        "research_only": True,
        "trade_signal": False,
        "history": [],
    }
    if snapshot.get("status") != "READY":
        return response

    if isinstance(max_history_points, bool) or not isinstance(max_history_points, int):
        max_history_points = MAX_HISTORY_POINTS
    max_points = max(1, min(max_history_points, 156))
    start = max(MIN_HISTORY_WEEKS - 1, len(normalized) - max_points)
    history: list[dict[str, Any]] = []
    # Every historical point is calculated only from candles available at that time.
    for end in range(start, len(normalized)):
        point = _calculate_snapshot(normalized[: end + 1], profile)
        if point.get("status") == "READY":
            history.append({
                "time": point["as_of"],
                "score": point["score"],
                "regime": point["regime"],
                "band": point["band"],
            })
    response["history"] = history
    return response
