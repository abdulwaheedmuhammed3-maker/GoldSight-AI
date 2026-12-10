"""Live market adapters and transparent rule-based signal analysis.

Quotes and candles are fetched through configured API providers. No local
trading-terminal connection or synthetic price/candle generation is used.
"""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
from typing import Any
import json
import gzip
import math
import os
import urllib.error
import urllib.parse
import urllib.request
import time
from threading import BoundedSemaphore, Lock
from time import monotonic

from .supply_demand import detect_supply_demand_zones
from .timeframes import aggregate_aligned_timeframe

TIMEFRAME_SECONDS = {
    "1m": 60, "5m": 300, "15m": 900, "30m": 1800, "45m": 2700,
    "1h": 3600, "2h": 7200, "4h": 14400, "1d": 86400,
    "1w": 604800, "1M": 2678400,
}
BINANCE_INTERVAL = {
    "1m": "1m", "5m": "5m", "15m": "15m", "30m": "30m",
    "1h": "1h", "2h": "2h", "4h": "4h", "1d": "1d",
    "1w": "1w", "1M": "1M",
}
BINANCE_REST_HOSTS = ("https://api.binance.com", "https://data-api.binance.vision")
BINANCE_HOST_CACHE_SECONDS = 900.0
_BINANCE_HOST_CACHE_LOCK = Lock()
_BINANCE_HOST_CACHE: dict[str, tuple[float, str]] = {}
PROVIDER_AUTH_FAILURE_COOLDOWN_SECONDS = 900.0
_PROVIDER_AUTH_FAILURE_LOCK = Lock()
_PROVIDER_AUTH_FAILURES: dict[tuple[str, str], float] = {}


def _remember_provider_auth_failure(symbol: str, provider: str, error: Exception) -> None:
    """Temporarily bypass a provider after a hard authentication rejection."""
    if provider != "exness" or symbol != "BTCUSD":
        return
    message = str(error).upper()
    if "HTTP 401" not in message and "HTTP 403" not in message and "AUTH_INVALID_API_KEY" not in message and "AUTH_INVALID_SIGNATURE" not in message:
        return
    with _PROVIDER_AUTH_FAILURE_LOCK:
        _PROVIDER_AUTH_FAILURES[(symbol, provider)] = monotonic() + PROVIDER_AUTH_FAILURE_COOLDOWN_SECONDS


def _provider_auth_failure_active(symbol: str, provider: str) -> bool:
    key = (symbol, provider)
    with _PROVIDER_AUTH_FAILURE_LOCK:
        until = _PROVIDER_AUTH_FAILURES.get(key)
        if until is None:
            return False
        if monotonic() >= until:
            _PROVIDER_AUTH_FAILURES.pop(key, None)
            return False
        return True


# The recorder scans several symbols, and each 5m analysis fetches up to four
# timeframes. Permit moderate parallelism while keeping a process-wide ceiling
# on provider calls; the setting is bounded to avoid unrestrained fan-out.
try:
    _configured_market_fetch_concurrency = int(os.getenv("MARKET_FETCH_MAX_CONCURRENCY", "3"))
except ValueError:
    _configured_market_fetch_concurrency = 3
# Keep provider fan-out modest on the 0.15-vCPU production instance. A stale
# higher environment override is clamped rather than reintroducing a request burst.
MARKET_FETCH_MAX_CONCURRENCY = max(1, min(4, _configured_market_fetch_concurrency))
MARKET_FETCH_SEMAPHORE = BoundedSemaphore(MARKET_FETCH_MAX_CONCURRENCY)

# OANDA account instrument metadata changes rarely; cache the account catalogue
# so every candle/quote request does not spend another round-trip listing it.
OANDA_INSTRUMENT_CACHE_SECONDS = 900.0
_OANDA_INSTRUMENT_CACHE_LOCK = Lock()
_OANDA_INSTRUMENT_CACHE: dict[tuple[str, str], tuple[float, frozenset[str]]] = {}

# Parallel timeframe fetches share one short-lived, validated SiftingIO quote.
# The cache is deliberately brief; signal eligibility still enforces its own 60s age limit.
SIFTINGIO_QUOTE_CACHE_SECONDS = 5.0
_SIFTINGIO_QUOTE_CACHE_LOCK = Lock()
_SIFTINGIO_QUOTE_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
# Public alias retained for regression tests and cache inspection.
SIFTINGIO_QUOTE_CACHE = _SIFTINGIO_QUOTE_CACHE


def _siftingio_cache_clock() -> float:
    """Monotonic clock isolated so cache expiry can be tested deterministically."""
    return monotonic()


class MarketUnavailable(RuntimeError):
    pass


def _quote_midpoint_spread(bid: float, ask: float, provider: str) -> tuple[float, float]:
    """Calculate quote midpoint and spread only when derived values stay finite."""
    midpoint = (bid + ask) / 2
    spread = ask - bid
    if not math.isfinite(midpoint) or not math.isfinite(spread):
        raise MarketUnavailable(f"{provider} quote midpoint or spread is non-finite.")
    return midpoint, spread


def _provider_price_digits(raw_price: Any, fallback: int = 2) -> int:
    """Return display precision from a provider's original price representation.

    OANDA publishes instrument-specific decimal precision as strings. Preserve
    that precision (including trailing zeros) instead of guessing by currency.
    Fall back safely when a provider omits its formatting metadata.
    """
    if isinstance(raw_price, bool) or raw_price is None:
        return fallback
    raw = str(raw_price).strip().lower()
    if not raw or "e" in raw:
        return fallback
    if "." not in raw:
        return 0
    fraction = raw.partition(".")[2]
    return len(fraction) if fraction.isdigit() else fallback


def _parse_quote_pair(raw_bid: Any, raw_ask: Any, provider: str) -> tuple[float, float]:
    """Parse and validate provider bid/ask fields without leaking parsing errors."""
    if isinstance(raw_bid, bool) or isinstance(raw_ask, bool):
        raise MarketUnavailable(f"{provider} returned an invalid bid/ask.")
    try:
        bid, ask = float(raw_bid), float(raw_ask)
    except (TypeError, ValueError, OverflowError) as exc:
        raise MarketUnavailable(f"{provider} returned an invalid bid/ask.") from exc
    if not math.isfinite(bid) or not math.isfinite(ask) or bid <= 0 or ask <= 0 or ask < bid:
        raise MarketUnavailable(f"{provider} returned an invalid bid/ask.")
    _quote_midpoint_spread(bid, ask, provider)
    return bid, ask


def _fresh_tracked_quote(
    symbol: str,
    provider_prefix: str,
    quote_types: set[str],
) -> dict[str, Any] | None:
    """Reuse only a fresh quote already validated by this symbol's live tracker.

    A failed, stale, mismatched-provider, or unrecognized quote never becomes a
    signal input; callers fall back to their normal provider quote request.
    """
    try:
        # Import lazily because market_data_manager itself imports this module.
        from app.market_data_manager import get_tracked_quote
        quote = get_tracked_quote(symbol)
    except Exception:
        return None
    if not isinstance(quote, dict) or str(quote.get("status") or "").upper() != "LIVE":
        return None
    if not str(quote.get("provider") or "").startswith(provider_prefix):
        return None
    if quote.get("quote_type") not in quote_types:
        return None
    stamp = quote.get("updated_at")
    if not isinstance(stamp, str) or not stamp.strip():
        return None
    try:
        parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None
        age = datetime.now(timezone.utc).timestamp() - parsed.timestamp()
        if not math.isfinite(age) or age < -5 or age > 60:
            return None
        bid, ask = _parse_quote_pair(quote.get("bid"), quote.get("ask"), provider_prefix)
    except (TypeError, ValueError, OverflowError):
        return None
    midpoint, spread = _quote_midpoint_spread(bid, ask, provider_prefix)
    return {
        **quote,
        "price": midpoint,
        "bid": bid,
        "ask": ask,
        "spread": spread,
        "quote_age_seconds": max(0.0, age),
    }


_NOW_TS_UNSET = object()


def _utc_iso(value: int | float) -> str:
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


