"""Isolated background quote trackers for each supported instrument.

Each symbol owns its task and latest state. Provider errors are caught within
that symbol's loop, so one failed feed cannot stop other trackers.
"""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timezone
from math import isfinite
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.market import MarketUnavailable, fetch_live_quote
from app.market_hours import instrument_market_status
from app.setup_history import database_configured, _database_url, _get_pool, same_provider_source

SUPPORTED_SYMBOLS = ("XAUUSD", "BTCUSD", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "NZDUSD", "USDNGN", "EURGBP")
# Backward-compatible alias used by quote monitoring and market-data diagnostics.
SYMBOLS = SUPPORTED_SYMBOLS
POLL_SECONDS = max(15, int(os.getenv("MARKET_QUOTE_POLL_SECONDS", "30")))
STALE_AFTER_SECONDS = 60
QUOTE_TRACKER_MAX_CONCURRENCY = 2
_QUOTE_TRACKER_FETCH_SEMAPHORE = asyncio.Semaphore(QUOTE_TRACKER_MAX_CONCURRENCY)


def quote_tracker_initial_delay(symbol: str) -> float:
    """Spread first quote checks evenly across the configured polling window."""
    try:
        index = SYMBOLS.index(symbol)
    except ValueError:
        return 0.0
    if len(SYMBOLS) <= 1:
        return 0.0
    return min(
        float(POLL_SECONDS),
        (float(POLL_SECONDS) * index) / len(SYMBOLS),
    )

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
LOGGER = logging.getLogger("tradesight.market_data")
QUOTE_CACHE_TABLE = "tradesight_market_quote_cache"


def _instrument_session_open(symbol: str, now: datetime | None = None) -> bool:
    """Return the configured weekly session state without making a provider call."""
    current_quote = _quotes.get(symbol) or {}
    provider = (
        current_quote.get("provider")
        or os.getenv(f"MARKET_DATA_PROVIDER_{symbol}", "")
        or (os.getenv("MARKET_DATA_PROVIDER", "exness") if symbol == "XAUUSD" else None)
    )
    return instrument_market_status(symbol, provider=provider, now=now)["market_status"] == "OPEN"


def _parse_provider_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            return None
        return stamp.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def _restore_persisted_quote(symbol: str, payload: Any) -> bool:
    """Restore a previously validated provider quote as OFFLINE display data."""
    if symbol not in SYMBOLS or not isinstance(payload, dict):
        return False
    price = payload.get("price")
    bid = payload.get("bid")
    ask = payload.get("ask")
    stamp = _parse_provider_timestamp(payload.get("updated_at"))
    if (
        isinstance(price, bool) or not isinstance(price, (int, float))
        or isinstance(bid, bool) or not isinstance(bid, (int, float))
        or isinstance(ask, bool) or not isinstance(ask, (int, float))
        or not all(isfinite(float(value)) and float(value) > 0 for value in (price, bid, ask))
        or float(ask) < float(bid)
        or stamp is None
    ):
        return False
    restored = _offline(
        symbol,
        "Restored last-known provider quote; waiting for a fresh provider tick.",
        payload,
    )
    restored["last_known"] = True
    restored["restored_from_persistent_cache"] = True
    _quotes[symbol] = restored
    return True


def _initialize_persistent_quote_cache() -> int:
    """Create the shared quote table and restore last-known prices after restarts."""
    if not database_configured():
        message = "TRADESIGHT_QUOTE_CACHE_PERSISTENCE enabled=false reason=DATABASE_URL_NOT_CONFIGURED"
        LOGGER.warning(message)
        print(message, flush=True)
        return 0
    with psycopg.connect(_database_url(), connect_timeout=8) as conn:
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {QUOTE_CACHE_TABLE} (
                symbol TEXT PRIMARY KEY,
                quote_payload JSONB NOT NULL,
                provider_updated_at TIMESTAMPTZ NOT NULL,
                saved_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )
        conn.execute(
            f"""
            CREATE INDEX IF NOT EXISTS tradesight_market_quote_cache_saved_idx
            ON {QUOTE_CACHE_TABLE} (saved_at DESC)
            """
        )
    restored = 0
    with _get_pool().connection() as conn:
        with conn.cursor(row_factory=dict_row) as cursor:
            cursor.execute(
                f"SELECT symbol, quote_payload FROM {QUOTE_CACHE_TABLE}"
            )
            rows = cursor.fetchall()
    for row in rows:
        if _restore_persisted_quote(str(row.get("symbol") or "").upper(), row.get("quote_payload")):
            restored += 1
    message = (
        "TRADESIGHT_QUOTE_CACHE_PERSISTENCE enabled=true "
        f"restored_count={restored} configured_symbols={len(SYMBOLS)}"
    )
    LOGGER.info(message)
    print(message, flush=True)
    return restored


