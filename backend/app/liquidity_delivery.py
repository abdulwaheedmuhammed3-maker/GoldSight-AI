"""Research-only top-down liquidity-delivery model for TradeSight.

This is an evidence-based reconstruction of the workflow visible in the
user-provided charts, not a claim to reproduce a proprietary GIS algorithm.
It never creates persisted setups, notifications, or demo orders.
"""
from __future__ import annotations

from datetime import datetime, timezone
import math
from typing import Any

from app.supply_demand import detect_supply_demand_zones


# Displayed top-down context is deliberately separate from the frames used by
# the Liquidity Delivery POI and execution-confirmation workflow.
CONTEXT_TIMEFRAMES = ("1M", "1w", "1d", "4h")
TIMEFRAMES = ("1w", "4h", "1h", "15m", "5m")
MIN_CANDLES = 40
MIN_ALIGNED = 3
MIN_ZONE_STRENGTH = 40.0
MAX_POI_DISTANCE_ATR = 0.75
MIN_TARGET_R = 1.0
MAX_TARGETS = 4


def _finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _bars(candles: list[dict[str, Any]]) -> list[dict[str, float]]:
    """Accept only well-formed completed candles; sort and deduplicate timestamps."""
    by_time: dict[int, dict[str, float]] = {}
    for candle in candles or []:
        if candle.get("closed") is False or candle.get("complete") is False:
            continue
        try:
            stamp = int(candle["time"])
            opening, high, low, close = (
                float(candle[key]) for key in ("open", "high", "low", "close")
            )
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if stamp < 0 or not all(math.isfinite(value) and value > 0 for value in (opening, high, low, close)):
            continue
        if high < max(opening, close, low) or low > min(opening, close):
            continue
        by_time[stamp] = {
            "time": float(stamp), "open": opening, "high": high,
            "low": low, "close": close,
        }
    return [by_time[key] for key in sorted(by_time)]


def _atr(bars: list[dict[str, float]], period: int = 14) -> float:
    if len(bars) < period + 1:
        return 0.0
    ranges = []
    for previous, current in zip(bars, bars[1:]):
        ranges.append(max(
            current["high"] - current["low"],
            abs(current["high"] - previous["close"]),
            abs(current["low"] - previous["close"]),
        ))
    value = sum(ranges[-period:]) / period
    return value if math.isfinite(value) and value > 0 else 0.0


def _confirmed_pivots(
    bars: list[dict[str, float]], left: int = 2, right: int = 2,
) -> dict[str, list[dict[str, float]]]:
    """A pivot is visible only after its right-side confirmation candles exist."""
    highs: list[dict[str, float]] = []
    lows: list[dict[str, float]] = []
    for index in range(left, len(bars) - right):
        window = bars[index-left:index+right+1]
        high, low = bars[index]["high"], bars[index]["low"]
        if all(high > item["high"] for offset, item in enumerate(window) if offset != left):
            highs.append({"price": high, "time": bars[index]["time"]})
        if all(low < item["low"] for offset, item in enumerate(window) if offset != left):
            lows.append({"price": low, "time": bars[index]["time"]})
    return {"highs": highs, "lows": lows}


def _structure(bars: list[dict[str, float]]) -> dict[str, Any]:
    pivots = _confirmed_pivots(bars)
    highs, lows = pivots["highs"], pivots["lows"]
    bias = "RANGE"
    if len(highs) >= 2 and len(lows) >= 2:
        higher_highs = highs[-1]["price"] > highs[-2]["price"]
        higher_lows = lows[-1]["price"] > lows[-2]["price"]
        lower_highs = highs[-1]["price"] < highs[-2]["price"]
        lower_lows = lows[-1]["price"] < lows[-2]["price"]
        if higher_highs and higher_lows:
            bias = "BULLISH"
        elif lower_highs and lower_lows:
            bias = "BEARISH"

    last_close = bars[-1]["close"] if bars else None
    last_high = highs[-1]["price"] if highs else None
    last_low = lows[-1]["price"] if lows else None
    bullish_break = last_close is not None and last_high is not None and last_close > last_high
    bearish_break = last_close is not None and last_low is not None and last_close < last_low
    if bullish_break:
        event = "BULLISH_CHOCH" if bias == "BEARISH" else "BULLISH_BOS"
    elif bearish_break:
        event = "BEARISH_CHOCH" if bias == "BULLISH" else "BEARISH_BOS"
    else:
        event = None
    return {
        "bias": bias, "event": event,
        "swing_high": last_high, "swing_low": last_low,
        "pivots": pivots,
    }