def normalize_candles(candles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return unique valid OHLC candles in ascending timestamp order.

    Invalid price geometry and non-finite values are discarded before they can
    poison EMA, ATR, structure, or batch trend calculations. Latest duplicate
    valid candle wins.
    """
    by_time: dict[int, dict[str, Any]] = {}
    for candle in candles:
        try:
            raw_time = candle["time"]
            raw_prices = (candle["open"], candle["high"], candle["low"], candle["close"])
            raw_volume = candle.get("volume")
            # Python bool is an int subclass; reject booleans before numeric
            # conversion so malformed provider fields cannot become 1/1.0.
            if (
                isinstance(raw_time, bool)
                or any(isinstance(value, bool) for value in raw_prices)
                or isinstance(raw_volume, bool)
            ):
                continue
            if raw_volume is not None:
                volume = float(raw_volume)
                if not math.isfinite(volume) or volume < 0:
                    continue
            else:
                volume = None
            # Timestamps must be numeric epoch seconds. Reject strings and other
            # coercible objects instead of silently accepting provider corruption.
            if not isinstance(raw_time, (int, float)):
                continue
            if isinstance(raw_time, float) and (
                not math.isfinite(raw_time) or not raw_time.is_integer()
            ):
                continue
            stamp = int(raw_time)
            if stamp < 0:
                continue
            open_price, high, low, close = (float(value) for value in raw_prices)
            prices = (open_price, high, low, close)
            if not all(__import__("math").isfinite(value) and value > 0 for value in prices):
                continue
            if high < max(open_price, close, low) or low > min(open_price, close, high):
                continue
            normalized = dict(candle)
            normalized.update({
                "time": stamp, "open": open_price, "high": high,
                "low": low, "close": close,
                **({"volume": volume} if volume is not None else {}),
            })
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        by_time[stamp] = normalized
    return [by_time[stamp] for stamp in sorted(by_time)]

def aggregate_45m_candles(
    source_candles: list[dict[str, Any]],
    *,
    now_ts: float | None = None,
    limit: int = 1000,
) -> list[dict[str, Any]]:
    """Build exact 45m bars from aligned 15m provider bars; never invent missing intervals."""
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise MarketUnavailable("45m candle limit must be a positive integer.")
    now = datetime.now(timezone.utc).timestamp() if now_ts is None else now_ts
    if isinstance(now, bool) or not isinstance(now, (int, float)) or not math.isfinite(float(now)):
        raise MarketUnavailable("45m aggregation clock must be a finite timestamp.")

    source_seconds = TIMEFRAME_SECONDS["15m"]
    target_seconds = TIMEFRAME_SECONDS["45m"]
    grouped: dict[int, list[dict[str, Any]]] = {}
    for candle in normalize_candles(source_candles):
        stamp = int(candle["time"])
        bucket = (stamp // target_seconds) * target_seconds
        grouped.setdefault(bucket, []).append(candle)

    result: list[dict[str, Any]] = []
    for bucket, unsorted in sorted(grouped.items()):
        expected_count = min(
            target_seconds // source_seconds,
            math.floor((float(now) - bucket) / source_seconds) + 1,
        )
        if expected_count <= 0:
            continue
        expected_times = [bucket + index * source_seconds for index in range(expected_count)]
        parts = sorted(unsorted, key=lambda item: int(item["time"]))
        if len(parts) != expected_count or any(
            int(part["time"]) != expected_times[index] for index, part in enumerate(parts)
        ):
            continue
        result.append({
            "time": bucket,
            "open": float(parts[0]["open"]),
            "high": max(float(part["high"]) for part in parts),
            "low": min(float(part["low"]) for part in parts),
            "close": float(parts[-1]["close"]),
            "volume": sum(float(part.get("volume", 0) or 0) for part in parts),
            "closed": (
                expected_count == target_seconds // source_seconds
                and all(part.get("closed") is not False for part in parts)
            ),
        })
    return result[-limit:]


def candle_close_timestamp(timestamp: int | float, timeframe: str) -> int:
    """Return the UTC close boundary, including calendar-month boundaries."""
    stamp = int(timestamp)
    if timeframe == "1M":
        opened = datetime.fromtimestamp(stamp, timezone.utc)
        next_month = (opened.replace(day=28) + timedelta(days=4)).replace(day=1)
        return int(next_month.timestamp())
    seconds = TIMEFRAME_SECONDS.get(timeframe)
    if seconds is None:
        raise MarketUnavailable(f"Unsupported timeframe for candle close: {timeframe}.")
    return stamp + seconds


def completed_candles(
    candles: list[dict[str, Any]],
    timeframe: str,
    now_ts: float | None | object = _NOW_TS_UNSET,
) -> list[dict[str, Any]]:
    """Select bars whose full timeframe has elapsed; never treat future bars as closed."""
    seconds = TIMEFRAME_SECONDS.get(timeframe)
    if seconds is None:
        raise MarketUnavailable(f"Unsupported timeframe for candle completion: {timeframe}.")
    if now_ts is _NOW_TS_UNSET:
        now = datetime.now(timezone.utc).timestamp()
    else:
        if isinstance(now_ts, bool) or not isinstance(now_ts, (int, float)):
            raise MarketUnavailable("Candle completion clock must be a finite numeric timestamp.")
        now = float(now_ts)
        if not math.isfinite(now):
            raise MarketUnavailable("Candle completion clock must be a finite numeric timestamp.")
    ordered = normalize_candles(candles)
    return [
        candle for candle in ordered
        if candle_close_timestamp(int(candle["time"]), timeframe) <= now
        and candle.get("closed") is not False
    ]


def _http_json(url: str) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": "GoldSightAI/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=8) as response:
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise MarketUnavailable(f"Live provider request failed: {exc}") from exc



def _binance_base_urls() -> tuple[str, ...]:
    """Try the last successful public Binance host first for the next 15 minutes."""
    now = monotonic()
    with _BINANCE_HOST_CACHE_LOCK:
        cached = _BINANCE_HOST_CACHE.get("btc")
        if cached is not None and now - cached[0] < BINANCE_HOST_CACHE_SECONDS:
            preferred = cached[1]
            return (preferred, *(host for host in BINANCE_REST_HOSTS if host != preferred))
    return BINANCE_REST_HOSTS


def _remember_binance_host(base: str) -> None:
    """Remember a working public market-data host without caching prices."""
    if base not in BINANCE_REST_HOSTS:
        return
    with _BINANCE_HOST_CACHE_LOCK:
        _BINANCE_HOST_CACHE["btc"] = (monotonic(), base)


def binance_market(timeframe: str, limit: int = 240) -> dict[str, Any]:
    """Free public BTCUSDT spot feed; tries Binance's alternate market-data host."""
    query = urllib.parse.urlencode({
        "symbol": "BTCUSDT",
        "interval": BINANCE_INTERVAL[timeframe],
        "limit": min(limit, 1000),
    })
    errors: list[str] = []
    # Some cloud regions receive HTTP 451 from api.binance.com. The Vision
    # host serves public market data and is a compatible fallback.
    for base in _binance_base_urls():
        try:
            rows = _http_json(f"{base}/api/v3/klines?{query}")
            if not isinstance(rows, list) or len(rows) < 40:
                raise MarketUnavailable(f"{base} returned insufficient BTCUSDT candles.")
            tracked_quote = _fresh_tracked_quote("BTCUSD", "Binance", {"reference_quote"})
            if tracked_quote is None:
                ticker = _http_json(f"{base}/api/v3/ticker/bookTicker?symbol=BTCUSDT")
                bid, ask = _parse_quote_pair(ticker["bidPrice"], ticker["askPrice"], "Binance")
                updated_at = datetime.now(timezone.utc).isoformat()
            else:
                bid, ask = tracked_quote["bid"], tracked_quote["ask"]
                updated_at = tracked_quote["updated_at"]
            if (
                not math.isfinite(bid) or not math.isfinite(ask)
                or bid <= 0 or ask <= 0 or ask < bid
            ):
                raise MarketUnavailable(f"{base} returned an invalid BTCUSDT bid/ask.")
            now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
            candles_by_time: dict[int, dict[str, Any]] = {}
            for row in rows:
                if not isinstance(row, (list, tuple)) or len(row) < 7:
                    continue
                try:
                    raw_stamp_ms, raw_close_ms = row[0], row[6]
                    if (
                        isinstance(raw_stamp_ms, bool) or isinstance(raw_close_ms, bool)
                        or not isinstance(raw_stamp_ms, (int, float))
                        or not isinstance(raw_close_ms, (int, float))
                        or not math.isfinite(raw_stamp_ms) or not math.isfinite(raw_close_ms)
                        or not float(raw_stamp_ms).is_integer()
                        or not float(raw_close_ms).is_integer()
                    ):
                        continue
                    stamp_ms, close_ms = int(raw_stamp_ms), int(raw_close_ms)
                    raw_values = row[1:6]
                    if any(isinstance(value, bool) for value in raw_values):
                        continue
                    opening, high, low, close, volume = (float(value) for value in raw_values)
                    values = (opening, high, low, close, volume)
                    if (
                        stamp_ms < 0 or close_ms < stamp_ms or stamp_ms > now_ms
                        or not all(math.isfinite(value) for value in values)
                        or opening <= 0 or low <= 0 or volume < 0
                        or high < low or low > min(opening, close) or high < max(opening, close)
                    ):
                        continue
                    stamp = stamp_ms // 1000
                    candles_by_time[stamp] = {
                        "time": stamp, "open": opening, "high": high, "low": low,
                        "close": close, "volume": volume, "closed": close_ms < now_ms,
                    }
                except (TypeError, ValueError, OverflowError):
                    continue
            candles = [candles_by_time[stamp] for stamp in sorted(candles_by_time)]
            if len(candles) < 40:
                raise MarketUnavailable(f"{base} returned fewer than 40 distinct valid BTCUSDT candles.")
            _remember_binance_host(base)
            return {
                "symbol": "BTCUSD", "provider_symbol": "BTCUSDT",
                "provider": "Binance public spot API (Vision fallback)" if "vision" in base else "Binance public spot API",
                "status": "LIVE", "price": _quote_midpoint_spread(bid, ask, "Binance")[0], "bid": bid, "ask": ask,
                "spread": _quote_midpoint_spread(bid, ask, "Binance")[1], "digits": 2,
                "updated_at": updated_at,
                "candles": candles,
            }
        except (MarketUnavailable, KeyError, TypeError, ValueError) as exc:
            errors.append(f"{base}: {exc}")
    raise MarketUnavailable("All Binance BTC data hosts failed. " + " | ".join(errors))



OANDA_GRANULARITY = {
    "1m": "M1", "5m": "M5", "15m": "M15", "30m": "M30",
    "1h": "H1", "2h": "H2", "4h": "H4", "1d": "D",
    "1w": "W", "1M": "M",
}

def _oanda_base() -> str:
    env = os.getenv("OANDA_ENVIRONMENT", "practice").strip().lower()
    if env in {"practice", "demo", "fxpractice"}:
        return "https://api-fxpractice.oanda.com"
    if env in {"live", "fxtrade"}:
        return "https://api-fxtrade.oanda.com"
    raise MarketUnavailable("OANDA_ENVIRONMENT must be 'practice' or 'live'.")

def _oanda_json(path: str, params: dict[str, str] | None = None) -> Any:
    token = os.getenv("OANDA_API_TOKEN", "").strip()
    account = os.getenv("OANDA_ACCOUNT_ID", "").strip()
    if not token or not account:
        raise MarketUnavailable("OANDA is not configured. Add OANDA_API_TOKEN and OANDA_ACCOUNT_ID in Render Environment.")
    base = _oanda_base()
    url = base + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "User-Agent": "GoldSightAI/1.0",
    })
    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8")[:300]
        except Exception:
            detail = str(exc)
        if exc.code in (401, 403):
            raise MarketUnavailable("OANDA authentication/authorization failed. Check the token, account ID, and practice/live environment.") from exc
        if exc.code == 404:
            raise MarketUnavailable("OANDA account or instrument endpoint returned 404. Confirm the account supports the requested instrument.") from exc
        raise MarketUnavailable(f"OANDA HTTP {exc.code}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise MarketUnavailable(f"OANDA request failed: {exc}") from exc

def _oanda_available_instruments(account: str) -> frozenset[str]:
    """Return an account's validated instrument catalogue with a short TTL."""
    cache_key = (_oanda_base(), account)
    now = monotonic()
    with _OANDA_INSTRUMENT_CACHE_LOCK:
        cached = _OANDA_INSTRUMENT_CACHE.get(cache_key)
        if cached is not None and now - cached[0] < OANDA_INSTRUMENT_CACHE_SECONDS:
            return cached[1]
        listed = _oanda_json(
            f"/v3/accounts/{urllib.parse.quote(account, safe='')}/instruments"
        )
        rows = listed.get("instruments") if isinstance(listed, dict) else None
        if not isinstance(rows, list):
            raise MarketUnavailable("OANDA returned an invalid account instrument catalogue.")
        names = frozenset(
            item.get("name") for item in rows
            if isinstance(item, dict) and isinstance(item.get("name"), str)
        )
        _OANDA_INSTRUMENT_CACHE[cache_key] = (monotonic(), names)
        return names


def _validated_oanda_candle(row: dict[str, Any]) -> dict[str, Any]:
    """Parse one OANDA candle, rejecting invalid timestamp, OHLC geometry, or volume."""
    stamp = datetime.fromisoformat(str(row["time"]).replace("Z", "+00:00"))
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError("OANDA candle timestamp must include a timezone.")
    component = row.get("mid") or row.get("bid") or row.get("ask")
    if not isinstance(component, dict):
        raise ValueError("OANDA candle has no OHLC component.")
    raw_prices = tuple(component[key] for key in ("o", "h", "l", "c"))
    if any(isinstance(value, bool) for value in raw_prices):
        raise ValueError("OANDA candle OHLC values must be numeric, not boolean.")
    opening, high, low, close = (float(value) for value in raw_prices)
    if not all(math.isfinite(value) for value in (opening, high, low, close)):
        raise ValueError("OANDA candle OHLC values must be finite.")
    if low <= 0 or high < low or low > min(opening, close) or high < max(opening, close):
        raise ValueError("OANDA candle OHLC geometry is invalid.")
    raw_volume = row.get("volume", 0)
    if isinstance(raw_volume, bool):
        raise ValueError("OANDA candle volume must be a finite nonnegative integer.")
    volume_value = float(raw_volume)
    if (
        not math.isfinite(volume_value) or volume_value < 0
        or not volume_value.is_integer()
    ):
        raise ValueError("OANDA candle volume must be a finite nonnegative integer.")
    volume = int(volume_value)
    return {
        "time": int(stamp.timestamp()), "open": opening, "high": high,
        "low": low, "close": close, "volume": volume,
        "closed": bool(row.get("complete", False)),
    }


def _normalized_oanda_quote_timestamp(timestamp: Any) -> str:
    """Validate an ISO-8601 quote timestamp and return a canonical UTC string."""
    if not isinstance(timestamp, str) or not timestamp.strip():
        raise MarketUnavailable("OANDA returned an invalid quote timestamp.")
    try:
        parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError("timestamp must include a timezone")
        return parsed.astimezone(timezone.utc).isoformat()
    except (ValueError, TypeError, OverflowError, AttributeError) as exc:
        raise MarketUnavailable("OANDA returned an invalid quote timestamp.") from exc


def _oanda_quote_age(timestamp: Any) -> float:
    """Return quote age in seconds after validating freshness and timezone."""
    normalized = _normalized_oanda_quote_timestamp(timestamp)
    try:
        parsed = datetime.fromisoformat(normalized)
        age = datetime.now(timezone.utc).timestamp() - parsed.timestamp()
    except (ValueError, TypeError, OverflowError, AttributeError) as exc:
        raise MarketUnavailable("OANDA returned an invalid quote timestamp.") from exc
    if not math.isfinite(age):
        raise MarketUnavailable("OANDA returned an invalid quote timestamp.")
    if age > 180 or age < -30:
        raise MarketUnavailable(f"OANDA quote is stale ({int(age)} seconds old).")
    return age


def _oanda_market(symbol: str, timeframe: str, limit: int = 240) -> dict[str, Any]:
    token = os.getenv("OANDA_API_TOKEN", "").strip()
    account = os.getenv("OANDA_ACCOUNT_ID", "").strip()
    if not token or not account:
        raise MarketUnavailable("OANDA is not configured. Add OANDA_API_TOKEN and OANDA_ACCOUNT_ID in Render Environment.")
    instrument_env = "OANDA_INSTRUMENT_" + symbol
    instrument_defaults = {"XAUUSD": "XAU_USD", "BTCUSD": "BTC_USD", "EURUSD": "EUR_USD", "GBPUSD": "GBP_USD", "USDJPY": "USD_JPY", "AUDUSD": "AUD_USD", "USDCAD": "USD_CAD", "USDCHF": "USD_CHF", "NZDUSD": "NZD_USD", "USDNGN": "USD_NGN", "EURGBP": "EUR_GBP"}
    instrument = os.getenv(instrument_env, instrument_defaults[symbol]).strip().upper()
    # Verify availability for this account/region before fetching prices.
    available = _oanda_available_instruments(account)
    if instrument not in available:
        raise MarketUnavailable(f"{instrument} is not available on this OANDA account/region. Check the account's available instruments; set {instrument_env} only to a valid listed instrument.")
    candle_data = _oanda_json(
        f"/v3/accounts/{urllib.parse.quote(account, safe='')}/instruments/{urllib.parse.quote(instrument, safe='')}/candles",
        {"granularity": OANDA_GRANULARITY[timeframe], "count": str(min(limit, 500)), "price": "MBA"}
    )
    candles = []
    for row in candle_data.get("candles", []):
        if not isinstance(row, dict):
            continue
        try:
            candle = _validated_oanda_candle(row)
            if candle["time"] > datetime.now(timezone.utc).timestamp():
                continue
            candles.append(candle)
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    candles = normalize_candles(candles)
    if len(candles) < 40:
        raise MarketUnavailable(f"OANDA returned only {len(candles)} distinct valid {timeframe} candles for {instrument}; at least 40 are required.")
    tracked_quote = _fresh_tracked_quote(symbol, "OANDA", {"broker_quote"})
    if tracked_quote is None:
        pricing = _oanda_json(f"/v3/accounts/{urllib.parse.quote(account, safe='')}/pricing", {"instruments": instrument})
        prices = pricing.get("prices", [])
        if not prices:
            raise MarketUnavailable(f"OANDA returned no current price for {instrument}.")
        quote = prices[0]
        bids = quote.get("bids") or []
        asks = quote.get("asks") or []
        if not bids or not asks:
            raise MarketUnavailable(f"OANDA quote for {instrument} has no valid bid/ask.")
        bid, ask = _parse_quote_pair(bids[0]["price"], asks[0]["price"], "OANDA")
        updated = quote.get("time")
        _oanda_quote_age(updated)
        digits = _provider_price_digits(bids[0]["price"])
    else:
        bid, ask = tracked_quote["bid"], tracked_quote["ask"]
        updated = tracked_quote["updated_at"]
        digits = tracked_quote.get("digits", 5)
    midpoint, spread = _quote_midpoint_spread(bid, ask, "OANDA")
    return {
        "symbol": symbol, "provider_symbol": instrument, "provider": "OANDA v20 API",
        "status": "LIVE", "price": midpoint, "bid": bid, "ask": ask,
        "spread": spread, "digits": digits,
        "updated_at": updated, "candles": candles,
    }





def binance_quote(symbol: str) -> dict[str, Any]:
    """Fetch a fresh public BTCUSDT bid/ask quote from Binance without credentials."""
    if symbol != "BTCUSD":
        raise MarketUnavailable("Binance public quote adapter currently supports BTCUSD only.")
    errors: list[str] = []
    for base in _binance_base_urls():
        try:
            server_time = _http_json(f"{base}/api/v3/time")
            ticker = _http_json(f"{base}/api/v3/ticker/bookTicker?symbol=BTCUSDT")
            raw_time = server_time.get("serverTime") if isinstance(server_time, dict) else None
            if isinstance(raw_time, bool) or not isinstance(raw_time, (int, float)) or not math.isfinite(raw_time):
                raise MarketUnavailable(f"{base} returned an invalid server timestamp.")
            bid, ask = _parse_quote_pair(ticker.get("bidPrice"), ticker.get("askPrice"), "Binance")
            midpoint, spread = _quote_midpoint_spread(bid, ask, "Binance")
            _remember_binance_host(base)
            return {
                "symbol": "BTCUSD", "provider_symbol": "BTCUSDT",
                "provider": "Binance public spot API · book ticker",
                "status": "LIVE", "price": midpoint, "bid": bid, "ask": ask,
                "spread": spread, "digits": 2,
                "updated_at": _utc_iso(float(raw_time) / 1000),
                "quote_type": "reference_quote",
            }
        except (MarketUnavailable, KeyError, TypeError, ValueError) as exc:
            errors.append(f"{base}: {exc}")
    raise MarketUnavailable("All Binance BTC quote hosts failed. " + " | ".join(errors))



def _oanda_quote(symbol: str) -> dict[str, Any]:
    token = os.getenv("OANDA_API_TOKEN", "").strip()
    account = os.getenv("OANDA_ACCOUNT_ID", "").strip()
    if not token or not account:
        raise MarketUnavailable("OANDA quote credentials are not configured.")
    defaults = {"XAUUSD":"XAU_USD", "BTCUSD":"BTC_USD", "EURUSD":"EUR_USD", "GBPUSD":"GBP_USD", "USDJPY":"USD_JPY", "AUDUSD":"AUD_USD", "USDCAD":"USD_CAD", "USDCHF":"USD_CHF", "NZDUSD":"NZD_USD", "USDNGN":"USD_NGN", "EURGBP":"EUR_GBP"}
    instrument = os.getenv("OANDA_INSTRUMENT_" + symbol, defaults[symbol]).strip().upper()
    if instrument not in _oanda_available_instruments(account):
        raise MarketUnavailable(f"{instrument} is not available on this OANDA account.")
    data = _oanda_json(f"/v3/accounts/{urllib.parse.quote(account, safe='')}/pricing", {"instruments": instrument})
    prices = data.get("prices", [])
    if not prices or not prices[0].get("bids") or not prices[0].get("asks"):
        raise MarketUnavailable(f"OANDA has no bid/ask for {instrument}.")
    q = prices[0]; bid, ask = _parse_quote_pair(q["bids"][0]["price"], q["asks"][0]["price"], "OANDA"); stamp=q.get("time")
    _oanda_quote_age(stamp)
    midpoint, spread = _quote_midpoint_spread(bid, ask, "OANDA")
    return {"symbol":symbol,"provider_symbol":instrument,"provider":"OANDA v20 API · pricing feed","status":"LIVE",
        "price":midpoint,"bid":bid,"ask":ask,"spread":spread,"digits":_provider_price_digits(q["bids"][0]["price"]),
        "updated_at":_normalized_oanda_quote_timestamp(stamp),"quote_type":"broker_quote"}



SIFTINGIO_INTERVAL = {"5m": "5m", "15m": "15m", "30m": "30m", "1h": "1h", "4h": "4h"}


def _siftingio_json(path: str, params: dict[str, str] | None = None) -> Any:
    """Call SiftingIO using the server-side API key; never expose credentials."""
    key = os.getenv("SIFTING_API_KEY", "").strip()
    if not key:
        raise MarketUnavailable("SiftingIO is not configured. Add SIFTING_API_KEY to the backend environment.")
    url = "https://api.sifting.io" + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={
        "X-API-Key": key,
        "Accept": "application/json",
        "Accept-Encoding": "gzip",
        "User-Agent": "GoldSightAI/1.0",
    })
    try:
        with urllib.request.urlopen(req, timeout=12) as response:
            raw = response.read()
            if response.headers.get("Content-Encoding", "").lower() == "gzip" or raw[:2] == b"\\x1f\\x8b":
                raw = gzip.decompress(raw)
            payload = json.loads(raw.decode("utf-8"))
            if not isinstance(payload, dict):
                raise MarketUnavailable("SiftingIO returned an invalid response.")
            return payload
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise MarketUnavailable("SiftingIO rejected the API key or this account lacks commodity-data access.") from exc
        if exc.code == 429:
            raise MarketUnavailable("SiftingIO rate limit reached.") from exc
        if exc.code == 503:
            raise MarketUnavailable("SiftingIO has no fresh XAUUSD snapshot available (HTTP 503).") from exc
        raise MarketUnavailable(f"SiftingIO request failed (HTTP {exc.code}).") from exc
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        raise MarketUnavailable(f"SiftingIO request failed: {type(exc).__name__}.") from exc


SIFTINGIO_MAX_HISTORY_PAGES = 8
# The GCI validation needs 52 initial weeks plus a 13-week forward window.
SIFTINGIO_WEEKLY_HISTORY_LOOKBACK_DAYS = 1600
SIFTINGIO_WEEKLY_HISTORY_MAX_PAGES = 16