def _persist_verified_quote(symbol: str, quote: dict[str, Any]) -> None:
    """Persist only a provider quote that passed get_tracked_quote validation."""
    if not database_configured():
        return
    provider_timestamp = _parse_provider_timestamp(quote.get("updated_at"))
    if provider_timestamp is None:
        return
    with _get_pool().connection() as conn:
        conn.execute(
            f"""
            INSERT INTO {QUOTE_CACHE_TABLE}
                (symbol, quote_payload, provider_updated_at, saved_at)
            VALUES (%s, %s, %s, NOW())
            ON CONFLICT (symbol) DO UPDATE SET
                quote_payload = EXCLUDED.quote_payload,
                provider_updated_at = EXCLUDED.provider_updated_at,
                saved_at = NOW()
            WHERE EXCLUDED.provider_updated_at >= {QUOTE_CACHE_TABLE}.provider_updated_at
            """,
            (symbol, Jsonb(quote), provider_timestamp),
        )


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
    # Avoid waking all instrument providers at once after deploys or restarts.
    initial_delay = quote_tracker_initial_delay(symbol)
    if initial_delay:
        await asyncio.sleep(initial_delay)

    # Per-symbol backoff prevents a persistent Cloudflare/provider 429 from
    # generating repeated handshakes every polling cycle.
    retry_delay = POLL_SECONDS
    while _running:
        try:
            if not _instrument_session_open(symbol):
                # Keep the last verified snapshot intact and avoid repeatedly
                # calling providers during weekends and scheduled maintenance.
                await asyncio.sleep(POLL_SECONDS)
                continue
            async with _QUOTE_TRACKER_FETCH_SEMAPHORE:
                quote = await asyncio.to_thread(fetch_live_quote, symbol)
            quote = dict(quote)
            quote["tracker"] = "independent"
            quote["tracker_updated_at"] = datetime.now(timezone.utc).isoformat()
            previous_quote = _quotes.get(symbol)
            _quotes[symbol] = quote
            validated_quote = get_tracked_quote(symbol)
            if validated_quote.get("status") == "LIVE":
                previous_price = None
                if (
                    previous_quote
                    and previous_quote.get("status") == "LIVE"
                    and same_provider_source(previous_quote.get("provider"), validated_quote.get("provider"))
                ):
                    try:
                        previous_price = float(previous_quote.get("price"))
                    except (TypeError, ValueError, OverflowError):
                        previous_price = None
                _quotes[symbol] = validated_quote
                try:
                    await asyncio.to_thread(_persist_verified_quote, symbol, validated_quote)
                except Exception:
                    LOGGER.exception("Could not persist verified quote for %s.", symbol)
                try:
                    from app.setup_history import refresh_setup_outcomes_from_quote
                    await asyncio.to_thread(
                        refresh_setup_outcomes_from_quote, symbol, validated_quote, previous_price
                    )
                except Exception:
                    LOGGER.exception("Live quote outcome monitoring failed for %s.", symbol)
            else:
                # An invalid/newly stale provider response must not erase the
                # last verified price already held by this tracker.
                detail = str(validated_quote.get("detail") or "Provider quote failed validation.")
                if str((previous_quote or {}).get("detail") or "") != detail:
                    LOGGER.warning(
                        "MARKET_QUOTE_VALIDATION_FAILED symbol=%s detail=%s",
                        symbol, detail[:500],
                    )
                _quotes[symbol] = _offline(symbol, detail, previous_quote)
            retry_delay = POLL_SECONDS
            await asyncio.sleep(POLL_SECONDS)
        except MarketUnavailable as exc:
            message = str(exc)
            previous_detail = str((_quotes.get(symbol) or {}).get("detail") or "")
            if previous_detail != message:
                LOGGER.warning(
                    "MARKET_QUOTE_UNAVAILABLE symbol=%s detail=%s",
                    symbol, message[:500],
                )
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
    try:
        await asyncio.to_thread(_initialize_persistent_quote_cache)
    except Exception as exc:
        # A database outage must not prevent live market tracking from starting.
        LOGGER.exception("Could not initialize or restore the persistent quote cache.")
        print(
            "TRADESIGHT_QUOTE_CACHE_PERSISTENCE enabled=false "
            f"reason=INITIALIZATION_FAILED exception={type(exc).__name__}",
            flush=True,
        )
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