def _liquidity_pools(
    bars: list[dict[str, float]], *, direction: str, current_price: float, atr: float,
) -> list[dict[str, Any]]:
    """Cluster confirmed external swing points on the target side of price."""
    if direction not in {"BUY", "SELL"} or atr <= 0:
        return []
    # Use a recent but meaningful higher-timeframe window for external pools.
    pivots = _confirmed_pivots(bars[-120:])
    chosen = pivots["highs"] if direction == "BUY" else pivots["lows"]
    candidates = [
        item for item in chosen
        if (item["price"] > current_price if direction == "BUY" else item["price"] < current_price)
    ]
    tolerance = max(atr * 0.12, current_price * 1e-7)
    candidates.sort(key=lambda item: item["price"])
    groups: list[list[dict[str, float]]] = []
    for pivot in candidates:
        if not groups or pivot["price"] - groups[-1][0]["price"] > tolerance:
            groups.append([pivot])
        else:
            groups[-1].append(pivot)

    pools = []
    for group in groups:
        lower = min(item["price"] for item in group)
        upper = max(item["price"] for item in group)
        level = sum(item["price"] for item in group) / len(group)
        pools.append({
            "side": "BUY_SIDE_LIQUIDITY" if direction == "BUY" else "SELL_SIDE_LIQUIDITY",
            "lower": round(lower, 10), "upper": round(upper, 10),
            "level": round(level, 10), "pivot_count": len(group),
            "pool_type": "EQUAL_HIGHS" if direction == "BUY" and len(group) >= 2 else
                         "EQUAL_LOWS" if direction == "SELL" and len(group) >= 2 else
                         "SWING_HIGH" if direction == "BUY" else "SWING_LOW",
            "first_seen": min(item["time"] for item in group),
            "last_seen": max(item["time"] for item in group),
            "distance": round(abs(level - current_price), 10),
        })
    pools.sort(key=lambda pool: pool["distance"])
    return pools


def _find_poi(
    frames: dict[str, list[dict[str, float]]],
    *, direction: str, current_price: float,
) -> tuple[dict[str, Any] | None, float | None]:
    """Use a confirmed, active matching S/D zone as the visible POI proxy."""
    zone_side = "supply" if direction == "SELL" else "demand"
    for timeframe in ("1h", "4h"):
        bars = frames.get(timeframe) or []
        atr = _atr(bars)
        if atr <= 0:
            continue
        detected = detect_supply_demand_zones(
            bars, atr=atr, left=3, right=3, tolerance_atr=0.35,
        )
        zones = [
            zone for zone in detected.get(zone_side, [])
            if not zone.get("invalidated")
            and _finite(zone.get("strength_score"))
            and float(zone["strength_score"]) >= MIN_ZONE_STRENGTH
            and _finite(zone.get("lower")) and _finite(zone.get("upper"))
            and float(zone["upper"]) >= float(zone["lower"])
        ]
        if not zones:
            continue

        def distance(zone: dict[str, Any]) -> float:
            low, high = float(zone["lower"]), float(zone["upper"])
            if low <= current_price <= high:
                return 0.0
            return min(abs(current_price - low), abs(current_price - high))

        zone = min(zones, key=distance)
        distance_atr = distance(zone) / atr
        if distance_atr > MAX_POI_DISTANCE_ATR:
            continue
        poi = {
            "type": "CONFIRMED_SUPPLY_ZONE" if direction == "SELL" else "CONFIRMED_DEMAND_ZONE",
            "source_timeframe": timeframe,
            "lower": float(zone["lower"]), "upper": float(zone["upper"]),
            "midpoint": float(zone["midpoint"]),
            "strength_score": float(zone["strength_score"]),
            "pivot_count": int(zone.get("pivot_count") or 0),
            "touch_count": int(zone.get("touch_count") or 0),
            "freshness": zone.get("freshness"),
            "zone_status": zone.get("zone_status"),
            "distance_atr": round(distance_atr, 4),
            "method_note": "TradeSight confirmed supply/demand zone used as a POI proxy; the screenshots do not identify the original GIS POI type.",
        }
        return poi, atr
    return None, None