def _siftingio_history_pages(params: dict[str, str], max_pages: int = SIFTINGIO_MAX_HISTORY_PAGES):
    """Fetch a bounded number of SiftingIO cursor pages without changing the query window."""
    rows_all = []
    seen = set()
    meta_last = {}
    cursor = None
    pages = 0
    for _ in range(max_pages):
        page_params = dict(params)
        if cursor:
            page_params["cursor"] = cursor
        payload = _siftingio_json("/v1/hist/commodities/XAUUSD/bars", page_params)
        rows = payload.get("data")
        if not isinstance(rows, list):
            raise MarketUnavailable("SiftingIO returned no historical XAUUSD bars.")
        rows_all.extend(row for row in rows if isinstance(row, dict))
        meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
        meta_last = meta
        pages += 1
        next_cursor = meta.get("next_cursor")
        if not next_cursor:
            break
        cursor = str(next_cursor)
        if cursor in seen:
            break
        seen.add(cursor)
    return rows_all, meta_last, pages


def _siftingio_timestamp(raw: Any) -> tuple[int, str]:
    """Parse SiftingIO's Unix-millisecond or ISO timestamp into UTC seconds."""
    if isinstance(raw, bool):
        raise MarketUnavailable("SiftingIO returned an invalid timestamp.")
    try:
        if isinstance(raw, (int, float)) and math.isfinite(raw):
            stamp = float(raw) / 1000.0
        elif isinstance(raw, str):
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                raise ValueError("timezone required")
            stamp = parsed.timestamp()
        else:
            raise ValueError("unsupported timestamp")
        if not math.isfinite(stamp) or stamp <= 0:
            raise ValueError("invalid timestamp")
        return int(stamp), _utc_iso(stamp)
    except (ValueError, TypeError, OverflowError, OSError) as exc:
        raise MarketUnavailable("SiftingIO returned an invalid timestamp.") from exc


def _siftingio_quote_uncached(symbol: str = "XAUUSD") -> dict[str, Any]:
    payload = _siftingio_json(f"/v1/last/quote/commodities/{symbol}")
    if payload.get("s") not in (None, symbol):
        raise MarketUnavailable("SiftingIO returned a quote for an unexpected symbol.")
    bid, ask = _parse_quote_pair(payload.get("b"), payload.get("a"), "SiftingIO")
    raw_time = payload.get("t")
    stamp, updated = _siftingio_timestamp(raw_time)
    age = datetime.now(timezone.utc).timestamp() - stamp
    if age > 180 or age < -30:
        raise MarketUnavailable(f"SiftingIO XAUUSD quote is stale ({int(age)} seconds old).")
    midpoint, spread = _quote_midpoint_spread(bid, ask, "SiftingIO")
    return {
        "symbol": symbol, "provider_symbol": symbol,
        "provider": "SiftingIO aggregated commodities reference feed",
        "status": "LIVE", "price": midpoint, "bid": bid, "ask": ask,
        "spread": spread, "digits": max(_provider_price_digits(payload.get("b")), _provider_price_digits(payload.get("a"))),
        "updated_at": updated, "quote_type": "aggregated_reference_quote",
        "provider_role": "PRIMARY",
    }


def _siftingio_quote(symbol: str = "XAUUSD") -> dict[str, Any]:
    """Return a validated quote, coalescing concurrent requests for the same symbol."""
    with _SIFTINGIO_QUOTE_CACHE_LOCK:
        cached = _SIFTINGIO_QUOTE_CACHE.get(symbol)
        now = _siftingio_cache_clock()
        if cached is not None and now - cached[0] < SIFTINGIO_QUOTE_CACHE_SECONDS:
            return dict(cached[1])
        # Keep the lock during the provider call: parallel timeframe workers then
        # wait for this single request instead of issuing duplicate quote requests.
        quote = _siftingio_quote_uncached(symbol)
        _SIFTINGIO_QUOTE_CACHE[symbol] = (_siftingio_cache_clock(), dict(quote))
        return dict(quote)


