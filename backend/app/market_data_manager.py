"""Isolated background quote trackers for each supported instrument.

Each symbol owns its task and latest state. Provider errors are caught within
that symbol's loop, so one failed feed cannot stop other trackers.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from math import isfinite
from typing import Any

from app.market import MarketUnavailable, fetch_live_quote

SUPPORTED_SYMBOLS = ("XAUUSD", "BTCUSD", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "NZDUSD", "USDNGN", "EURGBP")
# Backward-compatible alias used by quote monitoring and market-data diagnostics.
SYMBOLS = SUPPORTED_SYMBOLS
# Align quote polling with the 30-second setup-recorder cadence. This halves
# per-symbol REST polling versus the previous 15-second loop while preserving
# a two-cycle freshness window; the validator still rejects quotes older than 60s.
POLL_SECONDS = 30
STALE_AFTER_SECONDS = 60

_tasks: dict[str, asyncio.Task] = {}
_quotes: dict[str, dict[str, Any]] = {
    symbol: {
        "symbol": symbol, "status": "OFFLINE", "price": None, "bid": None,
        "ask": None, "spread": None, "updated_at": None, "provider": None,
        "detail": "Tracker is starting; waiting for the first provider quote.",
        "tracker": "independent",
    }
    for symbol in SYMBOLS
}
_running = False


def _offline(symbol: str, detail: str, last_quote: dict[str, Any] | None = None) -> dict[str, Any]:
    """Mark feed offline while retaining the last provider snapshot for display only."""
    retained = dict(last_quote or {})
    retained.update({
        "symbol": symbol,
        "status": "OFFLINE",
        "detail": detail,
        "tracker": "independent",
    })
    retained.setdefault("price", None)
    retained.setdefault("bid", None)
    retained.setdefault("ask", None)
    retained.setdefault("spread", None)
    retained.setdefault("updated_at", None)
    retained.setdefault("provider", None)
    return retained


async def _track_symbol(symbol: str) -> None:
    # Per-symbol backoff prevents a persistent Cloudflare/provider 429 from
    # generating repeated handshakes every polling cycle.
    retry_delay = POLL_SECONDS
    while _running:
        try:
            quote = await asyncio.to_thread(fetch_live_quote, symbol)
            quote = dict(quote)
            quote["tracker"] = "independent"
            quote["tracker_updated_at"] = datetime.now(timezone.utc).isoformat()
            _quotes[symbol] = quote
            retry_delay = POLL_SECONDS
            await asyncio.sleep(POLL_SECONDS)
        except MarketUnavailable as exc:
            message = str(exc)
            _quotes[symbol] = _offline(symbol, message, _quotes.get(symbol))
            lowered = message.lower()
            if (
                "401" in lowered or "403" in lowered
                or "authentication" in lowered or "auth_invalid_api_key" in lowered
                or "invalid api key" in lowered
            ):
                # Exness credential rejection won't recover with rapid polling.
                # Recheck periodically after the operator updates Render secrets.
                retry_delay = 300
            elif "429" in lowered or "rate limit" in lowered or "rate limited" in lowered:
                retry_delay = min(max(retry_delay * 2, 30), 300)
            else:
                retry_delay = min(max(retry_delay * 2, POLL_SECONDS), 120)
            await asyncio.sleep(retry_delay)
        except Exception as exc:
            # Unexpected failures stay local to this instrument tracker.
            _quotes[symbol] = _offline(
                symbol, f"Unexpected tracker error: {type(exc).__name__}",
                _quotes.get(symbol),
            )
            await asyncio.sleep(POLL_SECONDS)


async def start_market_data_manager() -> None:
    global _running
    if _running:
        return
    _running = True
    for symbol in SYMBOLS:
        task = _tasks.get(symbol)
        if task is None or task.done():
            _tasks[symbol] = asyncio.create_task(_track_symbol(symbol), name=f"quote-tracker-{symbol}")


async def stop_market_data_manager() -> None:
    global _running
    _running = False
    tasks = list(_tasks.values())
    _tasks.clear()
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


def get_tracked_quote(symbol: str) -> dict[str, Any]:
    quote = dict(_quotes.get(symbol, _offline(symbol, "No tracker state found.")))
    if quote.get("status") != "LIVE":
        stamp = quote.get("updated_at")
        if stamp:
            try:
                parsed = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
                if parsed.tzinfo is not None and parsed.utcoffset() is not None:
                    age = datetime.now(timezone.utc).timestamp() - parsed.timestamp()
                    if age >= 0:
                        quote["quote_age_seconds"] = int(age)
            except (TypeError, ValueError, OverflowError):
                pass
        return quote

    stamp = quote.get("updated_at")
    if not stamp:
        return _offline(symbol, "Live quote has no provider timestamp; refusing to mark it fresh.", quote)

    try:
        parsed = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return _offline(symbol, "Quote timestamp has no timezone; refusing to mark it fresh.", quote)
        age = datetime.now(timezone.utc).timestamp() - parsed.timestamp()
        if age > STALE_AFTER_SECONDS or age < -5:
            return _offline(symbol, f"Last quote is stale or future-dated ({int(age)} seconds old).", quote)
        values: dict[str, float] = {}
        for field in ("price", "bid", "ask"):
            value = quote.get(field)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return _offline(symbol, f"Live quote has an invalid {field}; refusing to mark it fresh.", quote)
            numeric = float(value)
            if not isfinite(numeric) or numeric <= 0:
                return _offline(symbol, f"Live quote has an invalid {field}; refusing to mark it fresh.", quote)
            values[field] = numeric
        if values["ask"] < values["bid"]:
            return _offline(symbol, "Live quote has ask below bid; refusing to mark it fresh.", quote)
        spread = quote.get("spread")
        if spread is not None:
            if isinstance(spread, bool) or not isinstance(spread, (int, float)):
                return _offline(symbol, "Live quote has an invalid spread; refusing to mark it fresh.", quote)
            numeric_spread = float(spread)
            if not isfinite(numeric_spread) or numeric_spread < 0:
                return _offline(symbol, "Live quote has an invalid spread; refusing to mark it fresh.", quote)
            expected_spread = values["ask"] - values["bid"]
            tolerance = max(1e-8, abs(expected_spread) * 1e-6)
            if abs(numeric_spread - expected_spread) > tolerance:
                return _offline(symbol, "Live quote spread does not match ask minus bid; refusing to mark it fresh.", quote)
        quote["quote_age_seconds"] = max(0, int(age))
    except (TypeError, ValueError, OverflowError):
        return _offline(symbol, "Quote timestamp or price fields are invalid.", quote)
    return quote
