"""Deterministic, no-lookahead supply/demand zone primitives.

A pivot is usable only after its right-side confirmation candles have closed.
Zone scores rank historical evidence; they are not probabilities of winning.
"""
from __future__ import annotations

from typing import Any
import math


def _valid_bars(candles: list[dict[str, Any]]) -> list[dict[str, float]]:
    bars: list[dict[str, float]] = []
    for candle in candles:
        # Provider-marked forming candles must never count toward pivot confirmation.
        if candle.get("closed") is False or candle.get("complete") is False:
            continue
        try:
            stamp = float(candle["time"])
            o, h, l, c = (float(candle[k]) for k in ("open", "high", "low", "close"))
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if not all(math.isfinite(v) for v in (stamp, o, h, l, c)):
            continue
        if min(o, h, l, c) <= 0 or h < max(o, c, l) or l > min(o, c, h):
            continue
        bars.append({"time": stamp, "open": o, "high": h, "low": l, "close": c})
    bars.sort(key=lambda b: b["time"])
    return bars


def confirmed_pivots(
    candles: list[dict[str, Any]], *, left: int = 3, right: int = 3,
) -> dict[str, list[dict[str, float]]]:
    """Find strict confirmed swing highs/lows; omit pivots lacking right bars."""
    if left < 1 or right < 1:
        raise ValueError("Pivot left/right windows must be positive.")
    bars = _valid_bars(candles)
    highs: list[dict[str, float]] = []
    lows: list[dict[str, float]] = []
    for i in range(left, len(bars) - right):
        window = bars[i-left:i+right+1]
        high, low = bars[i]["high"], bars[i]["low"]
        if all(high > b["high"] for j, b in enumerate(window) if j != left):
            body_low = min(bars[i]["open"], bars[i]["close"])
            zone_lower = body_low
            if not high > zone_lower:
                zone_lower = low
            highs.append({
                "time": bars[i]["time"], "price": high, "index": float(i),
                "lower": zone_lower, "upper": high,
            })
        if all(low < b["low"] for j, b in enumerate(window) if j != left):
            body_high = max(bars[i]["open"], bars[i]["close"])
            zone_upper = body_high
            if not zone_upper > low:
                zone_upper = high
            lows.append({
                "time": bars[i]["time"], "price": low, "index": float(i),
                "lower": low, "upper": zone_upper,
            })
    return {"highs": highs, "lows": lows}


def cluster_zones(
    pivots: list[dict[str, float]], *, side: str, tolerance: float,
    candles: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Cluster pivots into zones whose full price span never exceeds tolerance."""
    if side not in {"SUPPLY", "DEMAND"}:
        raise ValueError("side must be SUPPLY or DEMAND")
    if not math.isfinite(tolerance) or tolerance <= 0:
        raise ValueError("tolerance must be finite and positive")
    valid = sorted(
        (p for p in pivots if math.isfinite(p.get("price", float("nan")))
         and math.isfinite(p.get("time", float("nan")))),
        key=lambda p: p["price"],
    )
    groups: list[list[dict[str, float]]] = []
    for pivot in valid:
        # Compare against the group's lowest price, not just its last pivot,
        # preventing chained near-neighbors from creating oversized zones.
        if not groups or pivot["price"] - groups[-1][0]["price"] > tolerance:
            groups.append([pivot])
        else:
            groups[-1].append(pivot)
    bars = _valid_bars(candles or [])
    zones: list[dict[str, Any]] = []
    for group in groups:
        # Real detections carry the originating candle's body/wick bounds.
        # Retain point-level fallback for external callers supplying only pivots.
        lower = min(float(p.get("lower", p["price"])) for p in group)
        upper = max(float(p.get("upper", p["price"])) for p in group)
        midpoint = (lower + upper) / 2
        touches = 0
        last_touch: float | None = None
        # Count independent reaction bars, separated by at least 3 bars.
        last_touch_index = -3
        for i, bar in enumerate(bars):
            intersects = bar["low"] <= upper and bar["high"] >= lower
            reaction = bar["close"] > midpoint if side == "DEMAND" else bar["close"] < midpoint
            if intersects and reaction and i - last_touch_index >= 3:
                touches += 1
                last_touch_index = i
                last_touch = bar["time"]
        zones.append({
            "side": side, "lower": lower, "upper": upper, "midpoint": midpoint,
            "pivot_count": len(group), "touch_count": touches,
            "strength_score": min(100, 20 * len(group) + 10 * touches),
            "first_seen": min(p["time"] for p in group),
            "last_seen": max(p["time"] for p in group),
            "last_reaction": last_touch,
            "tolerance": tolerance,
        })
    return zones


def classify_and_invalidate_zones(
    zones: list[dict[str, Any]], candles: list[dict[str, Any]], *, side: str,
) -> list[dict[str, Any]]:
    """Add evidence/freshness labels and completed-close invalidation state."""
    if side not in {"SUPPLY", "DEMAND"}:
        raise ValueError("side must be SUPPLY or DEMAND")
    bars = _valid_bars(candles)
    classified: list[dict[str, Any]] = []
    for zone in zones:
        item = dict(zone)
        score = float(item.get("strength_score", 0))
        item["strength_class"] = "STRONG" if score >= 60 else "WEAK" if score < 40 else "MODERATE"
        item["freshness"] = "FRESH" if int(item.get("touch_count", 0)) <= 1 else "TESTED"
        invalidation_time = None
        formation_time = float(item.get("last_seen", item.get("first_seen", 0)))
        for bar in bars:
            if bar["time"] <= formation_time:
                continue
            broken = bar["close"] < float(item["lower"]) if side == "DEMAND" else bar["close"] > float(item["upper"])
            if broken:
                invalidation_time = bar["time"]
                break
        item["invalidated"] = invalidation_time is not None
        item["zone_status"] = "INVALIDATED" if item["invalidated"] else "ACTIVE"
        item["invalidation_time"] = invalidation_time
        classified.append(item)
    return classified


def detect_supply_demand_zones(
    candles: list[dict[str, Any]], *, atr: float, left: int = 3, right: int = 3,
    tolerance_atr: float = 0.5,
) -> dict[str, Any]:
    """Return ATR-scaled supply/demand zones from confirmed swing pivots."""
    if not math.isfinite(atr) or atr <= 0:
        raise ValueError("ATR must be finite and positive.")
    if not math.isfinite(tolerance_atr) or tolerance_atr <= 0:
        raise ValueError("tolerance_atr must be finite and positive.")
    bars = _valid_bars(candles)
    pivots = confirmed_pivots(bars, left=left, right=right)
    tolerance = atr * tolerance_atr
    return {
        "supply": classify_and_invalidate_zones(cluster_zones(pivots["highs"], side="SUPPLY", tolerance=tolerance, candles=bars), bars, side="SUPPLY"),
        "demand": classify_and_invalidate_zones(cluster_zones(pivots["lows"], side="DEMAND", tolerance=tolerance, candles=bars), bars, side="DEMAND"),
        "pivot_window": {"left": left, "right": right},
        "tolerance": tolerance,
        "evidence_label": "Historical zone-strength ranking; not win probability",
    }
