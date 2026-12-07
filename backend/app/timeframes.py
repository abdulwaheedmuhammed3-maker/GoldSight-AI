"""Timeframe conversion helpers for provider candles."""
from __future__ import annotations

import math
from typing import Any


def aggregate_15m_to_45m(candles: list[dict[str, Any]], limit: int = 240) -> list[dict[str, Any]]:
    """Aggregate only complete, aligned groups of three valid 15m candles."""
    buckets: dict[int, list[dict[str, Any]]] = {}
    for candle in candles:
        try:
            raw_stamp = candle["time"]
            if isinstance(raw_stamp, bool) or not isinstance(raw_stamp, (int, float)):
                continue
            if not math.isfinite(raw_stamp) or not float(raw_stamp).is_integer():
                continue
            stamp = int(raw_stamp)
            if stamp < 0 or stamp % 900 != 0:
                continue
            buckets.setdefault((stamp // 2700) * 2700, []).append(candle)
        except (KeyError, TypeError, ValueError, OverflowError):
            continue

    result: list[dict[str, Any]] = []
    for start in sorted(buckets):
        rows = sorted(buckets[start], key=lambda row: int(row["time"]))
        try:
            if [int(row["time"]) for row in rows] != [start, start + 900, start + 1800]:
                continue
            bars = []
            for row in rows:
                raw_values = (row["open"], row["high"], row["low"], row["close"], row.get("volume", 0))
                if any(isinstance(value, bool) for value in raw_values):
                    raise ValueError("Boolean candle values are invalid.")
                opening, high, low, close, volume = (float(value) for value in raw_values)
                if (
                    not all(math.isfinite(value) for value in (opening, high, low, close, volume))
                    or min(opening, high, low, close) <= 0 or volume < 0
                    or high < max(opening, close, low) or low > min(opening, close, high)
                ):
                    raise ValueError("Invalid OHLCV geometry.")
                bars.append({"open": opening, "high": high, "low": low, "close": close, "volume": volume})
            bar: dict[str, Any] = {
                "time": start, "open": bars[0]["open"],
                "high": max(x["high"] for x in bars),
                "low": min(x["low"] for x in bars),
                "close": bars[-1]["close"],
                "volume": sum(x["volume"] for x in bars),
            }
            if any("closed" in row for row in rows):
                bar["closed"] = all(row.get("closed") is True for row in rows)
            result.append(bar)
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    return result[-limit:] if limit > 0 else []


def aggregate_aligned_timeframe(
    candles: list[dict[str, Any]],
    source_timeframe: str,
    target_timeframe: str,
    limit: int = 240,
    now_ts: int | None = None,
) -> list[dict[str, Any]]:
    """Build target OHLC candles only from complete, real source-candle groups.

    Fixed-duration targets are UTC-aligned and require every source interval.
    Monthly targets use completed calendar months built from daily source bars.
    Missing source candles are omitted rather than filled with synthetic prices.
    """
    from datetime import datetime, timezone
    from calendar import monthrange

    source_seconds = {
        "1m": 60, "5m": 300, "15m": 900, "30m": 1800,
        "1h": 3600, "2h": 7200, "4h": 14400, "1d": 86400,
    }.get(source_timeframe)
    target_seconds = {
        "30m": 1800, "2h": 7200,
    }.get(target_timeframe)
    current_ts = int(now_ts if now_ts is not None else datetime.now(timezone.utc).timestamp())

    if target_timeframe == "1M":
        if source_timeframe != "1d":
            raise ValueError("Monthly candles require daily source candles.")
        buckets: dict[int, list[dict[str, Any]]] = {}
        for candle in candles:
            try:
                stamp = int(candle["time"])
                dt = datetime.fromtimestamp(stamp, timezone.utc)
                start = datetime(dt.year, dt.month, 1, tzinfo=timezone.utc)
                days = monthrange(dt.year, dt.month)[1]
                end = start.replace(day=1)
                if dt.month == 12:
                    end = datetime(dt.year + 1, 1, 1, tzinfo=timezone.utc)
                else:
                    end = datetime(dt.year, dt.month + 1, 1, tzinfo=timezone.utc)
                bucket = int(start.timestamp())
                if int(end.timestamp()) <= current_ts:
                    buckets.setdefault(bucket, []).append(candle)
            except (KeyError, TypeError, ValueError, OverflowError, OSError):
                continue
    else:
        if source_seconds is None or target_seconds is None or target_seconds % source_seconds:
            raise ValueError(f"Cannot aggregate {source_timeframe} into {target_timeframe}.")
        buckets = {}
        for candle in candles:
            try:
                raw_stamp = candle["time"]
                if isinstance(raw_stamp, bool) or not isinstance(raw_stamp, (int, float)):
                    continue
                if not math.isfinite(raw_stamp) or not float(raw_stamp).is_integer():
                    continue
                stamp = int(raw_stamp)
                if stamp < 0 or stamp % source_seconds != 0:
                    continue
                buckets.setdefault((stamp // target_seconds) * target_seconds, []).append(candle)
            except (KeyError, TypeError, ValueError, OverflowError):
                continue

    result: list[dict[str, Any]] = []
    for start, rows_unsorted in sorted(buckets.items()):
        rows = sorted(rows_unsorted, key=lambda row: int(row["time"]))
        try:
            if target_timeframe != "1M":
                expected = list(range(start, start + target_seconds, source_seconds))
                if [int(row["time"]) for row in rows] != expected:
                    continue
            else:
                # BiQuote marks only completed source bars as data; a completed month
                # needs at least two real daily candles to avoid emitting an empty bar.
                if len(rows) < 2:
                    continue

            bars = []
            for row in rows:
                raw_values = (row["open"], row["high"], row["low"], row["close"], row.get("volume", 0))
                if any(isinstance(value, bool) for value in raw_values):
                    raise ValueError("Boolean candle values are invalid.")
                opening, high, low, close, volume = (float(value) for value in raw_values)
                if (
                    not all(math.isfinite(value) for value in (opening, high, low, close, volume))
                    or min(opening, high, low, close) <= 0 or volume < 0
                    or high < max(opening, close, low) or low > min(opening, close, high)
                ):
                    raise ValueError("Invalid OHLCV geometry.")
                bars.append({"open": opening, "high": high, "low": low, "close": close, "volume": volume})

            bar: dict[str, Any] = {
                "time": start,
                "open": bars[0]["open"],
                "high": max(item["high"] for item in bars),
                "low": min(item["low"] for item in bars),
                "close": bars[-1]["close"],
                "volume": sum(item["volume"] for item in bars),
            }
            if any("closed" in row for row in rows):
                bar["closed"] = all(row.get("closed") is True for row in rows)
            result.append(bar)
        except (KeyError, TypeError, ValueError, OverflowError):
            continue

    return result[-max(0, int(limit)):] if limit > 0 else []