def _poi_trigger(
    bars: list[dict[str, float]], poi: dict[str, Any], direction: str, atr_5m: float,
) -> dict[str, Any]:
    """Require a recent POI revisit and a completed 5M rejection/structure trigger."""
    if len(bars) < 20 or atr_5m <= 0:
        return {"confirmed": False, "reason": "Insufficient 5M history for POI execution confirmation."}
    zone_low, zone_high = float(poi["lower"]), float(poi["upper"])
    tolerance = atr_5m * 0.15
    recent = bars[-4:]
    touched = any(
        bar["low"] <= zone_high + tolerance and bar["high"] >= zone_low - tolerance
        for bar in recent
    )
    last = bars[-1]
    candle_range = last["high"] - last["low"]
    body_ratio = abs(last["close"] - last["open"]) / candle_range if candle_range > 0 else 0.0
    close_location = (last["close"] - last["low"]) / candle_range if candle_range > 0 else 0.5
    if direction == "SELL":
        rejection = (
            touched and last["high"] >= zone_low - tolerance
            and last["close"] < last["open"] and last["close"] < float(poi["midpoint"])
            and body_ratio >= 0.25 and close_location <= 0.45
        )
        prior_high = max(bar["high"] for bar in bars[-11:-1])
        sweep_reclaim = last["high"] > prior_high and last["close"] < prior_high
        event = _structure(bars)["event"]
        structure_confirmation = event in {"BEARISH_BOS", "BEARISH_CHOCH"}
        reason = "5M supply-POI rejection with buy-side sweep/reclaim or bearish structure break."
    else:
        rejection = (
            touched and last["low"] <= zone_high + tolerance
            and last["close"] > last["open"] and last["close"] > float(poi["midpoint"])
            and body_ratio >= 0.25 and close_location >= 0.55
        )
        prior_low = min(bar["low"] for bar in bars[-11:-1])
        sweep_reclaim = last["low"] < prior_low and last["close"] > prior_low
        event = _structure(bars)["event"]
        structure_confirmation = event in {"BULLISH_BOS", "BULLISH_CHOCH"}
        reason = "5M demand-POI rejection with sell-side sweep/reclaim or bullish structure break."
    confirmed = rejection and (sweep_reclaim or structure_confirmation)
    trigger_kind = (
        "LIQUIDITY_SWEEP_RECLAIM" if sweep_reclaim else
        event if structure_confirmation else None
    )
    return {
        "confirmed": confirmed,
        "poi_revisited": touched,
        "rejection_candle": rejection,
        "liquidity_sweep_reclaim": sweep_reclaim,
        "structure_event": event,
        "trigger": trigger_kind,
        "body_ratio": round(body_ratio, 4),
        "close_location": round(close_location, 4),
        "reason": reason if confirmed else
                  "Waiting for a completed 5M rejection and liquidity reclaim or directional BOS/CHoCH after the POI revisit.",
    }