def _siftingio_market(timeframe: str, limit: int = 240) -> dict[str, Any]:
    # SiftingIO serves XAUUSD history at up to 1h. Build weekly context bars
    # from real hourly candles. Keep more than 40 completed weeks so the 9/21
    # EMA context has enough history to warm up without synthetic backfill.
    if timeframe == "1w":
        now = datetime.now(timezone.utc)
        source_limit = 2000
        start = now - timedelta(days=SIFTINGIO_WEEKLY_HISTORY_LOOKBACK_DAYS)
        params = {
            "start": start.isoformat().replace("+00:00", "Z"),
            "end": now.isoformat().replace("+00:00", "Z"),
            "interval": "1h",
            "limit": str(source_limit),
            "order": "desc",
        }
        rows, history_meta, history_pages_fetched = _siftingio_history_pages(
            params, max_pages=SIFTINGIO_WEEKLY_HISTORY_MAX_PAGES,
        )
        hourly: list[dict[str, Any]] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            try:
                stamp, _ = _siftingio_timestamp(row.get("t"))
                raw = (row["o"], row["h"], row["l"], row["c"])
                if any(isinstance(value, bool) for value in raw):
                    continue
                opening, high, low, close = (float(value) for value in raw)
                volume = float(row.get("v", 0) or 0)
                if (not all(math.isfinite(value) for value in (opening, high, low, close, volume))
                    or min(opening, high, low, close) <= 0 or volume < 0
                    or high < max(opening, close, low) or low > min(opening, close)):
                    continue
                hourly.append({
                    "time": stamp, "open": opening, "high": high,
                    "low": low, "close": close, "volume": volume,
                })
            except (KeyError, TypeError, ValueError, OverflowError, MarketUnavailable):
                continue

        # ISO trading weeks begin Monday 00:00 UTC. Keep only completed weeks.
        buckets: dict[int, list[dict[str, Any]]] = {}
        for candle in normalize_candles(hourly):
            stamp = int(candle["time"])
            candle_dt = datetime.fromtimestamp(stamp, timezone.utc)
            week_start = candle_dt.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=candle_dt.weekday())
            bucket = int(week_start.timestamp())
            if bucket + 604800 > now.timestamp():
                continue
            buckets.setdefault(bucket, []).append(candle)

        weekly: list[dict[str, Any]] = []
        for bucket, parts_unsorted in sorted(buckets.items()):
            parts = sorted(parts_unsorted, key=lambda item: int(item["time"]))
            if not parts:
                continue
            weekly.append({
                "time": bucket,
                "open": float(parts[0]["open"]),
                "high": max(float(part["high"]) for part in parts),
                "low": min(float(part["low"]) for part in parts),
                "close": float(parts[-1]["close"]),
                "volume": sum(float(part.get("volume", 0) or 0) for part in parts),
                "closed": True,
                "source": "SiftingIO real hourly candles aggregated to completed UTC weeks",
            })
        weekly = normalize_candles(weekly)
        weekly_gaps_days = [
            (int(right['time']) - int(left['time'])) / 86400.0
            for left, right in zip(weekly, weekly[1:])
        ]
        if not weekly:
            raise MarketUnavailable("SiftingIO returned no completed weekly XAUUSD candles to chart.")

        # This is a historical-chart request. Do not make weekly candles
        # depend on a fresh live quote; the history endpoint can serve charts
        # outside the instrument's trading session.
        return {
            "symbol": "XAUUSD",
            "provider": "SiftingIO hourly history aggregated to weekly candles",
            "status": "LIVE",
            "candles": weekly[-max(1, min(limit, 1000)):],
            "timeframe": "1w",
            "history_diagnostics": {
                "requested_interval": "1h",
                "requested_lookback_days": SIFTINGIO_WEEKLY_HISTORY_LOOKBACK_DAYS,
                "max_history_pages": SIFTINGIO_WEEKLY_HISTORY_MAX_PAGES,
                "history_pages_fetched": history_pages_fetched,
                "history_truncated": bool(history_meta.get("next_cursor")),
                "hourly_rows_fetched": len(rows),
                "valid_hourly_candles": len(hourly),
                "completed_weekly_candles": len(weekly),
                "first_completed_week": int(weekly[0]["time"]),
                "last_completed_week": int(weekly[-1]["time"]),
                "weeks_covered": int(round(
                    (int(weekly[-1]["time"]) - int(weekly[0]["time"])) / 604800
                )) + 1,
                "gaps_over_10_days": sum(1 for gap in weekly_gaps_days if gap > 10),
                "max_weekly_gap_days": round(max(weekly_gaps_days), 2) if weekly_gaps_days else None,
                "weekly_aggregation": "UTC Monday 00:00 to following Monday 00:00",
                "provider_as_of": history_meta.get("as_of"),
            },
        }

    # SiftingIO requires start/end bounds for commodity bars and supports up to 1h.
    # Build 4h bars from complete UTC-aligned 1h bars; never request an unsupported 4h interval.
    source_timeframe = "1h" if timeframe == "4h" else timeframe
    interval = SIFTINGIO_INTERVAL[source_timeframe]
    source_seconds = TIMEFRAME_SECONDS[source_timeframe]
    source_limit = min(limit * (4 if timeframe == "4h" else 1) + 8, 2000)
    now = datetime.now(timezone.utc)
    # The REST history request can take several seconds, but it cannot make a
    # disconnected/stale WebSocket candle usable. Check the required live
    # stream first so an already-unavailable XAU scan fails without that delay.
    freshness_timeframe = "1h" if timeframe == "4h" else timeframe
    websocket_latest = _require_fresh_siftingio_stream_candle(freshness_timeframe, now)
    start = now - timedelta(seconds=source_seconds * source_limit * 2)
    params = {
        "start": start.isoformat().replace("+00:00", "Z"),
        "end": now.isoformat().replace("+00:00", "Z"),
        "interval": interval,
        "limit": str(source_limit),
        "order": "desc",
    }
    rows, history_meta, history_pages_fetched = _siftingio_history_pages(params)
    if not rows:
        raise MarketUnavailable("SiftingIO returned no historical XAUUSD bars.")
    candles: list[dict[str, Any]] = []
    raw_timestamp_rows: list[int] = []
    invalid_ohlc_rows = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            stamp, _ = _siftingio_timestamp(row.get("t"))
            raw_timestamp_rows.append(stamp)
            raw = (row["o"], row["h"], row["l"], row["c"])
            if any(isinstance(value, bool) for value in raw):
                invalid_ohlc_rows += 1
                continue
            opening, high, low, close = (float(value) for value in raw)
            volume_raw = row.get("v", 0)
            if isinstance(volume_raw, bool):
                continue
            volume = float(volume_raw)
            if not all(math.isfinite(value) for value in (opening, high, low, close, volume)):
                invalid_ohlc_rows += 1
                continue
            if opening <= 0 or low <= 0 or volume < 0 or high < low or low > min(opening, close) or high < max(opening, close):
                invalid_ohlc_rows += 1
                continue
            candles.append({
                "time": stamp, "open": opening, "high": high, "low": low,
                "close": close, "volume": volume,
            })
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    provider_valid_times = sorted(set(raw_timestamp_rows))
    provider_duplicate_rows = len(raw_timestamp_rows) - len(provider_valid_times)
    provider_gap_seconds = [
        current - previous
        for previous, current in zip(provider_valid_times, provider_valid_times[1:])
        if current - previous > source_seconds
    ]
    provider_missing_intervals = sum(
        max(0, gap // source_seconds - 1) for gap in provider_gap_seconds
    )
    candles = normalize_candles(candles)
    normalized_history_times = [int(item["time"]) for item in candles]
    normalized_gap_seconds = [
        current - previous
        for previous, current in zip(normalized_history_times, normalized_history_times[1:])
        if current - previous > source_seconds
    ]
    candles, websocket_candles_added = _merge_siftingio_stream_candles(candles, timeframe)
    candles = normalize_candles(candles)
    merged_times = [int(item["time"]) for item in candles]
    merged_gap_seconds = [
        current - previous
        for previous, current in zip(merged_times, merged_times[1:])
        if current - previous > source_seconds
    ]
    # A fresh REST bar must never mask a stale/missing live WebSocket candle.
    # SiftingIO's live stream aggregates 1h bars; a 4h bar is validated only
    # after four complete, aligned 1h bars have been combined below. Requiring
    # a separately closed 4h WebSocket bucket can leave the higher timeframe
    # offline even while its constituent 1h feed is current.
    newest_source_time = candles[-1]["time"] if candles else None
    requested_end_ts = now.timestamp()
    # Preserve the provider's original row order in diagnostics. This lets us
    # distinguish an upstream ordering/limit issue from local normalization.
    provider_row_times: list[int] = []
    for row in rows:
        if not isinstance(row, dict) or row.get("t") is None:
            continue
        try:
            provider_stamp, _ = _siftingio_timestamp(row.get("t"))
            provider_row_times.append(provider_stamp)
        except (TypeError, ValueError, OverflowError, MarketUnavailable):
            continue
    provider_order = (
        "ascending" if len(provider_row_times) > 1 and provider_row_times[0] < provider_row_times[-1]
        else "descending" if len(provider_row_times) > 1 and provider_row_times[0] > provider_row_times[-1]
        else "single_or_unsorted"
    )
    history_diagnostics = {
        "requested_interval": interval,
        "requested_start": params["start"],
        "requested_end": params["end"],
        "returned_rows": len(rows),
        "valid_unique_candles": len(candles),
        "oldest_candle_at": _utc_iso(candles[0]["time"]) if candles else None,
        "newest_candle_at": _utc_iso(newest_source_time) if newest_source_time is not None else None,
        "newest_candle_age_seconds": round(max(0.0, requested_end_ts - newest_source_time), 3) if newest_source_time is not None else None,
        "requested_end_to_newest_candle_seconds": round(requested_end_ts - newest_source_time, 3) if newest_source_time is not None else None,
        "provider_as_of": history_meta.get("as_of"),
        "provider_reported_symbol": history_meta.get("symbol"),
        "provider_reported_interval": history_meta.get("interval"),
        "provider_raw_first_candle_at": _utc_iso(provider_row_times[0]) if provider_row_times else None,
        "provider_raw_last_candle_at": _utc_iso(provider_row_times[-1]) if provider_row_times else None,
        "provider_raw_row_order": provider_order,
        "provider_next_cursor": history_meta.get("next_cursor"),
        "provider_next_cursor_available": bool(history_meta.get("next_cursor")),
        "history_pages_fetched": history_pages_fetched,
        "history_rows_fetched": len(rows),
        "provider_rows_with_valid_timestamps": len(raw_timestamp_rows),
        "provider_rows_rejected_ohlc": invalid_ohlc_rows,
        "provider_duplicate_timestamp_rows": provider_duplicate_rows,
        "provider_unique_timestamp_candles": len(provider_valid_times),
        "provider_missing_interval_count": provider_missing_intervals,
        "provider_gap_count": len(provider_gap_seconds),
        "provider_largest_gap_seconds": max(provider_gap_seconds) if provider_gap_seconds else None,
        "normalized_history_gap_count": len(normalized_gap_seconds),
        "normalized_history_largest_gap_seconds": max(normalized_gap_seconds) if normalized_gap_seconds else None,
        "merged_history_gap_count": len(merged_gap_seconds),
        "merged_history_largest_gap_seconds": max(merged_gap_seconds) if merged_gap_seconds else None,
        "websocket_completed_candles_added": websocket_candles_added,
        "latest_websocket_completed_candle": websocket_latest,
    }
    if timeframe == "4h":
        buckets: dict[int, list[dict[str, Any]]] = {}
        for candle in candles:
            bucket = (int(candle["time"]) // 14400) * 14400
            buckets.setdefault(bucket, []).append(candle)
        now_ts = now.timestamp()
        candles = []
        for bucket, parts in sorted(buckets.items()):
            parts = sorted(parts, key=lambda item: item["time"])
            expected = [bucket + offset * 3600 for offset in range(4)]
            if [int(part["time"]) for part in parts] != expected or bucket + 14400 > now_ts:
                continue
            candles.append({
                "time": bucket, "open": parts[0]["open"],
                "high": max(part["high"] for part in parts),
                "low": min(part["low"] for part in parts),
                "close": parts[-1]["close"],
                "volume": sum(part.get("volume", 0) or 0 for part in parts),
            })
    candles = normalize_candles(candles)
    if len(candles) < 40:
        raise MarketUnavailable(f"SiftingIO returned only {len(candles)} valid XAUUSD {timeframe} candles; at least 40 are required.")
    quote = _siftingio_stream_quote()
    latest_candle_age = max(0.0, now.timestamp() - candles[-1]["time"]) if candles else None
    max_candle_age = XAU_STREAM_CANDLE_MAX_AGE_SECONDS[timeframe]
    if latest_candle_age is None or latest_candle_age > max_candle_age:
        raise MarketUnavailable(
            f"SiftingIO XAUUSD {timeframe} completed candle is stale "
            f"({latest_candle_age:.1f}s; maximum {max_candle_age}s)."
        )
    return {
        **quote, "candles": candles,
        "timeframe": timeframe,
        "history_diagnostics": {
            **history_diagnostics,
            "final_timeframe_candles": len(candles),
            "final_newest_candle_at": _utc_iso(candles[-1]["time"]) if candles else None,
        },
    }


def biquote_quote(symbol: str) -> dict[str, Any]:
    """Fetch a fresh BiQuote market-reference quote for XAUUSD or USDNGN.

    The provider's default endpoint may return a last-known closed-market quote.
    We keep that useful for diagnostics only: the app marks a quote LIVE only
    when its source timestamp and provider age are both within 60 seconds.
    """
    if symbol not in {"XAUUSD", "USDNGN"}:
        raise MarketUnavailable("BiQuote adapter supports XAUUSD and USDNGN only.")
    tick = _http_json(f"https://biquote.io/api/{symbol}")
    if not isinstance(tick, dict) or str(tick.get("symbol") or "").upper() != symbol:
        raise MarketUnavailable(f"BiQuote returned an unexpected {symbol} quote payload.")

    bid, ask = _parse_quote_pair(tick.get("bid"), tick.get("ask"), "BiQuote")
    timestamp = tick.get("timestamp") or tick.get("lastQuoteAt")
    try:
        stamp = datetime.fromisoformat(str(timestamp).replace("Z", "+00:00"))
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            raise ValueError("timezone missing")
        age = (datetime.now(timezone.utc) - stamp.astimezone(timezone.utc)).total_seconds()
    except (TypeError, ValueError, OverflowError) as exc:
        raise MarketUnavailable(f"BiQuote returned an invalid {symbol} timestamp.") from exc

    reported_age = tick.get("quoteAgeSeconds")
    if reported_age is not None:
        if isinstance(reported_age, bool):
            raise MarketUnavailable(f"BiQuote returned an invalid {symbol} quote age.")
        try:
            reported_age_seconds = float(reported_age)
        except (TypeError, ValueError, OverflowError) as exc:
            raise MarketUnavailable(f"BiQuote returned an invalid {symbol} quote age.") from exc
        if not math.isfinite(reported_age_seconds) or reported_age_seconds < 0:
            raise MarketUnavailable(f"BiQuote returned an invalid {symbol} quote age.")
        age = max(age, reported_age_seconds)

    market_state = str(tick.get("marketState") or "").strip().lower()
    if age < -30 or age > 60 or tick.get("stale") is True or market_state == "closed":
        raise MarketUnavailable(
            f"BiQuote {symbol} quote is stale or market-closed ({max(0, int(age))}s old)."
        )

    midpoint, spread = _quote_midpoint_spread(bid, ask, "BiQuote")
    quote_type = "market_reference" if symbol == "XAUUSD" else "fx_reference"
    default_digits = 2 if symbol == "XAUUSD" else 4
    return {
        "symbol": symbol,
        "provider_symbol": symbol,
        "provider": f"BiQuote REST · {symbol} market reference",
        "status": "LIVE",
        "price": midpoint,
        "bid": bid,
        "ask": ask,
        "spread": spread,
        "digits": _provider_price_digits(tick.get("mid"), default_digits),
        "updated_at": stamp.astimezone(timezone.utc).isoformat(),
        "quote_age_seconds": round(max(0.0, age), 3),
        "upstream_source": tick.get("source"),
        "quote_type": quote_type,
        "provider_role": "MARKET_DATA",
    }


def biquote_market(symbol: str, timeframe: str, limit: int = 240) -> dict[str, Any]:
    """Fetch real BiQuote OHLC bars for XAUUSD or USDNGN; never fill missing bars."""
    if symbol not in {"XAUUSD", "USDNGN"}:
        raise MarketUnavailable("BiQuote market adapter supports XAUUSD and USDNGN only.")

    # These chart intervals are built from real supported BiQuote bars. Never
    # split a larger candle into smaller candles or invent missing price action.
    aggregate_sources = {"30m": ("15m", 2), "2h": ("1h", 2), "1M": ("1d", 1)}
    if timeframe in aggregate_sources:
        source_timeframe, source_factor = aggregate_sources[timeframe]
        source_data = biquote_market(
            symbol, source_timeframe,
            limit=min(500, max(45, limit * source_factor + 8)),
        )
        candles = aggregate_aligned_timeframe(
            source_data.get("candles", []),
            source_timeframe,
            timeframe,
            limit=limit,
        )
        minimum = 2 if timeframe == "1M" else 40
        if len(candles) < minimum:
            raise MarketUnavailable(
                f"BiQuote has only {len(candles)} complete {timeframe} candles "
                f"aggregated from real {source_timeframe} history; at least {minimum} are required."
            )
        return {
            **source_data,
            "candles": candles,
            "timeframe": timeframe,
            "provider": f"BiQuote real {source_timeframe} candles aggregated to {timeframe}",
            "source_timeframe": source_timeframe,
        }

    # BiQuote's rolling OHLC store supports daily history up to 500 bars.
    # Use real daily candles to build completed UTC weeks instead of trying to
    # synthesize a year of weekly context from its shorter 4h rolling window.
    source_timeframe = "1d" if timeframe == "1w" else timeframe
    interval = {
        "5m": "5m", "15m": "15m", "1h": "1h", "4h": "4h", "1d": "1d",
    }.get(source_timeframe)
    if interval is None:
        raise MarketUnavailable("BiQuote timeframe must be 5m, 15m, 1h, 4h, or 1w.")

    provider_caps = {"5m": 288, "15m": 192, "1h": 168, "4h": 180, "1d": 500}
    source_limit = (
        500 if timeframe == "1w"
        else min(provider_caps[source_timeframe], max(45, limit))
    )
    payload = _http_json(
        f"https://biquote.io/api/{symbol}/ohlc?"
        + urllib.parse.urlencode({"interval": interval, "limit": source_limit})
    )
    if (
        not isinstance(payload, dict)
        or str(payload.get("symbol") or "").upper() != symbol
        or not isinstance(payload.get("bars"), list)
    ):
        raise MarketUnavailable(f"BiQuote returned an invalid {symbol} OHLC payload.")

    candles = []
    for bar in payload["bars"]:
        if not isinstance(bar, dict) or bar.get("isOpen") is True:
            continue
        try:
            raw_time = datetime.fromisoformat(str(bar["openTime"]).replace("Z", "+00:00"))
            if raw_time.tzinfo is None or raw_time.utcoffset() is None:
                continue
            candles.append({
                "time": int(raw_time.timestamp()), "open": bar["open"],
                "high": bar["high"], "low": bar["low"], "close": bar["close"],
                "volume": bar.get("tickVolume", 0),
            })
        except (KeyError, TypeError, ValueError, OverflowError):
            continue

    candles = normalize_candles(candles)
    if timeframe == "1w":
        now_ts = datetime.now(timezone.utc).timestamp()
        buckets: dict[int, list[dict[str, Any]]] = {}
        for candle in candles:
            stamp = int(candle["time"])
            candle_dt = datetime.fromtimestamp(stamp, timezone.utc)
            week_start = candle_dt.replace(
                hour=0, minute=0, second=0, microsecond=0
            ) - timedelta(days=candle_dt.weekday())
            bucket = int(week_start.timestamp())
            if bucket + 604800 <= now_ts:
                buckets.setdefault(bucket, []).append(candle)
        weekly = []
        for bucket, parts_unsorted in sorted(buckets.items()):
            parts = sorted(parts_unsorted, key=lambda item: int(item["time"]))
            if not parts:
                continue
            weekly.append({
                "time": bucket,
                "open": float(parts[0]["open"]),
                "high": max(float(part["high"]) for part in parts),
                "low": min(float(part["low"]) for part in parts),
                "close": float(parts[-1]["close"]),
                "volume": sum(float(part.get("volume", 0) or 0) for part in parts),
                "closed": True,
                "source": "BiQuote real daily candles aggregated to completed UTC weeks",
            })
        candles = normalize_candles(weekly)
        if not candles:
            raise MarketUnavailable(f"BiQuote returned no completed weekly {symbol} candles.")
        candles = candles[-max(1, min(limit, 1000)):]
    elif len(candles) < 40:
        raise MarketUnavailable(
            f"BiQuote returned only {len(candles)} valid completed {symbol} candles; at least 40 are required."
        )

    quote_types = {"market_reference"} if symbol == "XAUUSD" else {"fx_reference"}

    if timeframe != "1w":
        newest_age = datetime.now(timezone.utc).timestamp() - int(candles[-1]["time"])
        maximum_age = TIMEFRAME_SECONDS[timeframe] * 2 + 120
        if newest_age < -30 or newest_age > maximum_age:
            raise MarketUnavailable(
                f"BiQuote {symbol} {timeframe} completed candle is stale ({int(max(0, newest_age))}s old)."
            )

    # Historical OHLC and the live quote are separate data products. A closed
    # market or stale quote must not hide genuine provider candles from charts.
    # Keep HISTORY_ONLY explicit so callers cannot mistake a candle close for
    # an executable/live bid and ask.
    quote = _fresh_tracked_quote(symbol, "BiQuote", quote_types)
    quote_error = None
    if quote is None:
        try:
            quote = biquote_quote(symbol)
        except MarketUnavailable as exc:
            quote_error = str(exc)
            latest = candles[-1]
            quote = {
                "symbol": symbol,
                "provider_symbol": symbol,
                "provider": "BiQuote REST OHLC · historical candles",
                "status": "HISTORY_ONLY",
                "price": float(latest["close"]),
                "bid": None,
                "ask": None,
                "spread": None,
                "digits": 2 if symbol == "XAUUSD" else 4,
                "updated_at": _utc_iso(int(latest["time"])),
                "quote_type": "market_reference" if symbol == "XAUUSD" else "fx_reference",
                "provider_role": "MARKET_DATA",
                "quote_status": "OFFLINE",
                "quote_error": quote_error,
                "history_only": True,
            }

    quote.update({
        "candles": candles,
        "timeframe": timeframe,
        "provider": (
            "BiQuote REST OHLC + quote"
            if quote.get("status") == "LIVE"
            else "BiQuote REST OHLC · historical candles"
        ),
        "provider_role": "MARKET_DATA",
    })
    if quote.get("status") != "LIVE":
        quote["quote_status"] = "OFFLINE"
        quote["history_only"] = True
        if quote_error:
            quote["quote_error"] = quote_error
    else:
        quote["quote_status"] = "LIVE"
    return quote

def _binance_weekly_history(limit: int = 500) -> dict[str, Any]:
    """Fetch BTC weekly OHLC from Binance public history without requiring a live quote."""
    query = urllib.parse.urlencode({
        "symbol": "BTCUSDT",
        "interval": "1w",
        "limit": str(max(45, min(int(limit), 1000))),
    })
    errors: list[str] = []
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    for base in _binance_base_urls():
        try:
            rows = _http_json(f"{base}/api/v3/klines?{query}")
            if not isinstance(rows, list):
                raise MarketUnavailable("Binance returned an invalid weekly candle payload.")
            candles_by_time: dict[int, dict[str, Any]] = {}
            for row in rows:
                if not isinstance(row, (list, tuple)) or len(row) < 7:
                    continue
                try:
                    raw_stamp, raw_close = row[0], row[6]
                    if (
                        isinstance(raw_stamp, bool) or isinstance(raw_close, bool)
                        or not isinstance(raw_stamp, (int, float))
                        or not isinstance(raw_close, (int, float))
                        or not math.isfinite(raw_stamp) or not math.isfinite(raw_close)
                        or not float(raw_stamp).is_integer() or not float(raw_close).is_integer()
                    ):
                        continue
                    stamp_ms, close_ms = int(raw_stamp), int(raw_close)
                    values = [float(value) for value in row[1:6]]
                    opening, high, low, close, volume = values
                    if (
                        stamp_ms < 0 or close_ms < stamp_ms or close_ms >= now_ms
                        or stamp_ms > now_ms or not all(math.isfinite(value) for value in values)
                        or opening <= 0 or low <= 0 or volume < 0
                        or high < max(opening, close, low) or low > min(opening, close, high)
                    ):
                        continue
                    stamp = stamp_ms // 1000
                    candles_by_time[stamp] = {
                        "time": stamp, "open": opening, "high": high, "low": low,
                        "close": close, "volume": volume, "closed": True,
                    }
                except (TypeError, ValueError, OverflowError):
                    continue
            candles = [candles_by_time[stamp] for stamp in sorted(candles_by_time)]
            if len(candles) < 2:
                raise MarketUnavailable("Binance returned fewer than two completed BTC weekly candles.")
            _remember_binance_host(base)
            return {
                "symbol": "BTCUSD", "provider_symbol": "BTCUSDT",
                "provider": "Binance public spot weekly OHLC",
                "status": "HISTORY_ONLY", "timeframe": "1w",
                "candles": candles[-max(1, min(int(limit), 1000)):],
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
        except (MarketUnavailable, KeyError, TypeError, ValueError) as exc:
            errors.append(f"{base}: {exc}")
    raise MarketUnavailable("Binance BTC weekly history is unavailable. " + " | ".join(errors))


def _oanda_weekly_history(symbol: str, limit: int = 500) -> dict[str, Any]:
    """Fetch completed OANDA weekly candles without requiring a current FX quote."""
    instrument_defaults = {
        "EURUSD": "EUR_USD", "GBPUSD": "GBP_USD", "USDJPY": "USD_JPY",
        "AUDUSD": "AUD_USD", "USDCAD": "USD_CAD", "USDCHF": "USD_CHF",
        "NZDUSD": "NZD_USD", "EURGBP": "EUR_GBP",
    }
    if symbol not in instrument_defaults:
        raise MarketUnavailable("OANDA weekly history is not configured for this instrument.")
    account = os.getenv("OANDA_ACCOUNT_ID", "").strip()
    if not account:
        raise MarketUnavailable("OANDA is not configured for weekly history.")
    instrument = os.getenv("OANDA_INSTRUMENT_" + symbol, instrument_defaults[symbol]).strip().upper()
    if instrument not in _oanda_available_instruments(account):
        raise MarketUnavailable(f"{instrument} is not available on this OANDA account/region.")
    payload = _oanda_json(
        f"/v3/accounts/{urllib.parse.quote(account, safe='')}/instruments/{urllib.parse.quote(instrument, safe='')}/candles",
        {"granularity": "W", "count": str(max(45, min(int(limit), 500))), "price": "M"},
    )
    rows = payload.get("candles") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise MarketUnavailable("OANDA returned an invalid weekly candle payload.")
    candles = []
    for row in rows:
        if not isinstance(row, dict) or row.get("complete") is not True:
            continue
        try:
            candles.append(_validated_oanda_candle(row))
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    candles = normalize_candles(candles)
    if len(candles) < 2:
        raise MarketUnavailable(f"OANDA returned fewer than two completed weekly candles for {instrument}.")
    return {
        "symbol": symbol, "provider_symbol": instrument,
        "provider": "OANDA v20 API · completed weekly OHLC",
        "status": "HISTORY_ONLY", "timeframe": "1w",
        "candles": candles[-max(1, min(int(limit), 500)):],
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


def _biquote_weekly_history(limit: int = 500) -> dict[str, Any]:
    """Build completed USDNGN UTC weeks from BiQuote's real daily candles."""
    symbol = "USDNGN"
    payload = _http_json(
        f"https://biquote.io/api/{symbol}/ohlc?"
        + urllib.parse.urlencode({"interval": "1d", "limit": "500"})
    )
    if (
        not isinstance(payload, dict)
        or str(payload.get("symbol") or "").upper() != symbol
        or not isinstance(payload.get("bars"), list)
    ):
        raise MarketUnavailable("BiQuote returned an invalid USDNGN daily history payload.")
    daily = []
    for bar in payload["bars"]:
        if not isinstance(bar, dict) or bar.get("isOpen") is True:
            continue
        try:
            stamp = datetime.fromisoformat(str(bar["openTime"]).replace("Z", "+00:00"))
            if stamp.tzinfo is None or stamp.utcoffset() is None:
                continue
            row = {
                "time": int(stamp.timestamp()), "open": bar["open"],
                "high": bar["high"], "low": bar["low"], "close": bar["close"],
                "volume": bar.get("tickVolume", 0),
            }
            # Reuse the common OHLC geometry and finite-number validator.
            normalized = normalize_candles([row])
            if normalized:
                daily.append(normalized[0])
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    now_ts = datetime.now(timezone.utc).timestamp()
    buckets: dict[int, list[dict[str, Any]]] = {}
    for candle in normalize_candles(daily):
        candle_dt = datetime.fromtimestamp(int(candle["time"]), timezone.utc)
        week_start = candle_dt.replace(
            hour=0, minute=0, second=0, microsecond=0
        ) - timedelta(days=candle_dt.weekday())
        bucket = int(week_start.timestamp())
        if bucket + 604800 <= now_ts:
            buckets.setdefault(bucket, []).append(candle)
    weekly = []
    for bucket, parts_unsorted in sorted(buckets.items()):
        parts = sorted(parts_unsorted, key=lambda item: int(item["time"]))
        if not parts:
            continue
        weekly.append({
            "time": bucket,
            "open": float(parts[0]["open"]),
            "high": max(float(part["high"]) for part in parts),
            "low": min(float(part["low"]) for part in parts),
            "close": float(parts[-1]["close"]),
            "volume": sum(float(part.get("volume", 0) or 0) for part in parts),
            "closed": True,
        })
    weekly = normalize_candles(weekly)
    if len(weekly) < 2:
        raise MarketUnavailable("BiQuote returned fewer than two completed USDNGN weekly candles.")
    return {
        "symbol": symbol, "provider_symbol": symbol,
        "provider": "BiQuote daily OHLC · completed UTC weekly aggregation",
        "status": "HISTORY_ONLY", "timeframe": "1w",
        "candles": weekly[-max(1, min(int(limit), 500)):],
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


def fetch_cycle_weekly_history(symbol: str, limit: int = 500) -> dict[str, Any]:
    """Dedicated weekly-history routes for MCI; no live quote is required.

    BTC uses the single public Binance spot history source, liquid FX pairs use
    OANDA completed weekly candles, and USDNGN uses BiQuote daily bars aggregated
    into completed UTC weeks. These candles are research inputs, never execution
    quotes or trade-signal inputs.
    """
    normalized = str(symbol).upper()
    if normalized == "BTCUSD":
        return _binance_weekly_history(limit)
    if normalized == "USDNGN":
        return _biquote_weekly_history(limit)
    if normalized in {"EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "NZDUSD", "EURGBP"}:
        return _oanda_weekly_history(normalized, limit)
    raise MarketUnavailable("MCI weekly history is supported for BTCUSD and the configured FX instruments; XAUUSD remains on GCI.")

def xaus_quote(symbol: str) -> dict[str, Any]:
    """Fetch XAUS indicative XAU/USD spot reference quote (not tradable)."""
    if symbol != "XAUUSD":
        raise MarketUnavailable("XAUS supports XAUUSD reference quotes only.")
    payload = _http_json("https://xaus.com/api/v1/spot?compact=1")
    try:
        price = float(payload["spot_usd_oz"])
        state = payload["data_state"]
        status = str(state["status"]).lower()
        as_of = payload.get("price_as_of") or state.get("as_of") or payload["updated_at"]
    except (KeyError, TypeError, ValueError) as exc:
        raise MarketUnavailable("XAUS returned an invalid spot quote.") from exc
    if not math.isfinite(price) or price <= 0 or status not in {"fresh", "stale"}:
        raise MarketUnavailable("XAUS quote is unavailable or invalid.")
    age = state.get("age_seconds")
    if status != "fresh" or (age is not None and float(age) > 180):
        raise MarketUnavailable("XAUS quote is stale.")
    return {
        "symbol": symbol, "provider": "XAUS indicative spot API",
        "status": "LIVE", "price": price, "bid": price, "ask": price,
        "spread": 0.0, "digits": 2, "updated_at": as_of,
        "provider_role": "FALLBACK", "quote_type": "INDICATIVE_REFERENCE",
    }


XAU_STREAM_QUOTE_MAX_AGE_SECONDS = 30.0
# Candle timestamps identify the candle OPEN. The newest completed bar is therefore
# already one full timeframe old when the next bar closes. Allow one additional
# timeframe for the next completed-bar update, plus a 2-minute delivery grace.
XAU_STREAM_CANDLE_MAX_AGE_SECONDS = {
    "5m": 720, "15m": 1920, "30m": 3720, "1h": 7320, "4h": 28920,
}


def _siftingio_stream_quote() -> dict[str, Any]:
    """Build the tradable XAUUSD reference quote only from a fresh SiftingIO WS tick."""
    from app.siftingio_stream import get_xau_stream_status

    state = get_xau_stream_status()
    tick = state.get("last_tick")
    if not isinstance(tick, dict):
        raise MarketUnavailable("SiftingIO XAUUSD WebSocket has not delivered a tick.")
    try:
        age = max(0.0, datetime.now(timezone.utc).timestamp() - float(tick["timestamp_ms"]) / 1000)
        price, bid, ask = float(tick["price"]), float(tick["bid"]), float(tick["ask"])
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise MarketUnavailable("SiftingIO WebSocket quote is malformed.") from exc
    if not all(math.isfinite(value) and value > 0 for value in (price, bid, ask)) or ask < bid:
        raise MarketUnavailable("SiftingIO WebSocket quote failed price validation.")
    if age > XAU_STREAM_QUOTE_MAX_AGE_SECONDS:
        raise MarketUnavailable(f"SiftingIO WebSocket quote is stale ({age:.1f}s; maximum {XAU_STREAM_QUOTE_MAX_AGE_SECONDS:.0f}s).")
    return {
        "symbol": "XAUUSD", "provider_symbol": "XAUUSD",
        "provider": "SiftingIO WebSocket com ticks",
        "status": "LIVE", "price": price, "bid": bid, "ask": ask,
        "spread": ask - bid, "digits": 2,
        "updated_at": tick.get("timestamp"),
        "quote_type": "live_websocket_tick", "provider_role": "PRIMARY",
        "quote_age_seconds": round(age, 3),
    }


def _merge_siftingio_stream_candles(candles: list[dict[str, Any]], timeframe: str) -> tuple[list[dict[str, Any]], int]:
    """Merge real completed WS bars over historical bars by UTC bucket; never fill gaps."""
    from app.siftingio_stream import get_xau_stream_candles

    stream_timeframe = "1h" if timeframe == "4h" else timeframe
    payload = get_xau_stream_candles(stream_timeframe, limit=500)
    live_bars = payload.get("candles", [])
    merged = {int(row["time"]): dict(row) for row in candles if isinstance(row, dict) and row.get("time") is not None}
    added = 0
    for row in live_bars:
        if not isinstance(row, dict) or not row.get("closed"):
            continue
        stamp = int(row["time"])
        if stamp not in merged:
            added += 1
        merged[stamp] = {
            "time": stamp, "open": float(row["open"]), "high": float(row["high"]),
            "low": float(row["low"]), "close": float(row["close"]),
            "volume": 0.0, "closed": True, "source": "SiftingIO WebSocket com ticks",
            "tick_count": int(row.get("tick_count", 0)),
        }
    return [merged[key] for key in sorted(merged)], added


def _require_fresh_siftingio_stream_candle(timeframe: str, now: datetime | None = None) -> dict[str, Any]:
    """Require a recent completed WebSocket candle for the requested XAUUSD timeframe.

    Historical REST bars may warm indicators, but they cannot certify that the
    live candle feed is current. For 4h, inspect the directly tick-aggregated
    4h stream candle rather than inferring freshness from 1h history.
    """
    from app.siftingio_stream import get_xau_stream_candles

    payload = get_xau_stream_candles(timeframe, limit=2)
    bars = payload.get("candles", [])
    completed = [
        row for row in bars
        if isinstance(row, dict) and row.get("closed") and row.get("time") is not None
    ]
    if not completed:
        raise MarketUnavailable(
            f"SiftingIO XAUUSD {timeframe} has no completed WebSocket candle; refusing live analysis."
        )
    latest = max(completed, key=lambda row: int(row["time"]))
    try:
        stamp = int(latest["time"])
        age = (now or datetime.now(timezone.utc)).timestamp() - stamp
    except (TypeError, ValueError, OverflowError, KeyError) as exc:
        raise MarketUnavailable(
            f"SiftingIO XAUUSD {timeframe} WebSocket candle timestamp is invalid."
        ) from exc
    maximum = XAU_STREAM_CANDLE_MAX_AGE_SECONDS[timeframe]
    if age < -30 or age > maximum:
        raise MarketUnavailable(
            f"SiftingIO XAUUSD {timeframe} WebSocket candle is stale "
            f"({age:.1f}s since candle open; maximum {maximum}s)."
        )
    return {
        "time": stamp,
        "age_seconds": round(max(0.0, age), 3),
        "tick_count": int(latest.get("tick_count", 0)),
        "source": "SiftingIO WebSocket com ticks",
    }


def _quote_from_provider(symbol: str, provider: str) -> dict[str, Any]:
    """Fetch one quote from a named provider without implicit substitutions."""
    if provider == "exness" and symbol in {"XAUUSD", "BTCUSD"}:
        from app.exness import exness_quote
        return exness_quote(symbol)
    if provider == "binance" and symbol == "BTCUSD":
        return binance_quote(symbol)
    if provider == "oanda":
        return _oanda_quote(symbol)
    if provider == "biquote" and symbol in {"XAUUSD", "USDNGN"}:
        return biquote_quote(symbol)
    raise MarketUnavailable(f"Provider '{provider}' does not support {symbol} quotes.")



def twelvedata_usdngn_market(timeframe: str, limit: int = 240) -> dict[str, Any]:
    """Fetch USD/NGN reference OHLC history from Twelve Data.

    This adapter is history-only: it deliberately returns no bid, ask or spread.
    It can restore chart candles when the primary BiQuote history is stale, but
    the V1 live-spread gate must continue to block new setups until a broker
    quote is available.
    """
    if timeframe not in {"5m", "15m", "30m", "1h", "2h", "4h", "1d", "1w"}:
        raise MarketUnavailable(f"Twelve Data does not support USDNGN {timeframe} reference candles.")
    api_key = os.getenv("TWELVE_DATA_API_KEY", "").strip()
    if not api_key:
        raise MarketUnavailable("Twelve Data USDNGN fallback is not configured.")
    intervals = {
        "5m": "5min", "15m": "15min", "30m": "30min",
        "1h": "1h", "2h": "2h", "4h": "4h",
        "1d": "1day", "1w": "1week",
    }
    params = urllib.parse.urlencode({
        "symbol": "USD/NGN",
        "interval": intervals[timeframe],
        "outputsize": str(max(45, min(int(limit), 5000))),
        "timezone": "UTC",
        "order": "DESC",
        "apikey": api_key,
    })
    try:
        payload = _http_json(f"https://api.twelvedata.com/time_series?{params}")
    except MarketUnavailable as exc:
        # Never propagate a request URL because it contains the API credential.
        raise MarketUnavailable(
            f"Twelve Data USDNGN reference history request failed ({type(exc).__name__})."
        ) from exc

    if not isinstance(payload, dict):
        raise MarketUnavailable("Twelve Data returned an invalid USDNGN history response.")
    meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
    returned_symbol = str(meta.get("symbol") or "").replace("/", "").replace("_", "").upper()
    if returned_symbol and returned_symbol != "USDNGN":
        raise MarketUnavailable("Twelve Data returned a mismatched USDNGN reference symbol.")
    values = payload.get("values")
    if not isinstance(values, list):
        # Twelve Data reports provider-side failures as a JSON error object.
        code = payload.get("code")
        message = str(payload.get("message") or "No candle values returned.")[:180]
        raise MarketUnavailable(
            f"Twelve Data USDNGN history unavailable"
            f"{f' (code {code})' if code is not None else ''}: {message}"
        )

    seconds = TIMEFRAME_SECONDS[timeframe]
    now = datetime.now(timezone.utc).timestamp()
    candles: list[dict[str, Any]] = []
    for row in values:
        if not isinstance(row, dict):
            continue
        try:
            raw_time = datetime.fromisoformat(
                str(row.get("datetime") or "").replace("Z", "+00:00")
            )
            if raw_time.tzinfo is None or raw_time.utcoffset() is None:
                raw_time = raw_time.replace(tzinfo=timezone.utc)
            stamp = int(raw_time.astimezone(timezone.utc).timestamp())
            # Ignore a still-forming bar. Signal inputs must be fully closed.
            if stamp + seconds > now:
                continue
            raw_prices = (row["open"], row["high"], row["low"], row["close"])
            if any(isinstance(value, bool) for value in raw_prices):
                continue
            opening, high, low, close = (float(value) for value in raw_prices)
            if (
                not all(math.isfinite(value) and value > 0 for value in (opening, high, low, close))
                or high < max(opening, close, low)
                or low > min(opening, close, high)
            ):
                continue
            candles.append({
                "time": stamp,
                "open": opening,
                "high": high,
                "low": low,
                "close": close,
                "volume": 0,
                "closed": True,
            })
        except (KeyError, TypeError, ValueError, OverflowError):
            continue

    candles = normalize_candles(candles)
    minimum = 2 if timeframe == "1w" else 40
    if len(candles) < minimum:
        raise MarketUnavailable(
            f"Twelve Data returned only {len(candles)} completed USDNGN {timeframe} candles; "
            f"at least {minimum} are required."
        )
    candles = candles[-max(1, min(int(limit), 1000)):]
    newest_close = int(candles[-1]["time"]) + seconds
    newest_age = now - newest_close
    maximum_age = seconds * 2 + 120
    if newest_age < -30 or newest_age > maximum_age:
        raise MarketUnavailable(
            f"Twelve Data USDNGN {timeframe} completed candle is stale "
            f"({int(max(0, newest_age))}s old)."
        )

    latest = candles[-1]
    return {
        "symbol": "USDNGN",
        "provider_symbol": "USD/NGN",
        "provider": "Twelve Data REST · USDNGN reference candles",
        "provider_role": "MARKET_DATA",
        "status": "LIVE",
        "quote_status": "OFFLINE",
        "quote_type": "fx_reference",
        "history_only": True,
        "price": float(latest["close"]),
        "bid": None,
        "ask": None,
        "spread": None,
        "digits": 4,
        "updated_at": _utc_iso(int(latest["time"])),
        "quote_error": "Twelve Data supplies reference candles only; no broker bid/ask spread is available.",
        "candles": candles,
        "timeframe": timeframe,
    }


def _market_from_provider(symbol: str, timeframe: str, limit: int, provider: str) -> dict[str, Any]:
    """Fetch one symbol/timeframe from a named provider."""
    if timeframe == "45m":
        source_limit = min(1000, max(135, limit * 3 + 6))
        source = _market_from_provider(symbol, "15m", source_limit, provider)
        candles = aggregate_45m_candles(source.get("candles") or [], limit=limit)
        if len(candles) < 40:
            raise MarketUnavailable(
                f"{provider} returned only {len(candles)} valid 45m candles aggregated from 15m history for {symbol}."
            )
        history = source.get("history_diagnostics")
        diagnostics = dict(history) if isinstance(history, dict) else {}
        diagnostics["timeframe_aggregation"] = {
            "source_timeframe": "15m", "target_timeframe": "45m",
            "source_candles_requested": source_limit,
            "target_candles_returned": len(candles),
            "method": "three exact aligned provider 15m candles; missing intervals are omitted",
        }
        return {**source, "timeframe": "45m", "source_timeframe": "15m",
                "candles": candles, "history_diagnostics": diagnostics}
    if provider == "exness" and symbol in {"XAUUSD", "BTCUSD"}:
        from app.exness import exness_market
        return exness_market(symbol, timeframe, limit=limit)
    if provider == "binance" and symbol == "BTCUSD":
        return binance_market(timeframe, limit=limit)
    if provider == "oanda":
        return _oanda_market(symbol, timeframe, limit=limit)
    if provider == "biquote" and symbol in {"XAUUSD", "USDNGN"}:
        return biquote_market(symbol, timeframe, limit=limit)
    if provider == "twelvedata" and symbol == "USDNGN":
        return twelvedata_usdngn_market(timeframe, limit=limit)
    raise MarketUnavailable(f"Provider '{provider}' does not support {symbol} {timeframe} candles.")


def _fallback_provider(symbol: str) -> str:
    """Choose configured alternate; gold has no cross-provider fallback."""
    if symbol == "XAUUSD":
        return ""
    configured = os.getenv(f"MARKET_DATA_FALLBACK_PROVIDER_{symbol}", os.getenv("MARKET_DATA_FALLBACK_PROVIDER", "oanda")).strip().lower()
    if symbol == "USDNGN":
        if configured == "twelvedata":
            return "twelvedata" if os.getenv("TWELVE_DATA_API_KEY", "").strip() else ""
        if configured in {"oanda", "biquote"}:
            # BiQuote is the configured primary for USDNGN. Use Twelve Data only
            # when explicitly selected and its credential is present.
            explicit_fallback = (
                os.getenv("MARKET_DATA_FALLBACK_PROVIDER_USDNGN", "").strip().lower()
            )
            return (
                "twelvedata"
                if explicit_fallback == "twelvedata" and os.getenv("TWELVE_DATA_API_KEY", "").strip()
                else ""
            )
    if symbol == "BTCUSD" and configured == "oanda":
        return "binance"
    # SiftingIO is retired as a V1 market-data provider.
    if configured == "siftingio":
        return ""
    return configured


def _primary_provider(symbol: str) -> str:
    """Choose the instrument-specific provider, inheriting the global mode for gold."""
    if symbol == "XAUUSD":
        requested = os.getenv("MARKET_DATA_PROVIDER_XAUUSD", "").strip().lower()
        if requested == "siftingio":
            # Ignore legacy SiftingIO overrides and fall back to the configured
            # global provider instead of continuing to request the retired API.
            requested = ""
        if not requested:
            requested = os.getenv("MARKET_DATA_PROVIDER", "exness").strip().lower()
        return requested if requested in {"exness", "oanda", "biquote"} else "exness"
    defaults = {
        "XAUUSD": "exness",
        "BTCUSD": "exness",
        "EURUSD": "oanda", "GBPUSD": "oanda", "USDJPY": "oanda",
        "AUDUSD": "oanda", "USDCAD": "oanda", "USDCHF": "oanda",
        "NZDUSD": "oanda", "USDNGN": "biquote", "EURGBP": "oanda",
    }
    if symbol not in defaults:
        raise MarketUnavailable("Unsupported symbol.")
    primary = os.getenv(f"MARKET_DATA_PROVIDER_{symbol}", defaults[symbol]).strip().lower()
    # An Exness 401/403 for the BTC REST API is a credential rejection, not a
    # transient market gap. Use the already-supported Binance public feed for
    # 15 minutes rather than paying the same failed authentication round-trip
    # on every 5m scan. A service restart or cooldown expiry retries Exness.
    if symbol == "BTCUSD" and primary == "exness" and _provider_auth_failure_active(symbol, primary):
        fallback = _fallback_provider(symbol)
        if fallback and fallback != primary:
            return fallback
    return primary


def _fallback_quote_provider(symbol: str) -> str:
    """Return a broker quote fallback; reference-only Twelve Data has no executable spread."""
    if symbol == "USDNGN":
        return ""
    return _fallback_provider(symbol)


def fetch_live_quote(symbol: str) -> dict[str, Any]:
    """Use the instrument-specific primary provider; never silently substitute a gold feed."""
    supported = {"XAUUSD", "BTCUSD", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "NZDUSD", "USDNGN", "EURGBP"}
    if symbol not in supported:
        raise MarketUnavailable("Unsupported symbol.")
    primary = _primary_provider(symbol)
    temporary_btc_fallback = (
        symbol == "BTCUSD" and primary == "binance"
        and _provider_auth_failure_active(symbol, "exness")
        and os.getenv("MARKET_DATA_PROVIDER_BTCUSD", "exness").strip().lower() == "exness"
    )
    try:
        quote = _quote_from_provider(symbol, primary)
        if temporary_btc_fallback:
            quote["provider_role"] = "FALLBACK"
            quote["primary_provider"] = "exness"
        return quote
    except MarketUnavailable as primary_error:
        _remember_provider_auth_failure(symbol, primary, primary_error)
        fallback = _fallback_quote_provider(symbol)
        if not fallback or fallback == primary:
            raise
        try:
            quote = _quote_from_provider(symbol, fallback)
            quote["provider_role"] = "FALLBACK"
            quote["primary_provider"] = primary
            quote["primary_provider_error"] = str(primary_error)[:240]
            return quote
        except MarketUnavailable as fallback_error:
            raise MarketUnavailable(
                f"{primary.upper()} primary feed failed: {primary_error}. "
                f"{fallback.upper()} fallback feed failed: {fallback_error}."
            ) from fallback_error


def _fetch_market_unchecked(symbol: str, timeframe: str, limit: int = 240) -> dict[str, Any]:
    supported = {"XAUUSD", "BTCUSD", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "NZDUSD", "USDNGN", "EURGBP"}
    if symbol not in supported:
        raise MarketUnavailable("Unsupported symbol.")
    if timeframe not in TIMEFRAME_SECONDS:
        raise MarketUnavailable("Unsupported chart timeframe.")
    if not isinstance(limit, int) or limit < 45 or limit > 1000:
        raise MarketUnavailable("Candle limit must be an integer between 45 and 1000.")
    primary = _primary_provider(symbol)
    temporary_btc_fallback = (
        symbol == "BTCUSD" and primary == "binance"
        and _provider_auth_failure_active(symbol, "exness")
        and os.getenv("MARKET_DATA_PROVIDER_BTCUSD", "exness").strip().lower() == "exness"
    )
    try:
        result = _market_from_provider(symbol, timeframe, limit, primary)
        if temporary_btc_fallback:
            result["provider_role"] = "FALLBACK"
            result["primary_provider"] = "exness"
        return result
    except MarketUnavailable as primary_error:
        _remember_provider_auth_failure(symbol, primary, primary_error)
        fallback = _fallback_provider(symbol)
        if not fallback or fallback == primary:
            raise
        try:
            result = _market_from_provider(symbol, timeframe, limit, fallback)
            result["provider_role"] = "FALLBACK"
            result["primary_provider"] = primary
            result["primary_provider_error"] = str(primary_error)[:240]
            return result
        except MarketUnavailable as fallback_error:
            raise MarketUnavailable(
                f"{primary.upper()} primary feed failed: {primary_error}. "
                f"{fallback.upper()} fallback feed failed: {fallback_error}."
            ) from fallback_error


def validate_candle_continuity(
    candles: list[dict[str, Any]], timeframe: str, symbol: str,
) -> None:
    """Check timestamp order and preserve sparse non-crypto provider history.

    Crypto trades continuously, so every adjacent BTC candle must be exactly one
    timeframe apart. FX/metals providers may omit intervals with no ticks; keep
    those real bars for chart display rather than rejecting the whole feed or
    inventing flat candles. Signal callers separately require a live spread.
    """
    seconds = TIMEFRAME_SECONDS.get(timeframe)
    if seconds is None:
        raise MarketUnavailable(f"Unsupported timeframe for continuity check: {timeframe}.")
    ordered = normalize_candles(candles)
    if len(ordered) < 2:
        raise MarketUnavailable("Insufficient distinct candles for continuity validation.")
    crypto = symbol == "BTCUSD"
    for previous, current in zip(ordered, ordered[1:]):
        gap = int(current["time"]) - int(previous["time"])
        if gap <= 0:
            raise MarketUnavailable("Candle timestamps are not strictly increasing.")
        expected_gap = candle_close_timestamp(int(previous["time"]), timeframe) - int(previous["time"]) if timeframe == "1M" else seconds
        if (int(current["time"]) == candle_close_timestamp(int(previous["time"]), timeframe)) if timeframe == "1M" else (gap == expected_gap):
            continue
        if crypto:
            raise MarketUnavailable(
                f"Missing {timeframe} candle interval for {symbol}: "
                f"expected {seconds}s between bars, received {gap}s."
            )


def fetch_market(symbol: str, timeframe: str, limit: int = 240) -> dict[str, Any]:
    """Fetch provider data and reject suspicious intraday candle gaps."""
    with MARKET_FETCH_SEMAPHORE:
        result = _fetch_market_unchecked(symbol, timeframe, limit)
    candles = result.get("candles")
    if not isinstance(candles, list):
        raise MarketUnavailable("Market provider returned no candle list.")
    validate_candle_continuity(candles, timeframe, symbol)
    return result


def calculate_trend(candles: list[dict[str, Any]], timeframe: str) -> str:
    """Return the 9/21 EMA trend using only fully completed, timestamp-verified candles."""
    bars = completed_candles(candles, timeframe)
    if len(bars) < 40:
        return "UNKNOWN"
    closes = [float(row["close"]) for row in bars]
    # Calculate both EMAs from the same history window to avoid a seed-window
    # bias that can falsely tilt the displayed trend.
    ema_window = closes[-120:]
    def ema(values: list[float], period: int) -> float:
        alpha = 2 / (period + 1)
        value = values[0]
        for item in values[1:]:
            value = alpha * item + (1 - alpha) * value
        return value
    fast, slow = ema(ema_window, 9), ema(ema_window, 21)
    return "BULLISH" if fast > slow else "BEARISH" if fast < slow else "RANGE"


def _average_true_range(bars: list[dict[str, Any]], period: int = 14) -> float:
    """Compute Wilder-style input True Range's simple average over the latest period.

    True Range includes gaps from the prior candle close; a range-only average
    understates volatility when price gaps between bars.
    """
    if period < 1 or len(bars) < period + 1:
        raise ValueError("ATR requires at least period + 1 candles.")
    true_ranges: list[float] = []
    for previous, current in zip(bars, bars[1:]):
        high = float(current["high"])
        low = float(current["low"])
        previous_close = float(previous["close"])
        true_ranges.append(max(
            high - low,
            abs(high - previous_close),
            abs(low - previous_close),
        ))
    latest = true_ranges[-period:]
    if not all(math.isfinite(value) and value >= 0 for value in latest):
        raise ValueError("ATR inputs must be finite nonnegative ranges.")
    return sum(latest) / period



def _directional_efficiency(bars: list[dict[str, Any]], lookback: int = 20) -> float:
    """Measure net directional progress against total close-to-close travel."""
    if lookback < 2 or len(bars) < lookback + 1:
        return 0.0
    closes = [float(bar["close"]) for bar in bars[-(lookback + 1):]]
    if not all(math.isfinite(value) and value > 0 for value in closes):
        return 0.0
    path = sum(abs(current - previous) for previous, current in zip(closes, closes[1:]))
    if path <= 0:
        return 0.0
    return abs(closes[-1] - closes[0]) / path


def _is_choppy_market(bars: list[dict[str, Any]], lookback: int = 20, threshold: float = 0.18) -> bool:
    """Flag low-efficiency price action; this is a conservative descriptive filter."""
    if not math.isfinite(threshold) or not 0 <= threshold <= 1:
        raise ValueError("Efficiency threshold must be between 0 and 1.")
    return _directional_efficiency(bars, lookback) < threshold


def _liquidity_sweep_evidence(
    bars: list[dict[str, Any]], lookback: int = 10,
) -> dict[str, Any]:
    """Describe completed-candle liquidity sweeps and the level reclaimed."""
    if lookback < 2:
        raise ValueError("Liquidity sweep lookback must be at least 2.")
    if len(bars) < lookback + 1:
        return {"bullish": False, "bearish": False, "lookback": lookback,
                "sell_side_level": None, "buy_side_level": None,
                "swept_low": None, "swept_high": None}
    prior = bars[-lookback-1:-1]
    last = bars[-1]
    sell_side_level = min(float(row["low"]) for row in prior)
    buy_side_level = max(float(row["high"]) for row in prior)
    low = float(last["low"])
    high = float(last["high"])
    close = float(last["close"])
    bullish = low < sell_side_level and close > sell_side_level
    bearish = high > buy_side_level and close < buy_side_level
    return {
        "bullish": bullish, "bearish": bearish, "lookback": lookback,
        "sell_side_level": sell_side_level, "buy_side_level": buy_side_level,
        "swept_low": low if bullish else None,
        "swept_high": high if bearish else None,
        "bullish_reclaim_distance": close - sell_side_level if bullish else None,
        "bearish_reclaim_distance": buy_side_level - close if bearish else None,
    }


def _confirmed_swing_structure(
    bars: list[dict[str, Any]], left: int = 2, right: int = 2,
) -> dict[str, Any]:
    """Detect BOS/CHoCH only when pivot highs/lows are confirmed by right bars."""
    if left < 1 or right < 1:
        raise ValueError("Swing confirmation windows must be positive.")
    pivot_highs: list[tuple[int, float]] = []
    pivot_lows: list[tuple[int, float]] = []
    for index in range(left, len(bars) - right):
        high = float(bars[index]["high"])
        low = float(bars[index]["low"])
        neighborhood = bars[index-left:index+right+1]
        if all(high >= float(item["high"]) for item in neighborhood) and any(
            high > float(item["high"]) for item in neighborhood if item is not bars[index]
        ):
            pivot_highs.append((index, high))
        if all(low <= float(item["low"]) for item in neighborhood) and any(
            low < float(item["low"]) for item in neighborhood if item is not bars[index]
        ):
            pivot_lows.append((index, low))

    last_index = len(bars) - 1
    confirmed_highs = [item for item in pivot_highs if item[0] + right <= last_index]
    confirmed_lows = [item for item in pivot_lows if item[0] + right <= last_index]
    swing_high = confirmed_highs[-1][1] if confirmed_highs else float(bars[-1]["high"])
    swing_low = confirmed_lows[-1][1] if confirmed_lows else float(bars[-1]["low"])

    prior_bias = "RANGE"
    if len(confirmed_highs) >= 2 and len(confirmed_lows) >= 2:
        high_direction = confirmed_highs[-1][1] - confirmed_highs[-2][1]
        low_direction = confirmed_lows[-1][1] - confirmed_lows[-2][1]
        if high_direction > 0 and low_direction > 0:
            prior_bias = "BULLISH"
        elif high_direction < 0 and low_direction < 0:
            prior_bias = "BEARISH"

    close = float(bars[-1]["close"])
    bullish_break = bool(confirmed_highs and close > confirmed_highs[-1][1])
    bearish_break = bool(confirmed_lows and close < confirmed_lows[-1][1])
    bullish_choch = bullish_break and prior_bias == "BEARISH"
    bearish_choch = bearish_break and prior_bias == "BULLISH"
    return {
        "swing_high": swing_high, "swing_low": swing_low,
        "bullish_bos": bullish_break and not bullish_choch,
        "bearish_bos": bearish_break and not bearish_choch,
        "bullish_choch": bullish_choch, "bearish_choch": bearish_choch,
        "prior_bias": prior_bias,
    }



def _supply_demand_alignment_passes(context: dict[str, Any]) -> bool:
    """Require a meaningful matching zone within one ATR of the signal price."""
    zone = context.get("nearest_zone")
    strength = zone.get("strength_score") if isinstance(zone, dict) else None
    distance = context.get("distance_atr")
    return bool(
        context.get("status") in {"IN_ZONE", "NEAR_ZONE"}
        and isinstance(strength, (int, float)) and not isinstance(strength, bool)
        and math.isfinite(strength) and strength >= 40
        and isinstance(distance, (int, float)) and not isinstance(distance, bool)
        and math.isfinite(distance) and 0 <= distance <= 1.0
    )


def _supply_demand_context(bars: list[dict[str, Any]], *, price: float, side: str, atr: float) -> dict[str, Any]:
    """Summarize the nearest active supply/demand zone for a side."""
    detected = detect_supply_demand_zones(bars, atr=atr, left=3, right=3, tolerance_atr=0.5)
    key = "demand" if side == "BUY" else "supply"
    zones = [
        zone for zone in detected[key]
        if zone.get("zone_status") == "ACTIVE" and not zone.get("invalidated")
    ]
    if not zones:
        return {
            "side": key.upper(), "status": "NO_CONFIRMED_ZONE", "nearest_zone": None,
            "distance_atr": None, "evidence_label": detected["evidence_label"],
        }

    def distance(zone: dict[str, Any]) -> float:
        if zone["lower"] <= price <= zone["upper"]:
            return 0.0
        return min(abs(price - zone["lower"]), abs(price - zone["upper"]))

    nearest = min(zones, key=distance)
    distance_atr = distance(nearest) / atr
    status = "IN_ZONE" if distance_atr == 0 else "NEAR_ZONE" if distance_atr <= 1.0 else "DISTANT"
    return {
        "side": key.upper(), "status": status,
        "nearest_zone": {
            "lower": nearest["lower"], "upper": nearest["upper"],
            "midpoint": nearest["midpoint"], "pivot_count": nearest["pivot_count"],
            "touch_count": nearest["touch_count"], "strength_score": nearest["strength_score"],
            "last_seen": nearest["last_seen"], "last_reaction": nearest["last_reaction"],
            "zone_status": nearest["zone_status"], "freshness": nearest["freshness"],
        },
        "distance_atr": round(distance_atr, 4), "evidence_label": detected["evidence_label"],
    }


def _select_primary_zone_context(
    demand: dict[str, Any], supply: dict[str, Any], *, ambiguity_atr: float = 0.2,
) -> tuple[str | None, dict[str, Any] | None, bool]:
    """Choose the closest active zone; do not guess when both sides are equally close."""
    eligible = [
        ("BUY", demand), ("SELL", supply),
    ]
    eligible = [
        item for item in eligible
        if item[1].get("status") in {"IN_ZONE", "NEAR_ZONE"}
        and isinstance(item[1].get("nearest_zone"), dict)
    ]
    eligible.sort(key=lambda item: float(item[1].get("distance_atr") or 0.0))
    if not eligible:
        return None, None, False
    if len(eligible) > 1:
        first_distance = float(eligible[0][1].get("distance_atr") or 0.0)
        second_distance = float(eligible[1][1].get("distance_atr") or 0.0)
        if abs(first_distance - second_distance) < ambiguity_atr:
            return None, None, True
    return eligible[0][0], eligible[0][1], False


def _zone_reaction_evidence(
    candle: dict[str, Any], zone_context: dict[str, Any], side: str,
) -> dict[str, Any]:
    """Confirm a completed rejection or sweep-and-reclaim at an active zone."""
    zone = zone_context.get("nearest_zone")
    result: dict[str, Any] = {
        "side": side,
        "confirmed": False,
        "rejection_confirmed": False,
        "sweep_reclaim_confirmed": False,
        "candle_touched": False,
        "reason": "Waiting for price to revisit the active zone.",
    }
    if (
        side not in {"BUY", "SELL"} or not isinstance(zone, dict)
        or zone_context.get("status") not in {"IN_ZONE", "NEAR_ZONE"}
    ):
        result["reason"] = "No active matching zone is close enough to confirm a reaction."
        return result
    try:
        opening, high, low, close = (
            float(candle[key]) for key in ("open", "high", "low", "close")
        )
        lower = float(zone["lower"])
        upper = float(zone["upper"])
        midpoint = float(zone.get("midpoint", (lower + upper) / 2))
    except (KeyError, TypeError, ValueError, OverflowError):
        result["reason"] = "Zone or completed candle data is invalid."
        return result
    values = (opening, high, low, close, lower, upper, midpoint)
    if not all(math.isfinite(value) for value in values) or high <= low or upper < lower:
        result["reason"] = "Zone or completed candle data is invalid."
        return result
    touched = low <= upper and high >= lower
    candle_range = high - low
    body_ratio = abs(close - opening) / candle_range
    close_location = (close - low) / candle_range
    rejected = (
        touched and close > opening and close >= midpoint
        and body_ratio >= 0.2 and close_location >= 0.6
        if side == "BUY" else
        touched and close < opening and close <= midpoint
        and body_ratio >= 0.2 and close_location <= 0.4
    )
    swept = (
        low < lower and close > midpoint
        if side == "BUY" else
        high > upper and close < midpoint
    )
    result.update({
        "candle_touched": touched,
        "rejection_confirmed": rejected,
        "sweep_reclaim_confirmed": swept,
        "confirmed": rejected or swept,
        "reason": (
            "Completed candle rejected the demand/support zone."
            if rejected and side == "BUY" else
            "Completed candle rejected the supply/resistance zone."
            if rejected and side == "SELL" else
            "Completed candle swept and reclaimed the demand/support zone."
            if swept and side == "BUY" else
            "Completed candle swept and reclaimed the supply/resistance zone."
            if swept and side == "SELL" else
            "Price reached the zone but has not closed with a confirmed rejection or sweep-and-reclaim."
            if touched else
            "Waiting for a completed candle to revisit the active zone."
        ),
    })
    return result


def _breakout_candle_has_conviction(candle: dict[str, Any], side: str, min_body_ratio: float = 0.45) -> bool:
    """Require a BOS/CHoCH candle to close decisively in its breakout direction.

    A candle with a small body or a close back near the opposite end of its
    range is treated as weak breakout evidence (potential false break).
    """
    if side not in {"BUY", "SELL"} or not math.isfinite(min_body_ratio) or not 0 < min_body_ratio <= 1:
        return False
    try:
        opening, high, low, close = (float(candle[key]) for key in ("open", "high", "low", "close"))
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
    values = (opening, high, low, close)
    if not all(math.isfinite(value) for value in values) or high <= low:
        return False
    candle_range = high - low
    body_ratio = abs(close - opening) / candle_range
    close_location = (close - low) / candle_range
    if body_ratio < min_body_ratio:
        return False
    if side == "BUY":
        return close > opening and close_location >= 0.70
    return close < opening and close_location <= 0.30


def _structure_retest_evidence(
    bars: list[dict[str, Any]], side: str, level: float, atr: float,
    lookback: int = 6, tolerance_atr: float = 0.25,
) -> dict[str, Any]:
    """Confirm a prior close-through of structure followed by a shallow, rejected retest.

    The breakout must occur on an earlier completed candle. The latest candle
    must revisit the level, hold it on close, and reject in the trade direction.
    This deliberately avoids treating the initial BOS candle as an entry.
    """
    result: dict[str, Any] = {
        "confirmed": False, "side": side, "level": level if isinstance(level, (int, float)) else None,
        "breakout_age_bars": None, "tolerance": None, "reason": "No completed structure retest found.",
    }
    if (
        side not in {"BUY", "SELL"} or not math.isfinite(float(level))
        or not math.isfinite(float(atr)) or atr <= 0
        or not isinstance(lookback, int) or lookback < 1
        or not math.isfinite(float(tolerance_atr)) or tolerance_atr <= 0
        or len(bars) < 3
    ):
        result["reason"] = "Insufficient or invalid data for retest confirmation."
        return result

    level = float(level)
    tolerance = float(atr) * float(tolerance_atr)
    result["tolerance"] = tolerance

    # Find the most recent close that crossed the confirmed level. The current
    # candle is intentionally excluded: it is the retest, not the breakout.
    first_index = max(1, len(bars) - lookback - 1)
    breakout_index = None
    for index in range(first_index, len(bars) - 1):
        try:
            previous_close = float(bars[index - 1]["close"])
            breakout_close = float(bars[index]["close"])
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        crossed = (
            previous_close <= level and breakout_close > level
            if side == "BUY"
            else previous_close >= level and breakout_close < level
        )
        if crossed:
            breakout_index = index

    if breakout_index is None:
        return result

    # A close back through the level after the breakout invalidates that break.
    intervening = bars[breakout_index + 1:-1]
    try:
        invalidated = any(
            float(bar["close"]) <= level if side == "BUY"
            else float(bar["close"]) >= level
            for bar in intervening
        )
    except (KeyError, TypeError, ValueError, OverflowError):
        result["reason"] = "Invalid candle data in the retest sequence."
        return result
    if invalidated:
        result["reason"] = "The breakout level was lost before the retest."
        return result

    try:
        candle = bars[-1]
        opening, high, low, close = (
            float(candle[key]) for key in ("open", "high", "low", "close")
        )
    except (KeyError, TypeError, ValueError, OverflowError):
        result["reason"] = "Latest candle is invalid."
        return result

    if not all(math.isfinite(value) for value in (opening, high, low, close)) or high <= low:
        result["reason"] = "Latest candle has invalid range data."
        return result

    candle_range = high - low
    body_ratio = abs(close - opening) / candle_range
    close_location = (close - low) / candle_range
    if side == "BUY":
        touched = low <= level + tolerance and low >= level - tolerance
        rejected = close > level and close > opening and close_location >= 0.60
    else:
        touched = high >= level - tolerance and high <= level + tolerance
        rejected = close < level and close < opening and close_location <= 0.40

    confirmed = touched and rejected and body_ratio >= 0.25
    result.update({
        "confirmed": confirmed,
        "breakout_age_bars": len(bars) - 1 - breakout_index,
        "body_ratio": round(body_ratio, 4),
        "close_location": round(close_location, 4),
        "touched_level": touched,
        "rejection_confirmed": rejected and body_ratio >= 0.25,
        "reason": (
            "Earlier BOS level was retested and rejected on a completed candle."
            if confirmed else
            "BOS level has not produced a sufficiently strong retest rejection."
        ),
    })
    return result


def _is_late_displacement(candle: dict[str, Any], atr: float, max_range_atr: float = 2.5) -> bool:
    """Flag an entry candle whose full range is already excessively extended."""
    if not math.isfinite(atr) or atr <= 0 or not math.isfinite(max_range_atr) or max_range_atr <= 0:
        return True
    try:
        candle_range = float(candle["high"]) - float(candle["low"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return True
    if not math.isfinite(candle_range) or candle_range < 0:
        return True
    return candle_range >= atr * max_range_atr


def _validate_risk_levels(
    side: str, entry: float, stop_loss: float, risk: float,
    take_profits: list[float],
) -> bool:
    """Check finite, correctly sided stop and minimum 1R/2R/3R/4R target distances."""
    values = [entry, stop_loss, risk, *take_profits]
    if len(take_profits) != 4 or not all(math.isfinite(value) for value in values):
        return False
    if risk <= 0 or (side == "BUY" and stop_loss >= entry) or (
        side == "SELL" and stop_loss <= entry
    ):
        return False
    if side not in {"BUY", "SELL"}:
        return False
    distances = (
        [target - entry for target in take_profits]
        if side == "BUY" else [entry - target for target in take_profits]
    )
    actual_rr = [distance / risk for distance in distances]
    return all(distance > 0 for distance in distances) and all(
        math.isfinite(actual) and actual + 1e-9 >= required
        for actual, required in zip(actual_rr, (1.0, 2.0, 3.0, 4.0))
    )


def _validate_spread_risk(risk: float, spread: float | None) -> bool:
    """Require finite nonnegative spread and at least a 2x stop/spread buffer."""
    if not math.isfinite(risk) or risk <= 0:
        return False
    if spread is None:
        return True
    if not math.isfinite(spread) or spread < 0:
        return False
    return spread == 0 or risk >= spread * 2


def build_quality_zone_trade_plan(
    candles: list[dict[str, Any]],
    timeframe: str,
    side: str,
    zone_context: dict[str, Any] | None,
    spread: float | None,
) -> dict[str, Any]:
    """Build a conservative four-target plan for a high-quality active zone.

    The entry is the completed close while price is inside the zone, or the
    zone midpoint when price is approaching from the correct side. It never
    chases price after it has moved through the zone.
    """
    side = str(side or "").upper()
    if side not in {"BUY", "SELL"}:
        return {"status": "REJECTED", "reason": "A BUY or SELL zone direction is required."}
    try:
        bars = completed_candles(normalize_candles(candles), timeframe)
    except (MarketUnavailable, TypeError, ValueError, OverflowError):
        bars = []
    if len(bars) < 40:
        return {"status": "REJECTED", "reason": "At least 40 completed candles are required to build a zone trade plan."}
    context = zone_context if isinstance(zone_context, dict) else {}
    zone = context.get("nearest_zone")
    if not isinstance(zone, dict):
        return {"status": "REJECTED", "reason": "The active zone boundaries are unavailable."}
    try:
        lower = float(zone.get("lower"))
        upper = float(zone.get("upper"))
        midpoint = float(zone.get("midpoint", (lower + upper) / 2))
        entry_reference = float(bars[-1]["close"])
        atr = float(_average_true_range(bars, 14))
        last_low = float(bars[-1]["low"])
        last_high = float(bars[-1]["high"])
        spread_value = float(spread) if spread is not None else None
    except (TypeError, ValueError, KeyError, OverflowError):
        return {"status": "REJECTED", "reason": "Zone, candle or spread values are invalid."}
    if not all(math.isfinite(value) for value in (lower, upper, midpoint, entry_reference, atr, last_low, last_high)):
        return {"status": "REJECTED", "reason": "Zone or candle values are not finite."}
    if lower <= 0 or upper <= lower or midpoint < lower or midpoint > upper or atr <= 0:
        return {"status": "REJECTED", "reason": "The active zone or ATR failed validation."}
    inside_zone = lower <= entry_reference <= upper
    if side == "BUY":
        if entry_reference < lower:
            return {"status": "REJECTED", "reason": "Price has moved below the demand zone; wait for a fresh zone reaction."}
        entry = entry_reference if inside_zone else midpoint
        stop_loss = min(last_low, lower) - 0.15 * atr
        risk = entry - stop_loss
        targets = [entry + risk * multiple for multiple in (1, 2, 3, 4)]
    else:
        if entry_reference > upper:
            return {"status": "REJECTED", "reason": "Price has moved above the supply zone; wait for a fresh zone reaction."}
        entry = entry_reference if inside_zone else midpoint
        stop_loss = max(last_high, upper) + 0.15 * atr
        risk = stop_loss - entry
        targets = [entry - risk * multiple for multiple in (1, 2, 3, 4)]
    if not _validate_risk_levels(side, entry, stop_loss, risk, targets):
        return {"status": "REJECTED", "reason": "The proposed entry, stop-loss or four targets failed risk validation."}
    if spread_value is None or not math.isfinite(spread_value) or spread_value < 0:
        return {"status": "REJECTED", "reason": "A valid live spread is required before a zone setup can become tradeable."}
    if not _validate_spread_risk(risk, spread_value):
        return {"status": "REJECTED", "reason": "The stop distance is too small relative to the live spread."}
    return {
        "status": "READY",
        "entry": entry,
        "stop_loss": stop_loss,
        "take_profits": targets,
        "rr": [1.0, 2.0, 3.0, 4.0],
        "risk_distance": risk,
        "atr": atr,
        "entry_style": "ZONE_TOUCH" if inside_zone else "ZONE_MIDPOINT_LIMIT",
        "entry_reference_price": entry_reference,
    }


def _rule_alignment_components(
    side: str, timeframe: str, trend: str, higher_trend: str,
    structure: dict[str, Any], sweep_evidence: dict[str, Any],
    candle: dict[str, Any], zone_context: dict[str, Any],
    risk: float, spread: float | None,
    retest_evidence: dict[str, Any] | None = None,
) -> dict[str, int]:
    """Return a readable weighted evidence breakdown; values are points, not probabilities."""
    if side not in {"BUY", "SELL"}:
        return {"base": 0, "higher_timeframe": 0, "structure": 0, "candle": 0,
                "zone_strength": 0, "zone_proximity": 0, "liquidity_sweep": 0,
                "spread_buffer": 0, "score": 0}

    # The zone reaction determines the candidate side. Local EMA disagreement is
    # a bounded penalty in analyze(), not a reason to erase every evidence point.
    # Higher-timeframe alignment must be measured against the candidate side,
    # not against a possibly opposing local EMA trend.
    expected_trend = "BULLISH" if side == "BUY" else "BEARISH"
    components: dict[str, int] = {"base": 35, "higher_timeframe": 0, "structure": 0,
        "candle": 0, "zone_strength": 0, "zone_proximity": 0,
        "liquidity_sweep": 0, "spread_buffer": 0}
    if timeframe == "4h":
        components["higher_timeframe"] = 10
    elif higher_trend == expected_trend:
        components["higher_timeframe"] = 15
    aligned_bos = structure.get("bullish_bos" if side == "BUY" else "bearish_bos")
    aligned_choch = structure.get("bullish_choch" if side == "BUY" else "bearish_choch")
    if aligned_bos:
        components["structure"] = 15
    elif aligned_choch:
        components["structure"] = 12
    if _breakout_candle_has_conviction(candle, side) or (
        isinstance(retest_evidence, dict) and retest_evidence.get("confirmed") is True
    ):
        components["candle"] = 10
    zone = zone_context.get("nearest_zone")
    strength = zone.get("strength_score") if isinstance(zone, dict) else None
    distance = zone_context.get("distance_atr")
    if isinstance(strength, (int, float)) and not isinstance(strength, bool) and math.isfinite(strength):
        components["zone_strength"] = int(round(min(10, max(0, float(strength)) * 0.10)))
    if isinstance(distance, (int, float)) and not isinstance(distance, bool) and math.isfinite(distance) and 0 <= distance <= 1:
        components["zone_proximity"] = int(round(10 * (1 - float(distance))))
    if sweep_evidence.get("bullish" if side == "BUY" else "bearish"):
        components["liquidity_sweep"] = 10
    if spread is not None and math.isfinite(spread) and spread > 0 and math.isfinite(risk) and risk >= spread * 4:
        components["spread_buffer"] = 10
    components["score"] = min(85, sum(components.values()))
    return components


def _rule_alignment_score(
    side: str, timeframe: str, trend: str, higher_trend: str,
    structure: dict[str, Any], sweep_evidence: dict[str, Any],
    candle: dict[str, Any], zone_context: dict[str, Any],
    risk: float, spread: float | None,
    retest_evidence: dict[str, Any] | None = None,
) -> int:
    """Compute the capped weighted evidence score (not a win probability)."""
    return _rule_alignment_components(side, timeframe, trend, higher_trend, structure,
        sweep_evidence, candle, zone_context, risk, spread, retest_evidence)["score"]

def analyze(
    candles: list[dict[str, Any]],
    symbol: str,
    timeframe: str,
    spread: float | None,
    higher_timeframe_candles: list[dict[str, Any]] | None = None,
    *,
    include_last_completed: bool = False,
) -> dict[str, Any]:
    """Zone-first setup detector: supply/demand is the location, candle reaction is the trigger."""
    bars = normalize_candles(candles) if include_last_completed else normalize_candles(candles)[:-1]
    if len(bars) < 40:
        return no_setup("Not enough completed candles to map reliable supply/demand and support/resistance zones.")

    closes = [bar["close"] for bar in bars]
    highs = [bar["high"] for bar in bars]
    lows = [bar["low"] for bar in bars]
    last = bars[-1]
    previous = bars[-2]
    price = float(last["close"])
    atr = _average_true_range(bars, 14)
    if not math.isfinite(atr) or atr <= 0:
        return no_setup("ATR is unavailable; waiting for reliable completed-candle range data.")

    def ema(values: list[float], period: int) -> float:
        alpha = 2 / (period + 1)
        value = values[0]
        for item in values[1:]:
            value = alpha * item + (1 - alpha) * value
        return value

    ema_window = closes[-120:]
    fast, slow = ema(ema_window, 9), ema(ema_window, 21)
    trend = "BULLISH" if fast > slow else "BEARISH" if fast < slow else "RANGE"

    demand_context = _supply_demand_context(bars, price=price, side="BUY", atr=atr)
    supply_context = _supply_demand_context(bars, price=price, side="SELL", atr=atr)
    candidate_side, zone_context, ambiguous_zone = _select_primary_zone_context(
        demand_context, supply_context,
    )

    def waiting_result(
        reason: str,
        *,
        state: str = "WATCHING",
        pending: list[str] | None = None,
        reaction: dict[str, Any] | None = None,
        higher_trend: str = "UNKNOWN",
    ) -> dict[str, Any]:
        result = no_setup(reason)
        result.update({
            "setup_state": state,
            "candidate_side": candidate_side,
            "pending_conditions": list(pending or []),
            "supply_demand_context": zone_context,
            "support_resistance_context": zone_context,
            "zone_candidates": {
                "demand_support": demand_context,
                "supply_resistance": supply_context,
                "ambiguous": ambiguous_zone,
            },
            "zone_reaction_evidence": reaction or {},
            "signal_time": _utc_iso(last["time"]),
            "trend": trend,
            "higher_timeframe_trend": higher_trend,
        })
        return result

    if ambiguous_zone:
        return waiting_result(
            "Price is similarly close to demand/support and supply/resistance; waiting for a clearer zone reaction.",
            pending=["Wait for price to distinguish the nearest active zone before assigning a direction."],
        )
    if candidate_side is None or zone_context is None:
        return waiting_result(
            "No sufficiently strong matching supply/demand zone is within 1.0 ATR; wait for an active zone to form nearby.",
            pending=["Wait for price to approach a confirmed demand/support or supply/resistance zone."],
        )

    zone = zone_context.get("nearest_zone")
    strength = zone.get("strength_score") if isinstance(zone, dict) else None
    if not _supply_demand_alignment_passes(zone_context):
        return waiting_result(
            "No sufficiently strong matching supply/demand zone is within 1.0 ATR; wait for a stronger active zone.",
            pending=["Wait for a stronger, active matching zone within 1.0 ATR."],
        )

    reaction = _zone_reaction_evidence(last, zone_context, candidate_side)
    if not reaction["confirmed"]:
        return waiting_result(
            reaction["reason"],
            state="WATCHING",
            pending=[
                "Wait for a completed candle to reject or sweep-and-reclaim the selected zone.",
            ],
            reaction=reaction,
        )

    # V1 evaluates each execution timeframe independently. The optional
    # higher_timeframe_candles argument is retained for compatibility with
    # research/tests, but the production V1 path does not pass it.
    higher_trend = "NOT_USED"
    if higher_timeframe_candles and timeframe != "4h":
        higher_bars = (
            normalize_candles(higher_timeframe_candles)
            if include_last_completed else normalize_candles(higher_timeframe_candles)[:-1]
        )
        if len(higher_bars) >= 40:
            higher_closes = [bar["close"] for bar in higher_bars]
            higher_fast = ema(higher_closes[-120:], 9)
            higher_slow = ema(higher_closes[-120:], 21)
            higher_trend = "BULLISH" if higher_fast > higher_slow else "BEARISH" if higher_fast < higher_slow else "RANGE"

    structure = _confirmed_swing_structure(bars)
    recent_high = structure["swing_high"]
    recent_low = structure["swing_low"]
    bullish_bos = structure["bullish_bos"]
    bearish_bos = structure["bearish_bos"]
    bullish_choch = structure["bullish_choch"]
    bearish_choch = structure["bearish_choch"]
    sweep_evidence = _liquidity_sweep_evidence(bars, lookback=10)
    bullish_sweep = sweep_evidence["bullish"]
    bearish_sweep = sweep_evidence["bearish"]
    bullish_retest = _structure_retest_evidence(bars, "BUY", recent_high, atr)
    bearish_retest = _structure_retest_evidence(bars, "SELL", recent_low, atr)

    if _is_late_displacement(last, atr):
        return waiting_result(
            "Late entry blocked: the completed zone-rejection candle is at least 2.5 ATR wide; wait for a controlled revisit.",
            state="DEVELOPING",
            pending=["Wait for price to revisit the same zone with a smaller completed rejection candle."],
            reaction=reaction,
            higher_trend=higher_trend,
        )

    side = candidate_side
    reasons: list[str] = [
        (
            "Primary location: confirmed demand/support zone "
            if side == "BUY" else
            "Primary location: confirmed supply/resistance zone "
        ) + f"{zone['lower']:.5f}–{zone['upper']:.5f} "
        + f"(strength {strength}/100, {zone_context['distance_atr']:.2f} ATR away).",
        reaction["reason"],
    ]

    if side == "BUY":
        if bullish_bos: reasons.append("Supporting bullish break of structure (BOS) is present.")
        if bullish_choch: reasons.append("Supporting bullish change of character (CHoCH) is present.")
        if bullish_sweep: reasons.append("Supporting sell-side liquidity sweep is present.")
        sl = min(float(last["low"]), float(zone["lower"])) - 0.15 * atr
        risk = price - sl
        tp1, tp2, tp3, tp4 = price + risk, price + 2 * risk, price + 3 * risk, price + 4 * risk
    else:
        if bearish_bos: reasons.append("Supporting bearish break of structure (BOS) is present.")
        if bearish_choch: reasons.append("Supporting bearish change of character (CHoCH) is present.")
        if bearish_sweep: reasons.append("Supporting buy-side liquidity sweep is present.")
        sl = max(float(last["high"]), float(zone["upper"])) + 0.15 * atr
        risk = sl - price
        tp1, tp2, tp3, tp4 = price - risk, price - 2 * risk, price - 3 * risk, price - 4 * risk

    reasons.append("V1 evaluates this timeframe independently; higher-timeframe alignment is not used for setup eligibility.")
    if trend != ("BULLISH" if side == "BUY" else "BEARISH"):
        reasons.append("The zone reaction is counter to the local EMA trend; local EMA direction is informational, not a cross-timeframe veto.")
    if higher_trend not in {"NOT_REQUIRED", "NOT_USED", "BULLISH" if side == "BUY" else "BEARISH"}:
        reasons.append("Optional research context reports " + higher_trend + "; it does not control V1 eligibility.")

    if not _validate_risk_levels(side, price, sl, risk, [tp1, tp2, tp3, tp4]):
        return waiting_result(
            "Zone reaction is confirmed, but stop-loss or take-profit levels failed risk validation.",
            state="DEVELOPING",
            pending=["Wait for a valid stop beyond the selected zone and positive risk distance."],
            reaction=reaction,
            higher_trend=higher_trend,
        )
    if not _validate_spread_risk(risk, spread):
        return waiting_result(
            "Zone reaction is confirmed, but spread is too large or unavailable for the proposed stop distance.",
            state="DEVELOPING",
            pending=["Wait for spread to fall within the risk limit."],
            reaction=reaction,
            higher_trend=higher_trend,
        )

    selected_retest = bullish_retest if side == "BUY" else bearish_retest
    confidence_components = _rule_alignment_components(
        side, timeframe, trend, higher_trend, structure, sweep_evidence,
        last, zone_context, risk, spread, selected_retest,
    )
    expected_trend = "BULLISH" if side == "BUY" else "BEARISH"
    local_trend_adjustment = 0 if trend == expected_trend else -8
    higher_timeframe_adjustment = (
        0 if higher_trend in {"NOT_REQUIRED", "NOT_USED", expected_trend} else -6
    )
    confidence_before_adjustments = confidence_components["score"]
    confidence = max(
        45,
        min(85, confidence_before_adjustments + local_trend_adjustment + higher_timeframe_adjustment),
    )
    confidence_breakdown = {
        **confidence_components,
        "score_before_adjustments": confidence_before_adjustments,
        "local_trend_adjustment": local_trend_adjustment,
        "higher_timeframe_conflict_adjustment": higher_timeframe_adjustment,
        "score": confidence,
    }

    candle_range = max(float(last["high"]) - float(last["low"]), 1e-12)
    candle_body_ratio = abs(float(last["close"]) - float(last["open"])) / candle_range
    sniper_sweep = bullish_sweep if side == "BUY" else bearish_sweep
    sniper_bos = bullish_bos if side == "BUY" else bearish_bos
    sniper = bool(
        sniper_sweep and sniper_bos and candle_body_ratio >= 0.65
        and spread is not None and spread > 0
        and risk >= spread * 4
    )
    if sniper:
        reasons.append("SNIPER qualification: zone rejection + liquidity sweep + structure break + strong displacement and an adequate spread buffer.")

    reasons.append(
        "Support/resistance and supply/demand zone reaction is the primary setup trigger; BOS/CHoCH and trend are supporting evidence."
    )
    return {
        "status": side,
        "side": side,
        "setup_state": "CONFIRMED",
        "candidate_side": None,
        "pending_conditions": [],
        "entry_style": "SNIPER" if sniper else "STANDARD",
        "supply_demand_context": zone_context,
        "support_resistance_context": zone_context,
        "zone_reaction_evidence": reaction,
        "zone_candidates": {
            "demand_support": demand_context,
            "supply_resistance": supply_context,
            "ambiguous": False,
        },
        "structure_evidence": {
            "confirmed_swing_high": recent_high, "confirmed_swing_low": recent_low,
            "prior_bias": structure["prior_bias"],
            "bullish_bos": bullish_bos, "bearish_bos": bearish_bos,
            "bullish_choch": bullish_choch, "bearish_choch": bearish_choch,
        },
        "liquidity_sweep_evidence": sweep_evidence,
        "structure_retest_evidence": selected_retest,
        "entry": price, "stop_loss": sl,
        "take_profits": [tp1, tp2, tp3, tp4], "rr": [1.0, 2.0, 3.0, 4.0],
        "confidence": confidence,
        "confidence_breakdown": confidence_breakdown,
        "confidence_label": "Rule-alignment score; not win probability",
        "reasons": reasons,
        "invalidation": (
            f"Setup invalid if a completed {timeframe} candle closes beyond stop-loss {sl:.5f}, "
            "or the selected zone is invalidated by a completed close through its far edge."
        ),
        "signal_time": _utc_iso(last["time"]),
        "trend": trend,
        "higher_timeframe_trend": higher_trend,
        "spread": spread,
    }


def no_setup(reason: str) -> dict[str, Any]:
    return {
        "status": "NO SETUP", "side": "NO SETUP", "entry": None, "stop_loss": None,
        "take_profits": [], "rr": None, "confidence": None, "reasons": [reason],
        "invalidation": "No active setup; wait for new completed candles.",
        "signal_time": datetime.now(timezone.utc).isoformat(), "trend": "UNKNOWN",
    }



def siftingio_history_diagnostics(timeframe: str, limit: int = 240) -> dict[str, Any]:
    """Inspect raw SiftingIO XAUUSD history without quote fetches or signal generation."""
    if timeframe not in TIMEFRAME_SECONDS:
        raise MarketUnavailable("Timeframe must be 5m, 15m, 30m, 1h, or 4h.")
    if not isinstance(limit, int) or limit < 40 or limit > 1000:
        raise MarketUnavailable("Diagnostic limit must be between 40 and 1000.")

    source_timeframe = "1h" if timeframe == "4h" else timeframe
    source_seconds = TIMEFRAME_SECONDS[source_timeframe]
    source_limit = min(limit * (4 if timeframe == "4h" else 1) + 8, 2000)
    now = datetime.now(timezone.utc)
    start = now - timedelta(seconds=source_seconds * source_limit * 2)
    params = {
        "start": start.isoformat().replace("+00:00", "Z"),
        "end": now.isoformat().replace("+00:00", "Z"),
        "interval": SIFTINGIO_INTERVAL[source_timeframe],
        "limit": str(source_limit),
        "order": "desc",
    }
    rows, meta, history_pages_fetched = _siftingio_history_pages(params)
    if not rows:
        raise MarketUnavailable("SiftingIO historical response has no data array.")

    valid = []
    invalid_rows = 0
    raw_times = []
    for row in rows:
        if not isinstance(row, dict):
            invalid_rows += 1
            continue
        try:
            stamp, _ = _siftingio_timestamp(row.get("t"))
            raw_times.append(stamp)
            values = (row["o"], row["h"], row["l"], row["c"])
            if any(isinstance(value, bool) for value in values):
                raise ValueError("boolean OHLC")
            opening, high, low, close = (float(value) for value in values)
            if not all(math.isfinite(value) for value in (opening, high, low, close)):
                raise ValueError("non-finite OHLC")
            if opening <= 0 or low <= 0 or high < low or low > min(opening, close) or high < max(opening, close):
                raise ValueError("invalid OHLC geometry")
            if stamp % source_seconds:
                raise ValueError("misaligned timestamp")
            valid.append({"time": stamp, "open": opening, "high": high, "low": low, "close": close})
        except (KeyError, TypeError, ValueError, OverflowError, MarketUnavailable):
            invalid_rows += 1

    valid.sort(key=lambda item: item["time"])
    unique = {item["time"]: item for item in valid}
    valid = list(unique.values())
    intervals = [valid[i]["time"] - valid[i - 1]["time"] for i in range(1, len(valid))]
    gaps = [
        {"after": valid[i - 1]["time"], "before": valid[i]["time"],
         "missing_intervals": max(0, intervals[i - 1] // source_seconds - 1)}
        for i in range(1, len(valid)) if intervals[i - 1] > source_seconds
    ]
    complete_4h = None
    if timeframe == "4h":
        buckets: dict[int, set[int]] = {}
        for candle in valid:
            bucket = (candle["time"] // 14400) * 14400
            buckets.setdefault(bucket, set()).add(candle["time"])
        complete_4h = sum(
            all(bucket + offset * 3600 in stamps for offset in range(4))
            and bucket + 14400 <= int(now.timestamp())
            for bucket, stamps in buckets.items()
        )

    return {
        "symbol": "XAUUSD",
        "provider": "SiftingIO",
        "timeframe": timeframe,
        "source_interval": source_timeframe,
        "requested_start": params["start"],
        "requested_end": params["end"],
        "requested_limit": source_limit,
        "returned_rows": len(rows),
        "history_pages_fetched": history_pages_fetched,
        "valid_unique_rows": len(valid),
        "invalid_rows": invalid_rows,
        "oldest_valid_candle_at": _utc_iso(valid[0]["time"]) if valid else None,
        "newest_valid_candle_at": _utc_iso(valid[-1]["time"]) if valid else None,
        "newest_valid_candle_age_seconds": round(now.timestamp() - valid[-1]["time"], 2) if valid else None,
        "first_raw_timestamp": _utc_iso(raw_times[0]) if raw_times else None,
        "last_raw_timestamp": _utc_iso(raw_times[-1]) if raw_times else None,
        "raw_order": ("ascending" if len(raw_times) > 1 and raw_times[0] < raw_times[-1]
                      else "descending" if len(raw_times) > 1 and raw_times[0] > raw_times[-1]
                      else "single_or_unsorted"),
        "gap_count": len(gaps),
        "gaps": gaps[:20],
        "provider_meta": {
            "symbol": meta.get("symbol"),
            "interval": meta.get("interval"),
            "as_of": meta.get("as_of"),
            "next_cursor_available": bool(meta.get("next_cursor")),
        },
        "complete_4h_bars": complete_4h,
        "note": "Diagnostic only. No rows are stored, modified, fabricated, or passed to the signal engine.",
    }