def _quote_is_fresh(quote: dict[str, Any], now: datetime) -> tuple[bool, str]:
    if str(quote.get("status") or "").upper() != "LIVE":
        return False, "A live market quote is required."
    try:
        stamp = datetime.fromisoformat(str(quote.get("updated_at") or "").replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        age = (now - stamp.astimezone(timezone.utc)).total_seconds()
        bid, ask = float(quote["bid"]), float(quote["ask"])
        spread = float(quote["spread"])
    except (TypeError, ValueError, KeyError, OverflowError):
        return False, "Live bid, ask, spread and quote timestamp must all be available."
    if age < -5 or age > 60:
        return False, "The live quote is stale or has a future timestamp."
    if not all(math.isfinite(value) and value > 0 for value in (bid, ask, spread)) or ask < bid:
        return False, "The executable quote or spread is invalid."
    if not math.isclose(ask - bid, spread, rel_tol=0.10, abs_tol=1e-9):
        return False, "The reported spread does not match the live bid/ask."
    return True, ""


def _watching(reason: str, *, base: dict[str, Any] | None = None) -> dict[str, Any]:
    result = dict(base or {})
    result.update({
        "model": "LIQUIDITY_DELIVERY_RESEARCH_V1",
        "research_only": True, "execution_enabled": False,
        "status": "WATCHING", "side": result.get("side"),
        "entry": None, "stop_loss": None,
        "take_profits": [], "rr": [], "pending_conditions": [reason],
    })
    result.setdefault("reasons", [])
    return result


def analyze_liquidity_delivery(
    *,
    symbol: str,
    candles_by_timeframe: dict[str, list[dict[str, Any]]],
    timeframe_statuses: dict[str, str],
    quote: dict[str, Any],
    now: datetime | None = None,
    market_open: bool = True,
) -> dict[str, Any]:
    """Build the best available structural map while keeping execution gates strict.

    Missing 5M or sibling feeds must block a complete research candidate, but
    they must not erase valid higher-timeframe structure, liquidity objectives,
    POI context or a clearly labelled historical reference price.
    """
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(timezone.utc)
    now_ts = now.timestamp()
    all_timeframes = tuple(dict.fromkeys((*CONTEXT_TIMEFRAMES, *TIMEFRAMES)))
    frames = {tf: _bars(candles_by_timeframe.get(tf) or []) for tf in all_timeframes}
    timeframe_seconds = {
        "1w": 604800, "4h": 14400, "1h": 3600, "15m": 900, "5m": 300,
    }

    result: dict[str, Any] = {
        "model": "LIQUIDITY_DELIVERY_RESEARCH_V1",
        "label": "Liquidity Delivery · GIS-style reconstruction",
        "research_only": True, "execution_enabled": False,
        "persisted_to_setup_history": False,
        "sends_notifications": False,
        "demo_eligible": False,
        "symbol": str(symbol).upper(),
        "analysis_time": now.isoformat(),
        "status": "WAITING_FOR_DATA",
        "side": None,
        "timeframe_alignment": {},
        "data_coverage": {
            "minimum_candles_per_timeframe": MIN_CANDLES,
            "available_timeframes": [],
            "usable_timeframes": [],
            "missing_timeframes": [],
            "candle_counts": {},
        },
        "primary_dol": None, "secondary_dol": None,
        "poi": None, "confirmation": None,
        "entry": None, "stop_loss": None,
        "take_profits": [], "rr": [],
        "reasons": [],
        "pending_conditions": [],
        "method_note": (
            "Reconstructed from the visible workflow: higher-timeframe map → liquidity objectives → "
            "POI revisit → lower-timeframe confirmation. This is not verified as the source trader's exact proprietary GIS rules."
        ),
    }

    # Derive the four displayed higher-timeframe context readings separately
    # from the five operational frames used by the POI/confirmation workflow.
    alignment: dict[str, dict[str, Any]] = {}
    for tf in CONTEXT_TIMEFRAMES:
        feed_status = str(timeframe_statuses.get(tf) or "OFFLINE").upper()
        bars = frames[tf]
        enough_history = len(bars) >= MIN_CANDLES
        trend = _structure(bars)["bias"] if enough_history else "UNKNOWN"
        alignment[tf] = {
            "trend": trend,
            "status": feed_status if enough_history else "INSUFFICIENT",
            "candles": len(bars),
            "required_candles": MIN_CANDLES,
        }

    # Only these operational frames gate POI detection and 5M confirmation.
    # Monthly/daily context rows add market direction context but do not replace
    # the strategy's established 1W/4H/1H/15M/5M analysis requirements.
    missing: list[str] = []
    trends: dict[str, str] = {}
    available: list[str] = []
    usable: list[str] = []
    for tf in TIMEFRAMES:
        feed_status = str(timeframe_statuses.get(tf) or "OFFLINE").upper()
        bars = frames[tf]
        enough_history = len(bars) >= MIN_CANDLES
        trend = _structure(bars)["bias"] if enough_history else "UNKNOWN"
        trends[tf] = trend
        if enough_history:
            usable.append(tf)
        if enough_history and feed_status == "LIVE":
            available.append(tf)
        if feed_status != "LIVE" or not enough_history:
            missing.append(tf)

    result["timeframe_alignment"] = alignment
    result["data_coverage"] = {
        "minimum_candles_per_timeframe": MIN_CANDLES,
        "available_timeframes": available,
        "usable_timeframes": usable,
        "missing_timeframes": missing,
        "candle_counts": {tf: len(frames[tf]) for tf in TIMEFRAMES},
    }

    # Use the verified live quote when possible. Otherwise choose the freshest
    # completed bar from the available timeframe set, preferring 5M. The basis
    # and timeframe are explicit; this fallback can never certify an entry.
    quote = quote or {}
    quote_ok, quote_reason = _quote_is_fresh(quote, now)
    quote_price = quote.get("price")
    if quote_ok and (not _finite(quote_price) or float(quote_price) <= 0):
        quote_ok = False
        quote_reason = "The live quote price is invalid."

    reference_price: float | None = None
    reference_timeframe: str | None = None
    if quote_ok:
        reference_price = float(quote_price)
        result["price_basis"] = "LIVE_QUOTE"
        result["quote_status"] = "LIVE"
    else:
        completed_references: list[tuple[int, str, float]] = []
        for tf in TIMEFRAMES:
            if not frames[tf]:
                continue
            latest_bar = frames[tf][-1]
            close_time = int(latest_bar["time"]) + timeframe_seconds[tf]
            if close_time <= now_ts:
                completed_references.append((close_time, tf, float(latest_bar["close"])))
        if completed_references:
            _, reference_timeframe, reference_price = max(
                completed_references, key=lambda item: item[0],
            )
            result["price_basis"] = f"LAST_COMPLETED_{reference_timeframe.upper()}_CLOSE"
        result["quote_status"] = "STALE_OR_OFFLINE"

    if reference_price is not None and _finite(reference_price) and reference_price > 0:
        result["reference_price"] = round(float(reference_price), 10)
        result["reference_timeframe"] = reference_timeframe
        if not quote_ok:
            result["reasons"].append(
                f"Using the last completed {reference_timeframe.upper()} close as a research reference because {quote_reason.lower()} "
                "This is not a live or executable broker price."
            )
    else:
        result["pending_conditions"].append(
            "No valid live quote or completed candle close is available for a research reference price."
        )

    if not market_open:
        result["status"] = "MARKET_CLOSED"
        result["context_only"] = True
        result["pending_conditions"].insert(
            0, "Market session is closed; structural readings are historical context only."
        )
        return result

    # 1W sets directional intent. If it is unavailable, retain all the
    # timeframe readings and reference price, but do not guess a direction.
    weekly = trends["1w"]
    if "1w" in missing:
        result["status"] = "WAITING_FOR_DATA"
        result["context_only"] = True
        result["pending_conditions"].append(
            "Fresh completed 1W data is required before its directional bias can be used."
        )
        return result
    if weekly not in {"BULLISH", "BEARISH"}:
        result["status"] = "WAITING_FOR_DATA" if "1w" in missing else "WATCHING"
        result["context_only"] = True
        result["pending_conditions"].append(
            "A directional 1W structure is required before mapping directional liquidity objectives."
        )
        return result

    direction = "BUY" if weekly == "BULLISH" else "SELL"
    result["side"] = direction

    if reference_price is None:
        result["status"] = "WAITING_FOR_DATA"
        result["pending_conditions"].append(
            "A valid live quote or completed candle close is required before DOL levels can be placed."
        )
        return result

    # Map the 4H liquidity objectives as soon as the 4H history is usable.
    # This is independent of 1H/15M/5M readiness and therefore remains visible
    # while lower-timeframe feeds recover.
    if len(frames["4h"]) < MIN_CANDLES:
        result["status"] = "WAITING_FOR_DATA"
        result["pending_conditions"].append(
            f"4H liquidity mapping needs at least {MIN_CANDLES} completed candles; "
            f"received {len(frames['4h'])}."
        )
        return result

    atr_4h = _atr(frames["4h"])
    if atr_4h <= 0:
        result["status"] = "WATCHING"
        result["pending_conditions"].append(
            "4H true-range volatility is unavailable for the liquidity map."
        )
        return result

    pools = _liquidity_pools(
        frames["4h"], direction=direction, current_price=float(reference_price), atr=atr_4h,
    )
    if len(pools) < 2:
        result["status"] = "WATCHING"
        result["pending_conditions"].append(
            "Need at least two confirmed external liquidity objectives beyond the research reference price."
        )
        return result

    primary, secondary = pools[0], pools[1]
    result["primary_dol"] = primary
    result["secondary_dol"] = secondary
    result["reasons"].append(
        f"Primary draw on liquidity: {primary['pool_type'].replace('_', ' ').lower()} at {primary['level']:g}."
    )
    result["reasons"].append(
        f"Secondary draw on liquidity: {secondary['pool_type'].replace('_', ' ').lower()} at {secondary['level']:g}."
    )

    # Do not require 1H agreement to display a valid 4H liquidity map. It is,
    # however, mandatory before the model can continue toward a POI/candidate.
    four_hour = trends["4h"]
    one_hour = trends["1h"]
    if four_hour != weekly or one_hour != weekly:
        result["status"] = "WAITING_FOR_DATA" if ("4h" in missing or "1h" in missing) else "WATCHING"
        result["context_only"] = True
        result["pending_conditions"].append(
            f"Need 1W, 4H and 1H structural agreement; current readings are 1W {weekly}, "
            f"4H {four_hour}, 1H {one_hour}."
        )
        if missing:
            result["pending_conditions"].append(
                "Waiting for fresh completed candles on: " + ", ".join(tf.upper() for tf in missing) + "."
            )
        return result

    aligned = sum(1 for trend in trends.values() if trend == weekly)
    result["reasons"].append(
        f"Top-down structural bias: 1W, 4H and 1H agree {weekly.lower()}."
    )
    result["reasons"].append(
        f"Timeframe confluence: {aligned}/5 completed frames agree with the directional bias."
    )

    poi, poi_atr = _find_poi(
        frames, direction=direction, current_price=float(reference_price),
    )
    if poi is None or poi_atr is None:
        result["status"] = "WAITING_FOR_DATA" if ("1h" in missing or "4h" in missing) else "WATCHING"
        result["pending_conditions"].append(
            "No active matching 1H/4H supply-demand POI of sufficient strength is near the research reference price."
        )
        if missing:
            result["pending_conditions"].append(
                "Waiting for fresh completed candles on: " + ", ".join(tf.upper() for tf in missing) + "."
            )
        return result

    result["poi"] = poi
    result["reasons"].append(
        f"POI mapped from confirmed {poi['source_timeframe'].upper()} {poi['type'].replace('_', ' ').lower()}."
    )

    # Partial analysis is intentionally visible, but no 5M confirmation or
    # four-target candidate is allowed until every required feed is fresh.
    if missing:
        result["status"] = "WAITING_FOR_DATA"
        result["context_only"] = True
        result["confirmation"] = {
            "confirmed": False,
            "poi_revisited": False,
            "trigger": None,
            "reason": (
                "5M execution confirmation is waiting for fresh completed candles."
                if "5m" in missing else
                "Execution confirmation is paused until all five timeframe feeds are fresh."
            ),
        }
        result["pending_conditions"].append(
            "Delivery calculation is waiting for fresh completed candles (minimum "
            f"{MIN_CANDLES} per timeframe) on: {', '.join(tf.upper() for tf in missing)}."
        )
        return result

    atr_15m = _atr(frames["15m"])
    atr_5m = _atr(frames["5m"])
    if min(atr_15m, atr_5m) <= 0:
        return _watching(
            "True-range volatility is unavailable for the 15M stop buffer or 5M confirmation.",
            base=result,
        )

    confirmation = _poi_trigger(frames["5m"], poi, direction, atr_5m)
    result["confirmation"] = confirmation
    if not confirmation["poi_revisited"]:
        return _watching(
            "Price has not revisited the mapped POI on a recent completed 5M candle.",
            base=result,
        )
    if not confirmation["confirmed"]:
        return _watching(confirmation["reason"], base=result)

    entry = float(quote["ask"] if direction == "BUY" else quote["bid"]) if quote_ok else float(reference_price)
    observed_spread = float(quote["spread"]) if quote_ok else 0.0
    buffer = max(atr_15m * 0.15, observed_spread * 2.0)
    stop = float(poi["lower"]) - buffer if direction == "BUY" else float(poi["upper"]) + buffer
    risk = abs(entry - stop)
    if not math.isfinite(risk) or risk <= 0:
        return _watching("POI-based stop is invalid relative to the research reference price.", base=result)
    if quote_ok and risk < observed_spread * 2.0:
        return _watching("Stop distance is too small relative to the live spread.", base=result)

    raw_targets: list[float] = []
    for pool in (primary, secondary):
        near_edge = pool["lower"] if direction == "BUY" else pool["upper"]
        far_edge = pool["upper"] if direction == "BUY" else pool["lower"]
        for target in (near_edge, far_edge):
            target = float(target)
            directionally_valid = target > entry if direction == "BUY" else target < entry
            if directionally_valid and (
                not raw_targets
                or abs(target - raw_targets[-1]) > max(abs(entry) * 1e-8, 1e-9)
            ):
                raw_targets.append(target)
    raw_targets.sort(reverse=direction == "SELL")
    if len(raw_targets) < MAX_TARGETS:
        return _watching(
            f"The mapped DOL pools do not provide {MAX_TARGETS} distinct forward targets yet.",
            base=result,
        )

    reward_distances = [
        (target - entry) if direction == "BUY" else (entry - target)
        for target in raw_targets[:MAX_TARGETS]
    ]
    rrs = [round(distance / risk, 2) for distance in reward_distances]
    if not rrs or rrs[0] < MIN_TARGET_R:
        return _watching(
            "Primary DOL is too close to provide at least 1R after the POI-based stop.",
            base=result,
        )
    if any(distance <= 0 for distance in reward_distances):
        return _watching(
            "A mapped DOL target is not in the trade direction.",
            base=result,
        )

    result.update({
        "status": "RESEARCH_CANDIDATE",
        "entry": round(entry, 10),
        "stop_loss": round(stop, 10),
        "take_profits": [round(value, 10) for value in raw_targets[:MAX_TARGETS]],
        "rr": rrs,
        "entry_timeframe": "5m",
        "price_basis": "LIVE_QUOTE" if quote_ok else "LAST_COMPLETED_5M_CLOSE",
        "stop_method": "Beyond the far POI boundary plus a 15M ATR buffer (minimum two spreads when a live quote is available).",
        "reasons": result["reasons"] + [
            confirmation["reason"],
            "Targets are mapped to the primary and secondary 4H liquidity pools.",
        ],
        "pending_conditions": [],
        "signal_time": datetime.fromtimestamp(
            frames["5m"][-1]["time"], timezone.utc,
        ).isoformat(),
    })
    return result
