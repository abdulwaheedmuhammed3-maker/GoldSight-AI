"""SiftingIO live XAUUSD WebSocket feed and UTC-aligned candle aggregator."""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import math
import os
import queue
import secrets
import threading
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote, urlencode

import websocket

LOGGER = logging.getLogger("goldsight.siftingio_stream")
STREAM_URL = "wss://stream.sifting.io/ws/v1"
SYMBOL = "XAUUSD"


def _stream_url_for_key(key: str) -> str:
    """Build the provider URL without allowing reserved key characters to alter its query."""
    return f"{STREAM_URL}?{urlencode({'key': key})}"
# SiftingIO requires a client frame at least every 60 seconds. Keep the
# application ping cadence below that limit even when a pong is delayed.
# SiftingIO recommends an application ping at least once every 60 seconds.
# Leave room for provider latency while keeping the worst-case cadence under 60s.
# Send application pings more frequently than the provider's 60s ceiling.
# The next send is deadline-based, so a delayed/missing pong cannot extend cadence.
APPLICATION_PING_INTERVAL_SECONDS = 15.0
APPLICATION_PONG_TIMEOUT_SECONDS = 8.0
APPLICATION_FRAME_GRACE_SECONDS = 60.0
STABLE_CONNECTION_BACKOFF_RESET_SECONDS = 30.0
STARTUP_STAGGER_SECONDS = 15.0
RELAY_IDLE_SHUTDOWN_GRACE_SECONDS = 60.0
MAX_CONNECTION_RETRY_SECONDS = 60.0
STALE_AFTER_SECONDS = 30.0
FUTURE_TOLERANCE_SECONDS = 5.0
TIMEFRAME_SECONDS = {"5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "4h": 14400}
MAX_CANDLES_PER_TIMEFRAME = 500
MAX_ACTIVE_CANDLE_TICK_GAP_SECONDS = 30.0
try:
    # These snapshots are crash-recovery hints, not signal inputs. Persisting
    # every three seconds creates unnecessary Aiven connection pressure.
    ACTIVE_CANDLE_PERSIST_INTERVAL_SECONDS = max(
        10.0, min(float(os.getenv("XAU_ACTIVE_CANDLE_PERSIST_INTERVAL_SECONDS", "15")), 60.0)
    )
except (TypeError, ValueError):
    ACTIVE_CANDLE_PERSIST_INTERVAL_SECONDS = 15.0

_lock = threading.RLock()
# Serialize upstream writes from subscription changes and the heartbeat thread.
_provider_send_lock = threading.Lock()
_application_pong_event = threading.Event()
_stop_event = threading.Event()
_thread: threading.Thread | None = None
_active_persist_thread: threading.Thread | None = None
_active_persist_stop = threading.Event()
_ws: websocket.WebSocketApp | None = None
_state: dict[str, Any] = {
    "status": "STOPPED",
    "provider": "SiftingIO WebSocket commodities reference stream",
    "symbol": SYMBOL,
    "connected": False,
    "authenticated": False,
    "subscribed": False,
    "last_close_code": None,
    "last_close_reason": None,
    "last_tick": None,
    "last_tick_at": None,
    "last_tick_age_seconds": None,
    "ticks_received": 0,
    "rejected_ticks": 0,
    "last_error": None,
    "updated_at": None,
}
_last_tick_ms = 0
_last_arrival_monotonic: float | None = None
_last_provider_tick_ms: int | None = None
_state.update({"connection_count": 0, "provider_tier": None, "max_connections": None, "active_connections": None, "max_subscriptions": None, "last_connected_at": None, "last_disconnected_at": None, "last_arrival_gap_seconds": None, "max_arrival_gap_seconds": 0.0, "last_provider_timestamp_gap_seconds": None, "max_provider_timestamp_gap_seconds": 0.0, "provider_timestamp_gap_events": 0, "validation_rejections_by_reason": {}, "partial_candles_discarded": 0, "recovered_active_candles": 0, "active_candles_not_signal_eligible": 0, "control_ping_frames_received": 0, "control_pong_frames_received": 0, "last_control_ping_at": None, "last_control_pong_at": None, "application_pings_sent": 0, "last_application_ping_at": None, "application_pongs_received": 0, "last_application_pong_at": None, "last_provider_frame_at": None, "last_provider_frame_type": None, "tick_frames_received": 0, "first_tick_frame_at": None, "first_valid_tick_at": None, "market_ticks": {}})
_candles: dict[str, list[dict[str, Any]]] = {timeframe: [] for timeframe in TIMEFRAME_SECONDS}
_active_candles: dict[str, dict[str, Any]] = {}

# One backend-owned provider socket fans validated ticks out to all V2 clients.
# Device keys are compared to SIFTING_API_KEY but are never retained or logged.
RELAY_SUPPORTED_SYMBOLS = frozenset({
    "XAUUSD", "XAGUSD", "XPTUSD", "XPDUSD", "XALUSD", "XCUUSD",
    "XNIUSD", "XPBUSD", "XZNUSD", "WTIUSD", "UKOUSD", "NATGAS",
    "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF",
    "NZDUSD", "EURGBP",
})
RELAY_MAX_SUBSCRIPTIONS = 5
RELAY_TICKET_TTL_SECONDS = 60
_relay_sessions: dict[str, dict[str, Any]] = {}
_relay_idle_shutdown_timer: threading.Timer | None = None
_internal_xau_required = False
_provider_subscribed_symbols: set[str] = set()
_provider_pending_symbols: set[str] = set()
_provider_pending_unsubscribe: set[str] = set()
_provider_initial_ticks_pending: set[str] = set()
_last_tick_ms_by_symbol: dict[str, int] = {}

# Retry only rejected symbols on the existing shared socket. A failed pair must
# not force a reconnect of healthy instruments that share the provider session.
SUBSCRIPTION_RETRY_BASE_SECONDS = 5.0
SUBSCRIPTION_RETRY_MAX_SECONDS = 300.0
_subscription_retry_counts: dict[str, int] = {}
_subscription_retry_timers: dict[str, threading.Timer] = {}



def _set_state(**values: Any) -> None:
    with _lock:
        _state.update(values)
        _state["updated_at"] = datetime.now(timezone.utc).isoformat()





def _clean_relay_sessions_locked() -> None:
    now_ms = int(time.time() * 1000)
    expired = [
        token for token, session in _relay_sessions.items()
        if not session.get("claimed") and int(session.get("expires_at_ms", 0)) <= now_ms
    ]
    for token in expired:
        _relay_sessions.pop(token, None)


def _desired_stream_symbols() -> list[str]:
    with _lock:
        _clean_relay_sessions_locked()
        desired: list[str] = []
        if _internal_xau_required:
            desired.append(SYMBOL)
        for session in _relay_sessions.values():
            if not session.get("claimed"):
                continue
            for symbol in session["symbols"]:
                if symbol not in desired:
                    desired.append(symbol)
        return desired


def _product_for_symbol(symbol: str) -> str:
    return "fx" if symbol in {
        "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "NZDUSD", "EURGBP",
    } else "com"


def _group_symbols(symbols: list[str]) -> dict[str, list[str]]:
    grouped: dict[str, list[str]] = {"com": [], "fx": []}
    for symbol in symbols:
        product = _product_for_symbol(symbol)
        if symbol not in grouped[product]:
            grouped[product].append(symbol)
    return grouped


def _queue_relay_event(queue_ref: asyncio.Queue, event: dict[str, Any]) -> None:
    try:
        queue_ref.put_nowait(event)
    except asyncio.QueueFull:
        try:
            queue_ref.get_nowait()
        except asyncio.QueueEmpty:
            pass
        try:
            queue_ref.put_nowait(event)
        except asyncio.QueueFull:
            pass


def _broadcast_relay_event(
    event: dict[str, Any],
    *,
    symbol: str | None = None,
    symbols: list[str] | None = None,
) -> None:
    with _lock:
        _clean_relay_sessions_locked()
        sessions = list(_relay_sessions.values())
    allowed = set(symbols or [])
    enqueued_sessions = 0
    for session in sessions:
        if not session.get("claimed"):
            continue
        if symbol is not None and symbol not in session["symbols"]:
            continue
        if symbols is not None and not allowed.intersection(session["symbols"]):
            continue
        loop = session.get("loop")
        queue_ref = session.get("queue")
        if loop is None or queue_ref is None or loop.is_closed():
            continue
        try:
            loop.call_soon_threadsafe(_queue_relay_event, queue_ref, dict(event))
            enqueued_sessions += 1
        except RuntimeError:
            continue

    # Log only control/status fan-out, never the high-frequency tick stream.
    if event.get("f") == "status" and event.get("status") in {"CONNECTED", "ERROR", "DISCONNECTED"}:
        LOGGER.warning(
            "SIFTING_DIAGNOSTIC relay_status_fanout status=%s symbols=%s claimed_sessions=%s enqueued_sessions=%s",
            str(event.get("status")),
            ",".join(str(item) for item in (event.get("symbols") or []))[:160],
            sum(1 for session in sessions if session.get("claimed")),
            enqueued_sessions,
        )


def _is_permanent_subscription_error(code: str) -> bool:
    normalized = str(code or "").strip().lower().replace("-", "_").replace(" ", "_")
    permanent_codes = {
        "max_connections", "max_subs", "max_subscriptions", "subscription_limit",
        "max_subscriptions_exceeded", "invalid_symbol", "unsupported_symbol",
        "unknown_symbol", "invalid_product", "unsupported_product", "unauthorized",
        "forbidden", "authentication_failed", "permission_denied", "not_authorized",
    }
    return (
        normalized in permanent_codes
        or normalized.startswith("invalid_")
        or normalized.startswith("unsupported_")
    )


def _subscription_retry_after_seconds(message: dict[str, Any]) -> float:
    raw = (
        message.get("retry_after_seconds")
        or message.get("retry_after")
        or message.get("retryAfter")
    )
    if isinstance(raw, bool):
        return 0.0
    try:
        seconds = float(raw)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    if not math.isfinite(seconds) or seconds <= 0:
        return 0.0
    # A malformed provider response cannot schedule an unbounded timer.
    return min(max(1.0, seconds), 3600.0)


def _clear_subscription_retry(symbol: str) -> None:
    with _lock:
        timer = _subscription_retry_timers.pop(symbol, None)
        _subscription_retry_counts.pop(symbol, None)
    if timer is not None:
        timer.cancel()


def _clear_all_subscription_retries() -> None:
    with _lock:
        timers = list(_subscription_retry_timers.values())
        _subscription_retry_timers.clear()
        _subscription_retry_counts.clear()
    for timer in timers:
        timer.cancel()


def _retry_rejected_subscription(symbol: str, socket: websocket.WebSocketApp) -> None:
    with _lock:
        _subscription_retry_timers.pop(symbol, None)
        if (
            _stop_event.is_set()
            or _ws is not socket
            or not bool(_state.get("authenticated"))
        ):
            return
        desired = set(_desired_stream_symbols())
        if symbol not in desired:
            _subscription_retry_counts.pop(symbol, None)
            return
        if (
            symbol in _provider_subscribed_symbols
            or symbol in _provider_pending_symbols
            or symbol in _provider_pending_unsubscribe
        ):
            return

    LOGGER.warning(
        "SIFTING_DIAGNOSTIC symbol_subscription_retry symbol=%s action=resubscribe",
        symbol,
    )
    # The diff function includes only currently missing symbols. Healthy
    # subscriptions remain untouched and are not sent again.
    _send_provider_subscription_diff(socket)


def _schedule_symbol_subscription_retries(
    socket: websocket.WebSocketApp,
    symbols: list[str],
    retry_after_seconds: float = 0.0,
) -> None:
    for symbol in dict.fromkeys(str(item).strip().upper() for item in symbols):
        if symbol not in RELAY_SUPPORTED_SYMBOLS:
            continue
        with _lock:
            if (
                _stop_event.is_set()
                or _ws is not socket
                or not bool(_state.get("authenticated"))
                or symbol not in set(_desired_stream_symbols())
                or symbol in _provider_subscribed_symbols
                or symbol in _provider_pending_symbols
                or symbol in _provider_pending_unsubscribe
                or symbol in _subscription_retry_timers
            ):
                continue

            attempt = _subscription_retry_counts.get(symbol, 0) + 1
            _subscription_retry_counts[symbol] = attempt
            exponential_delay = min(
                SUBSCRIPTION_RETRY_BASE_SECONDS * (2 ** min(attempt - 1, 6)),
                SUBSCRIPTION_RETRY_MAX_SECONDS,
            )
            delay = max(exponential_delay, retry_after_seconds)
            timer = threading.Timer(
                delay,
                _retry_rejected_subscription,
                args=(symbol, socket),
            )
            timer.daemon = True
            _subscription_retry_timers[symbol] = timer
            timer.start()

        LOGGER.warning(
            "SIFTING_DIAGNOSTIC symbol_subscription_retry_scheduled symbol=%s attempt=%s delay_seconds=%.1f",
            symbol, attempt, delay,
        )


def _send_provider_subscription_diff(ws: websocket.WebSocketApp | None = None) -> None:
    global _provider_subscribed_symbols, _provider_pending_symbols
    socket = ws or _ws
    if socket is None or not bool(_state.get("authenticated")):
        return
    desired = set(_desired_stream_symbols())
    with _lock:
        known = _provider_subscribed_symbols | _provider_pending_symbols
        added = [
            symbol for symbol in _desired_stream_symbols()
            if symbol not in known and symbol not in _provider_pending_unsubscribe
        ]
        removed = [
            symbol for symbol in known
            if symbol not in desired and symbol not in _provider_pending_unsubscribe
        ]
        _provider_pending_symbols.update(added)
        _provider_pending_symbols.difference_update(removed)
        _provider_pending_unsubscribe.update(removed)
        _provider_initial_ticks_pending.update(added)
        _provider_initial_ticks_pending.difference_update(removed)
    try:
        # The application heartbeat shares this socket. Serialize every write so
        # a subscription update cannot interleave with a keepalive frame.
        with _provider_send_lock:
            if socket is not _ws or _stop_event.is_set():
                return
            for product, symbols in _group_symbols(removed).items():
                if symbols:
                    socket.send(json.dumps({"op": "unsubscribe", "product": product, "symbols": symbols}))
            for product, symbols in _group_symbols(added).items():
                if symbols:
                    socket.send(json.dumps({"op": "subscribe", "product": product, "symbols": symbols}))
    except Exception as exc:
        error_type = type(exc).__name__
        with _lock:
            _provider_pending_symbols.difference_update(added)
            _provider_pending_unsubscribe.difference_update(removed)
            _provider_initial_ticks_pending.difference_update(added)
            is_current_socket = socket is _ws
            if is_current_socket:
                _state.update({
                    "connected": False,
                    "status": "ERROR",
                    "last_error": f"Subscription write failed: {error_type}",
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                })
        LOGGER.exception(
            "SiftingIO relay subscription write failed; closing unhealthy transport type=%s",
            error_type,
        )
        if is_current_socket:
            _broadcast_relay_event({
                "f": "status",
                "status": "ERROR",
                "detail": "SiftingIO upstream subscription transport failed; reconnecting.",
            })
            # A failed TLS/socket write means the transport can no longer be
            # trusted, even when websocket-client has not fired on_error yet.
            try:
                socket.close()
            except Exception:
                LOGGER.debug("SiftingIO transport was already closed after subscription write failure")


def _cancel_relay_idle_shutdown() -> None:
    global _relay_idle_shutdown_timer
    with _lock:
        timer = _relay_idle_shutdown_timer
        _relay_idle_shutdown_timer = None
    if timer is not None:
        timer.cancel()


def _stop_relay_upstream_if_idle() -> None:
    global _relay_idle_shutdown_timer
    with _lock:
        _relay_idle_shutdown_timer = None
        _clean_relay_sessions_locked()
        if _internal_xau_required or any(
            bool(session.get("claimed")) for session in _relay_sessions.values()
        ):
            return
        pending_expiries = [
            int(session.get("expires_at_ms", 0))
            for session in _relay_sessions.values()
            if not session.get("claimed")
        ]
    if pending_expiries:
        _schedule_relay_idle_shutdown()
        return
    LOGGER.info("SiftingIO relay idle grace expired; stopping unused upstream connection")
    stop_xau_stream()


def _schedule_relay_idle_shutdown() -> None:
    global _relay_idle_shutdown_timer
    with _lock:
        _clean_relay_sessions_locked()
        if _internal_xau_required or any(
            bool(session.get("claimed")) for session in _relay_sessions.values()
        ):
            return
        now_ms = int(time.time() * 1000)
        pending_expiries = [
            int(session.get("expires_at_ms", 0))
            for session in _relay_sessions.values()
            if not session.get("claimed")
        ]
        pending_wait_seconds = (
            max(0.0, (max(pending_expiries) - now_ms) / 1000.0)
            if pending_expiries else 0.0
        )
        delay = max(RELAY_IDLE_SHUTDOWN_GRACE_SECONDS, pending_wait_seconds)
        previous = _relay_idle_shutdown_timer
        timer = threading.Timer(delay, _stop_relay_upstream_if_idle)
        timer.daemon = True
        _relay_idle_shutdown_timer = timer
        if previous is not None:
            previous.cancel()
        timer.start()


def set_internal_xau_required(required: bool) -> None:
    """Reserve XAUUSD on the shared socket only while the backend scanner needs it."""
    global _internal_xau_required
    with _lock:
        changed = _internal_xau_required != bool(required)
        _internal_xau_required = bool(required)
    if not changed:
        return
    if required:
        _cancel_relay_idle_shutdown()
    _send_provider_subscription_diff()
    if not required:
        _schedule_relay_idle_shutdown()


def create_v2_relay_session(
    api_key: str,
    symbols: list[str],
    loop: asyncio.AbstractEventLoop,
) -> str:
    """Issue a short-lived ticket only when the device key matches the backend key."""
    configured_key = os.getenv("SIFTING_API_KEY", "").strip()
    supplied_key = api_key.strip()
    if not configured_key:
        raise RuntimeError("The backend SIFTING_API_KEY is not configured.")
    if not supplied_key or not hmac.compare_digest(supplied_key, configured_key):
        raise PermissionError(
            "The SiftingIO key on this device does not match the backend's configured key. "
            "Use the same permitted key in TradeSight Settings and Render's SIFTING_API_KEY."
        )

    normalized: list[str] = []
    for raw_symbol in symbols:
        symbol = str(raw_symbol).strip().upper()
        if symbol not in RELAY_SUPPORTED_SYMBOLS:
            raise ValueError(f"Unsupported SiftingIO symbol: {symbol or 'empty'}.")
        if symbol not in normalized:
            normalized.append(symbol)
    if not normalized:
        raise ValueError("Select at least one SiftingIO instrument before connecting.")
    if len(normalized) > RELAY_MAX_SUBSCRIPTIONS:
        raise ValueError(f"SiftingIO allows no more than {RELAY_MAX_SUBSCRIPTIONS} selected subscriptions.")

    with _lock:
        _clean_relay_sessions_locked()
        union = [SYMBOL] if _internal_xau_required else []
        for session in _relay_sessions.values():
            for symbol in session["symbols"]:
                if symbol not in union:
                    union.append(symbol)
        for symbol in normalized:
            if symbol not in union:
                union.append(symbol)
        if len(union) > RELAY_MAX_SUBSCRIPTIONS:
            raise ValueError(
                "The shared SiftingIO key has a five-symbol subscription limit. "
                "The backend Gold stream already uses one slot, so include XAUUSD in the five selected instruments."
            )
        ticket = secrets.token_urlsafe(32)
        relay_queue: asyncio.Queue = asyncio.Queue(maxsize=256)
        subscribed_now = [
            symbol for symbol in normalized
            if symbol in _provider_subscribed_symbols and symbol not in _provider_pending_unsubscribe
        ]
        cached_ticks = dict(_state.get("market_ticks") or {})
        now_ms = int(time.time() * 1000)
        _relay_sessions[ticket] = {
            "symbols": normalized,
            "queue": relay_queue,
            "loop": loop,
            "claimed": False,
            "expires_at_ms": now_ms + RELAY_TICKET_TTL_SECONDS * 1000,
        }
        # A newly opened V2 client can immediately display the backend's
        # last validated quote, but it remains explicitly tagged as a snapshot.
        if subscribed_now:
            relay_queue.put_nowait({
                "f": "status",
                "status": "CONNECTED",
                "symbols": subscribed_now,
                "detail": "The backend already has these SiftingIO subscriptions active.",
            })
        for symbol in subscribed_now:
            tick = cached_ticks.get(symbol)
            if not isinstance(tick, dict):
                continue
            age_seconds = (now_ms - int(tick.get("timestamp_ms", 0))) / 1000.0
            if age_seconds < 0 or age_seconds > STALE_AFTER_SECONDS:
                continue
            relay_queue.put_nowait({
                "f": "tick",
                "s": symbol,
                "p": str(tick["price"]),
                "b": str(tick["bid"]),
                "a": str(tick["ask"]),
                "t": int(tick["timestamp_ms"]),
                "initial": True,
            })

    # The ticket reserves capacity but does not start or extend an upstream
    # subscription until the browser claims it over the relay WebSocket.
    return ticket


def claim_v2_relay_session(ticket: str) -> dict[str, Any] | None:
    with _lock:
        _clean_relay_sessions_locked()
        session = _relay_sessions.get(ticket)
        if session is None or session.get("claimed"):
            return None
        session["claimed"] = True
        result = {
            "symbols": list(session["symbols"]),
            "queue": session["queue"],
        }

    # The WebSocket is now actually in use; only now does it affect upstream
    # subscriptions or the one-connection provider allowance.
    _cancel_relay_idle_shutdown()
    start_xau_stream()
    _send_provider_subscription_diff()
    return result


def release_v2_relay_session(ticket: str) -> None:
    with _lock:
        _relay_sessions.pop(ticket, None)
        keep_stream = _internal_xau_required or any(
            bool(session.get("claimed")) for session in _relay_sessions.values()
        )
    if keep_stream:
        _cancel_relay_idle_shutdown()
        _send_provider_subscription_diff()
    else:
        # Keep the one provider connection warm briefly. Android/WebView can
        # drop and recreate its relay during network handovers or app resume;
        # a grace period avoids needless upstream auth/connection churn.
        _schedule_relay_idle_shutdown()


def _reject_tick(reason: str) -> None:
    with _lock:
        counts = dict(_state.get("validation_rejections_by_reason") or {})
        counts[reason] = int(counts.get(reason, 0)) + 1
        _state["validation_rejections_by_reason"] = counts
        _state["rejected_ticks"] = int(_state.get("rejected_ticks", 0)) + 1
        first_rejection_for_reason = counts[reason] == 1
    if first_rejection_for_reason:
        LOGGER.warning("SIFTING_DIAGNOSTIC first_tick_rejected reason=%s", reason)


def _valid_tick(message: dict[str, Any], now_ms: int | None = None) -> dict[str, Any] | None:
    """Validate a fresh SiftingIO tick for any subscribed Forex or commodity symbol."""
    global _last_tick_ms
    if message.get("f") != "tick":
        return None
    symbol = str(message.get("s") or "").upper()
    if symbol not in RELAY_SUPPORTED_SYMBOLS:
        return None
    try:
        stamp = message.get("t")
        price = message.get("p")
        bid = message.get("b")
        ask = message.get("a")
        if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
            _reject_tick("invalid_timestamp")
            return None
        if isinstance(price, bool) or isinstance(bid, bool) or isinstance(ask, bool):
            _reject_tick("invalid_price_type")
            return None
        stamp_ms = int(stamp)
        values = [float(price), float(bid), float(ask)]
        if not all(math.isfinite(value) and value > 0 for value in values):
            _reject_tick("invalid_price_value")
            return None
        if values[2] < values[1]:
            _reject_tick("invalid_bid_ask_geometry")
            return None
        current_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
        age_seconds = (current_ms - stamp_ms) / 1000.0
        if age_seconds > STALE_AFTER_SECONDS:
            _reject_tick("stale_provider_timestamp")
            return None
        if age_seconds < -FUTURE_TOLERANCE_SECONDS:
            _reject_tick("future_provider_timestamp")
            return None
        with _lock:
            if symbol == SYMBOL:
                previous_ms = _last_tick_ms
                if stamp_ms <= previous_ms:
                    _reject_tick("duplicate_or_out_of_order_timestamp")
                    return None
                _last_tick_ms = stamp_ms
            else:
                previous_ms = _last_tick_ms_by_symbol.get(symbol, 0)
                if stamp_ms <= previous_ms:
                    _reject_tick("duplicate_or_out_of_order_timestamp")
                    return None
                _last_tick_ms_by_symbol[symbol] = stamp_ms
        return {
            "symbol": symbol,
            "price": values[0],
            "bid": values[1],
            "ask": values[2],
            "timestamp_ms": stamp_ms,
            "timestamp": datetime.fromtimestamp(stamp_ms / 1000, timezone.utc).isoformat(),
            "age_seconds": max(0.0, round(age_seconds, 3)),
            "source": f"SiftingIO WebSocket {_product_for_symbol(symbol)} tick",
        }
    except (TypeError, ValueError, OverflowError):
        _reject_tick("malformed_tick")
        return None

def _new_active_candle(
    timeframe: str, bucket: int, price: float, tick_ms: int, *,
    signal_eligible: bool, integrity_reason: str | None = None,
    recovered_after_restart: bool = False,
) -> dict[str, Any]:
    return {
        "time": bucket, "open": price, "high": price, "low": price,
        "close": price, "volume": 0.0, "tick_count": 1,
        "last_tick_ms": tick_ms, "closed": False,
        "signal_eligible": signal_eligible,
        "integrity_status": "ELIGIBLE" if signal_eligible else "PARTIAL",
        "integrity_reason": integrity_reason,
        "recovered_after_restart": recovered_after_restart,
        "source": "SiftingIO WebSocket com ticks",
    }


def _active_snapshot() -> dict[str, dict[str, Any]]:
    with _lock:
        return {timeframe: dict(candle) for timeframe, candle in _active_candles.items()}


def _persist_active_snapshot() -> int:
    snapshot = _active_snapshot()
    if not snapshot:
        return 0
    try:
        from app.xau_candle_store import save_active_candles
        return save_active_candles(snapshot)
    except Exception as exc:
        LOGGER.warning("Could not persist active XAUUSD candle snapshots: %s", str(exc)[:220])
        return -1


def _active_persistence_loop() -> None:
    retry_delay = ACTIVE_CANDLE_PERSIST_INTERVAL_SECONDS
    while not _active_persist_stop.wait(retry_delay):
        result = _persist_active_snapshot()
        if result < 0:
            retry_delay = min(max(ACTIVE_CANDLE_PERSIST_INTERVAL_SECONDS, retry_delay * 2), 60.0)
        else:
            retry_delay = ACTIVE_CANDLE_PERSIST_INTERVAL_SECONDS


def _start_active_persistence_worker() -> None:
    global _active_persist_thread
    with _lock:
        if _active_persist_thread is not None and _active_persist_thread.is_alive():
            return
        _active_persist_stop.clear()
        _active_persist_thread = threading.Thread(
            target=_active_persistence_loop,
            name="siftingio-xau-active-candle-persistence",
            daemon=True,
        )
        _active_persist_thread.start()


def _record_tick_as_candles(tick: dict[str, Any]) -> None:
    """Aggregate validated ticks without promoting restart/gap-tainted bars.

    A candle that spans a server restart, begins after a cold start, or misses
    more than the allowed tick interval is chart-only. It is discarded at
    rollover instead of being persisted as a completed signal candle.
    """
    tick_ms = int(tick["timestamp_ms"])
    stamp = tick_ms // 1000
    price = float(tick["price"])
    completed_to_persist: list[tuple[str, dict[str, Any]]] = []
    with _lock:
        for timeframe, seconds in TIMEFRAME_SECONDS.items():
            bucket = (stamp // seconds) * seconds
            active = _active_candles.get(timeframe)

            if active is None:
                _active_candles[timeframe] = _new_active_candle(
                    timeframe, bucket, price, tick_ms,
                    signal_eligible=False,
                    integrity_reason="first_bucket_after_process_start",
                )
                _state["active_candles_not_signal_eligible"] = int(
                    _state.get("active_candles_not_signal_eligible", 0)
                ) + 1
                continue

            active_bucket = int(active["time"])
            if bucket < active_bucket:
                continue

            previous_tick_ms = int(active.get("last_tick_ms", tick_ms))
            tick_gap_seconds = max(0.0, (tick_ms - previous_tick_ms) / 1000.0)
            if tick_gap_seconds > MAX_ACTIVE_CANDLE_TICK_GAP_SECONDS:
                active["signal_eligible"] = False
                active["integrity_status"] = "PARTIAL"
                active["integrity_reason"] = "provider_tick_gap"
                _state["active_candles_not_signal_eligible"] = int(
                    _state.get("active_candles_not_signal_eligible", 0)
                ) + 1

            if bucket == active_bucket:
                active["high"] = max(float(active["high"]), price)
                active["low"] = min(float(active["low"]), price)
                active["close"] = price
                active["tick_count"] = int(active["tick_count"]) + 1
                active["last_tick_ms"] = tick_ms
                continue

            if bool(active.get("signal_eligible")):
                active["closed"] = True
                completed = dict(active)
                history = _candles[timeframe]
                history.append(completed)
                if len(history) > MAX_CANDLES_PER_TIMEFRAME:
                    del history[:-MAX_CANDLES_PER_TIMEFRAME]
                completed_to_persist.append((timeframe, completed))
            else:
                _state["partial_candles_discarded"] = int(
                    _state.get("partial_candles_discarded", 0)
                ) + 1

            # The new bucket is trustworthy only when the transition itself
            # was observed without a long provider-timestamp interruption.
            next_eligible = tick_gap_seconds <= MAX_ACTIVE_CANDLE_TICK_GAP_SECONDS
            _active_candles[timeframe] = _new_active_candle(
                timeframe, bucket, price, tick_ms,
                signal_eligible=next_eligible,
                integrity_reason=None if next_eligible else "provider_tick_gap_at_bucket_start",
            )
            if not next_eligible:
                _state["active_candles_not_signal_eligible"] = int(
                    _state.get("active_candles_not_signal_eligible", 0)
                ) + 1

    # Database work happens outside the stream lock and never blocks tick aggregation.
    for timeframe, completed in completed_to_persist:
        try:
            from app.xau_candle_store import save_completed_candle
            save_completed_candle(timeframe, completed)
        except Exception as exc:
            LOGGER.warning(
                "Failed to persist completed XAUUSD candle timeframe=%s error=%s",
                timeframe, str(exc)[:220],
            )


def restore_xau_stream_candles(now_ts: float | None = None) -> dict[str, int]:
    """Restore completed history and quarantine active bars from the old process."""
    global _last_tick_ms, _last_provider_tick_ms
    from datetime import datetime, timezone
    now = time.time() if now_ts is None else float(now_ts)
    from app.xau_candle_store import load_recent_candles, load_active_candles
    try:
        restored = load_recent_candles(MAX_CANDLES_PER_TIMEFRAME)
    except Exception:
        LOGGER.exception("Could not restore completed XAUUSD candle history")
        restored = {timeframe: [] for timeframe in TIMEFRAME_SECONDS}
    try:
        restored_active = load_active_candles()
    except Exception:
        # A failed active-state migration must not hide completed history.
        LOGGER.exception("Could not restore active XAUUSD candle snapshots")
        restored_active = {}

    counts: dict[str, int] = {}
    recovered = 0
    latest_tick_ms = 0
    with _lock:
        _active_candles.clear()
        for timeframe, seconds in TIMEFRAME_SECONDS.items():
            _candles[timeframe] = list(restored.get(timeframe, []))[-MAX_CANDLES_PER_TIMEFRAME:]
            counts[timeframe] = len(_candles[timeframe])

            snapshot = restored_active.get(timeframe)
            if not isinstance(snapshot, dict):
                continue
            try:
                candle_time = int(snapshot["time"])
                last_tick_ms = int(snapshot["last_tick_ms"])
                age = now - last_tick_ms / 1000.0
                current_bucket = (int(now) // seconds) * seconds
                opening, high, low, close = (
                    float(snapshot[key]) for key in ("open", "high", "low", "close")
                )
                valid_prices = all(math.isfinite(value) and value > 0 for value in (opening, high, low, close))
                valid_geometry = (
                    high >= max(opening, close, low)
                    and low <= min(opening, close, high)
                )
                valid_snapshot = (
                    candle_time >= 0 and candle_time % seconds == 0
                    and candle_time == current_bucket
                    and last_tick_ms > 0
                    and -FUTURE_TOLERANCE_SECONDS <= age <= STALE_AFTER_SECONDS
                    and valid_prices and valid_geometry
                    and int(snapshot.get("tick_count", 0)) > 0
                )
                if not valid_snapshot:
                    continue
                restored_candle = dict(snapshot)
                restored_candle.update({
                    "closed": False,
                    "signal_eligible": False,
                    "integrity_status": "PARTIAL",
                    "integrity_reason": "recovered_after_process_restart",
                    "recovered_after_restart": True,
                    "source": "SiftingIO WebSocket com ticks",
                })
                _active_candles[timeframe] = restored_candle
                latest_tick_ms = max(latest_tick_ms, last_tick_ms)
                recovered += 1
            except (KeyError, TypeError, ValueError, OverflowError):
                continue

        _last_tick_ms = latest_tick_ms
        _last_provider_tick_ms = latest_tick_ms or None
        _state["recovered_active_candles"] = recovered
        _state["partial_candles_discarded"] = 0
        _state["active_candles_not_signal_eligible"] = recovered

    LOGGER.info(
        "XAU_CANDLE_RESTORE completed_timeframes=%s recovered_active_timeframes=%s",
        counts, recovered,
    )
    return counts


def get_xau_stream_candles(timeframe: str, limit: int = 200) -> dict[str, Any]:
    """Return persisted/in-memory completed bars; no synthetic backfill."""
    if timeframe not in TIMEFRAME_SECONDS:
        raise ValueError(f"Unsupported timeframe: {timeframe}")
    safe_limit = max(1, min(int(limit), MAX_CANDLES_PER_TIMEFRAME))
    with _lock:
        bars = [dict(item) for item in _candles[timeframe][-safe_limit:]]
        active = _active_candles.get(timeframe)
        active_copy = dict(active) if active is not None else None
    return {
        "symbol": SYMBOL,
        "provider": "SiftingIO WebSocket com ticks",
        "timeframe": timeframe,
        "candles": bars,
        "active_candle": active_copy,
        "completed_candles": len(bars),
        "note": "SiftingIO WebSocket tick aggregation only; completed bars are persisted, with no fabricated missing intervals.",
    }


def _next_retry_delay(
    previous_seconds: float,
    close_reason: str | None,
    connection_uptime_seconds: float = 0.0,
) -> float:
    """Retry quickly after a stable session drops; back off repeated short failures."""
    previous = max(1.0, float(previous_seconds))
    if connection_uptime_seconds >= STABLE_CONNECTION_BACKOFF_RESET_SECONDS:
        previous = 1.0
    reason = str(close_reason or "").lower().replace("_", " ")
    if "max connections" in reason:
        return min(max(previous * 2, 15.0), MAX_CONNECTION_RETRY_SECONDS)
    return min(previous * 2, 30.0)


def _connection_uptime_seconds(state: dict[str, Any]) -> float:
    """Measure the just-ended transport lifetime from its open/close callbacks."""
    opened = state.get("last_connected_at")
    closed = state.get("last_disconnected_at")
    if not isinstance(opened, str) or not isinstance(closed, str):
        return 0.0
    try:
        opened_at = datetime.fromisoformat(opened.replace("Z", "+00:00"))
        closed_at = datetime.fromisoformat(closed.replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    if opened_at.tzinfo is None or opened_at.utcoffset() is None:
        return 0.0
    if closed_at.tzinfo is None or closed_at.utcoffset() is None:
        return 0.0
    return max(0.0, (closed_at - opened_at).total_seconds())


def _provider_frame_is_recent(now: datetime | None = None) -> bool:
    """Treat recent provider traffic as proof that the upstream socket is still active."""
    current = now or datetime.now(timezone.utc)
    with _lock:
        raw_timestamp = _state.get("last_provider_frame_at")
    if not isinstance(raw_timestamp, str) or not raw_timestamp:
        return False
    try:
        frame_time = datetime.fromisoformat(raw_timestamp.replace("Z", "+00:00"))
    except ValueError:
        return False
    if frame_time.tzinfo is None or frame_time.utcoffset() is None:
        return False
    age_seconds = (current - frame_time).total_seconds()
    return -FUTURE_TOLERANCE_SECONDS <= age_seconds <= APPLICATION_FRAME_GRACE_SECONDS


def _send_application_pings(ws: websocket.WebSocketApp) -> None:
    """Send application pings on fixed deadlines, independent of pong latency."""
    next_ping_at = time.monotonic() + APPLICATION_PING_INTERVAL_SECONDS
    while not _stop_event.is_set():
        # Keep a fixed send cadence. Waiting for a pong must not add another
        # full ping interval and allow SiftingIO's own ping watchdog to expire.
        wait_seconds = max(0.0, next_ping_at - time.monotonic())
        if _stop_event.wait(wait_seconds):
            return
        try:
            _application_pong_event.clear()
            with _provider_send_lock:
                if _stop_event.is_set() or ws is not _ws:
                    return
                ws.send(json.dumps({"op": "ping"}))
            _set_state(
                application_pings_sent=int(_state.get("application_pings_sent", 0)) + 1,
                last_application_ping_at=datetime.now(timezone.utc).isoformat(),
            )
        except Exception as exc:
            LOGGER.warning(
                "SiftingIO application heartbeat write failed type=%s; closing transport",
                type(exc).__name__,
            )
            try:
                ws.close()
            except Exception:
                LOGGER.debug("SiftingIO transport was already closed after heartbeat write failure")
            return

        if not _application_pong_event.wait(APPLICATION_PONG_TIMEOUT_SECONDS):
            if _stop_event.is_set() or ws is not _ws:
                return
            if _provider_frame_is_recent():
                LOGGER.warning(
                    "SIFTING_DIAGNOSTIC application_pong_missing_but_provider_active "
                    "next_ping_in_seconds=%.1f frame_grace_seconds=%.1f",
                    max(0.0, next_ping_at + APPLICATION_PING_INTERVAL_SECONDS - time.monotonic()),
                    APPLICATION_FRAME_GRACE_SECONDS,
                )
            else:
                LOGGER.warning(
                    "SIFTING_DIAGNOSTIC application_heartbeat_timeout interval_seconds=%.1f "
                    "timeout_seconds=%.1f frame_grace_seconds=%.1f",
                    APPLICATION_PING_INTERVAL_SECONDS,
                    APPLICATION_PONG_TIMEOUT_SECONDS,
                    APPLICATION_FRAME_GRACE_SECONDS,
                )
                _broadcast_relay_event({
                    "f": "status",
                    "status": "ERROR",
                    "detail": "SiftingIO heartbeat response timed out; reconnecting the shared stream.",
                })
                try:
                    ws.close()
                except Exception:
                    LOGGER.debug("SiftingIO transport was already closed after heartbeat timeout")
                return

        # Advance the original deadline, not "now + interval". When a pong is
        # delayed or missing, the next ping still goes out at the 15s cadence.
        next_ping_at += APPLICATION_PING_INTERVAL_SECONDS
        now = time.monotonic()
        if next_ping_at <= now:
            next_ping_at = now + APPLICATION_PING_INTERVAL_SECONDS


def _on_open(ws: websocket.WebSocketApp) -> None:
    """Mark the transport open, but wait for SiftingIO's auth ACK before subscribing."""
    _application_pong_event.clear()
    LOGGER.warning("SIFTING_DIAGNOSTIC websocket_transport_open")
    with _lock:
        _state["connection_count"] = int(_state.get("connection_count", 0)) + 1
        _state["last_connected_at"] = datetime.now(timezone.utc).isoformat()
    _set_state(
        connected=True,
        authenticated=False,
        subscribed=False,
        status="AUTHENTICATING",
        last_error=None,
        last_close_code=None,
        last_close_reason=None,
        application_pings_sent=0,
        application_pongs_received=0,
        last_application_ping_at=None,
        last_application_pong_at=None,
        control_ping_frames_received=0,
        control_pong_frames_received=0,
        last_control_ping_at=None,
        last_control_pong_at=None,
    )
    _broadcast_relay_event(
        {"f": "status", "status": "CONNECTING", "detail": "Backend is connecting to the shared SiftingIO stream."}
    )


def _on_message(ws: websocket.WebSocketApp, raw: str) -> None:
    try:
        message = json.loads(raw)
    except (TypeError, ValueError):
        _set_state(last_error="Received a non-JSON WebSocket frame.")
        _broadcast_relay_event({"f": "status", "status": "ERROR", "detail": "SiftingIO returned a non-JSON frame."})
        return
    if not isinstance(message, dict):
        return
    frame = message.get("f")
    _set_state(
        last_provider_frame_at=datetime.now(timezone.utc).isoformat(),
        last_provider_frame_type=str(frame or "unknown")[:24],
    )
    if frame == "ack":
        operation = message.get("op")
        if operation == "auth":
            with _lock:
                already_authenticated = bool(_state.get("authenticated"))
                if not already_authenticated:
                    _provider_subscribed_symbols.clear()
                    _provider_pending_symbols.clear()
                    _provider_pending_unsubscribe.clear()
                    _provider_initial_ticks_pending.clear()
            if not already_authenticated:
                _clear_all_subscription_retries()
                _set_state(
                    authenticated=True,
                    status="AUTHENTICATED",
                    last_error=None,
                    provider_tier=str(message.get("tier") or "")[:40] or None,
                    max_connections=message.get("max_conn"),
                    active_connections=message.get("active_conn"),
                    max_subscriptions=message.get("max_subs"),
                )
                LOGGER.warning(
                    "SIFTING_DIAGNOSTIC authenticated tier=%s active_connections=%s max_connections=%s max_subscriptions=%s",
                    str(message.get("tier") or "unknown")[:40],
                    message.get("active_conn"),
                    message.get("max_conn"),
                    message.get("max_subs"),
                )
                # max_conn=1 is expected: this backend is the single owner of
                # the connection. The provider ACK is not a reason to close it.
                _send_provider_subscription_diff(ws)
                threading.Thread(
                    target=_send_application_pings,
                    args=(ws,),
                    name="siftingio-xau-app-ping",
                    daemon=True,
                ).start()
            return
        if operation == "subscribe":
            raw_symbols = message.get("symbols")
            symbols = [str(item).upper() for item in raw_symbols] if isinstance(raw_symbols, list) else []
            with _lock:
                _provider_subscribed_symbols.update(symbols)
                _provider_pending_symbols.difference_update(symbols)
            for symbol in symbols:
                _clear_subscription_retry(symbol)
            if SYMBOL in symbols:
                _set_state(subscribed=True, status="SUBSCRIBED")
            LOGGER.warning(
                "SIFTING_DIAGNOSTIC subscription_acknowledged product=%s symbols=%s",
                str(message.get("product") or "unknown")[:12],
                ",".join(symbols)[:160],
            )
            _broadcast_relay_event({
                "f": "status",
                "status": "CONNECTED",
                "symbols": symbols,
                "detail": "Backend SiftingIO subscription acknowledged; waiting for fresh ticks.",
            }, symbols=symbols)
            return
        if operation == "unsubscribe":
            raw_symbols = message.get("symbols")
            symbols = [str(item).upper() for item in raw_symbols] if isinstance(raw_symbols, list) else []
            with _lock:
                _provider_subscribed_symbols.difference_update(symbols)
                _provider_pending_symbols.difference_update(symbols)
                _provider_pending_unsubscribe.difference_update(symbols)
            _send_provider_subscription_diff(ws)
            return
        return
    if frame == "pong":
        _application_pong_event.set()
        with _lock:
            pong_count = int(_state.get("application_pongs_received", 0)) + 1
        _set_state(
            application_pongs_received=pong_count,
            last_application_pong_at=datetime.now(timezone.utc).isoformat(),
        )
        if pong_count == 1:
            LOGGER.warning("SIFTING_DIAGNOSTIC application_heartbeat_pong_received")
        return
    if frame == "error":
        code = str(message.get("code") or "provider_error")[:80]
        detail = str(message.get("message") or "Provider rejected the stream request.")[:240]
        raw_symbols = message.get("symbols")
        affected = [str(item).upper() for item in raw_symbols] if isinstance(raw_symbols, list) else []
        product = str(message.get("product") or "")
        if not affected and product in {"com", "fx"}:
            affected = [symbol for symbol in _desired_stream_symbols() if _product_for_symbol(symbol) == product]
        with _lock:
            rejected_symbols = affected or _desired_stream_symbols()
            _provider_pending_symbols.difference_update(rejected_symbols)
            _provider_subscribed_symbols.difference_update(rejected_symbols)
            _provider_pending_unsubscribe.difference_update(rejected_symbols)
            _provider_initial_ticks_pending.difference_update(rejected_symbols)
        _set_state(
            authenticated=False if code == "max_connections" else bool(_state.get("authenticated")),
            subscribed=False if code == "max_connections" else bool(_state.get("subscribed")),
            last_error=f"{code}: {detail}",
            status="ERROR",
        )
        LOGGER.warning("SiftingIO stream provider error code=%s message=%s", code, detail)
        _broadcast_relay_event({
            "f": "status",
            "status": "ERROR",
            "symbols": affected,
            "detail": f"SiftingIO {code}: {detail}",
        }, symbols=affected if affected else None)
        if code == "max_connections":
            _clear_all_subscription_retries()
            try:
                ws.close(status=1000, reason="max connections")
            except Exception:
                LOGGER.exception("Could not close provider stream after max_connections rejection")
        elif not _is_permanent_subscription_error(code):
            # Retry only the rejected pair(s), respecting provider Retry-After
            # when supplied. Do not restart the shared socket or interrupt
            # unaffected symbol subscriptions.
            _schedule_symbol_subscription_retries(
                ws,
                rejected_symbols,
                _subscription_retry_after_seconds(message),
            )
        else:
            LOGGER.warning(
                "SIFTING_DIAGNOSTIC symbol_subscription_retry_skipped code=%s symbols=%s reason=permanent_provider_rejection",
                code, ",".join(rejected_symbols)[:160],
            )
        return
    if frame != "tick":
        return

    with _lock:
        tick_frames_received = int(_state.get("tick_frames_received", 0)) + 1
        _state["tick_frames_received"] = tick_frames_received
        first_tick_frame = tick_frames_received == 1
        if first_tick_frame:
            _state["first_tick_frame_at"] = datetime.now(timezone.utc).isoformat()
    if first_tick_frame:
        LOGGER.warning(
            "SIFTING_DIAGNOSTIC first_tick_frame_received symbol=%s",
            str(message.get("s") or "unknown")[:24],
        )

    tick = _valid_tick(message)
    if tick is None:
        return
    symbol = tick["symbol"]
    with _lock:
        initial_frame = symbol in _provider_initial_ticks_pending
        _provider_initial_ticks_pending.discard(symbol)
    frame_payload = {
        "f": "tick",
        "s": symbol,
        "p": str(tick["price"]),
        "b": str(tick["bid"]),
        "a": str(tick["ask"]),
        "t": int(tick["timestamp_ms"]),
        "initial": initial_frame,
    }
    with _lock:
        market_ticks = dict(_state.get("market_ticks") or {})
        first_valid_tick_for_symbol = symbol not in market_ticks
        market_ticks[symbol] = tick
        _state["market_ticks"] = market_ticks
    if first_valid_tick_for_symbol:
        LOGGER.warning(
            "SIFTING_DIAGNOSTIC first_valid_symbol_tick_received symbol=%s tick_age_seconds=%.3f provider_timestamp=%s",
            symbol,
            float(tick["age_seconds"]),
            str(tick["timestamp"])[:40],
        )
    _broadcast_relay_event(frame_payload, symbol=symbol)

    if symbol != SYMBOL:
        return

    global _last_arrival_monotonic, _last_provider_tick_ms
    arrival_monotonic = time.monotonic()
    with _lock:
        if _last_arrival_monotonic is not None:
            arrival_gap = max(0.0, arrival_monotonic - _last_arrival_monotonic)
            _state["last_arrival_gap_seconds"] = round(arrival_gap, 3)
            _state["max_arrival_gap_seconds"] = round(max(float(_state.get("max_arrival_gap_seconds", 0.0)), arrival_gap), 3)
        if _last_provider_tick_ms is not None:
            provider_gap = max(0.0, (tick["timestamp_ms"] - _last_provider_tick_ms) / 1000.0)
            _state["last_provider_timestamp_gap_seconds"] = round(provider_gap, 3)
            _state["max_provider_timestamp_gap_seconds"] = round(max(float(_state.get("max_provider_timestamp_gap_seconds", 0.0)), provider_gap), 3)
            if provider_gap > 10.0:
                _state["provider_timestamp_gap_events"] = int(_state.get("provider_timestamp_gap_events", 0)) + 1
        _last_arrival_monotonic = arrival_monotonic
        _last_provider_tick_ms = int(tick["timestamp_ms"])
    _record_tick_as_candles(tick)
    with _lock:
        ticks_received = int(_state.get("ticks_received", 0)) + 1
        _state.update({
            "status": "LIVE",
            "subscribed": True,
            "last_tick": tick,
            "last_tick_at": tick["timestamp"],
            "last_tick_age_seconds": tick["age_seconds"],
            "ticks_received": ticks_received,
            "last_error": None,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        })
        if ticks_received == 1:
            _state["first_valid_tick_at"] = datetime.now(timezone.utc).isoformat()
    if ticks_received == 1:
        LOGGER.warning(
            "SIFTING_DIAGNOSTIC first_valid_tick_received tick_age_seconds=%.3f provider_timestamp=%s",
            float(tick["age_seconds"]),
            str(tick["timestamp"])[:40],
        )

def _safe_websocket_error_detail(error: Any) -> str:
    detail = str(error or "").strip()
    configured_key = os.getenv("SIFTING_API_KEY", "").strip()
    if configured_key:
        detail = detail.replace(configured_key, "[REDACTED]")
        detail = detail.replace(quote(configured_key, safe=""), "[REDACTED]")
    # The stream key is sent in a query string. Never let an exception message
    # reintroduce it into application logs or status endpoints.
    detail = detail[:220]
    return detail or type(error).__name__


def _guard_websocket_callback(callback_name: str, callback: Any) -> Any:
    """Log callback stack traces so upstream socket errors are actionable."""
    def guarded(*args: Any, **kwargs: Any) -> Any:
        try:
            return callback(*args, **kwargs)
        except Exception:
            LOGGER.exception(
                "SIFTING_DIAGNOSTIC websocket_callback_failed callback=%s",
                callback_name,
            )
            raise
    return guarded


def _on_error(ws: websocket.WebSocketApp, error: Any) -> None:
    error_type = type(error).__name__
    error_detail = _safe_websocket_error_detail(error)
    # Preserve authentication/subscription flags until on_close records them.
    # websocket-client invokes on_error before on_close, so clearing them here
    # made a healthy authenticated stream look like it never authenticated.
    with _lock:
        authenticated = bool(_state.get("authenticated"))
        subscribed = bool(_state.get("subscribed"))
        ticks_received = int(_state.get("ticks_received", 0))
        last_provider_frame_type = _state.get("last_provider_frame_type")
    _set_state(
        connected=False,
        status="ERROR",
        last_error=error_type + ": " + error_detail,
    )
    LOGGER.warning(
        "SiftingIO WebSocket error type=%s detail=%s authenticated=%s subscribed=%s ticks_received=%s last_provider_frame=%s",
        error_type, error_detail, authenticated, subscribed, ticks_received, last_provider_frame_type,
    )
    _broadcast_relay_event({
        "f": "status",
        "status": "ERROR",
        "detail": "Backend SiftingIO connection error: " + error_type + " · " + error_detail,
    })


def _on_ping(ws: websocket.WebSocketApp, payload: Any) -> None:
    """Record provider control pings; websocket-client automatically replies with pong."""
    LOGGER.info("SIFTING_DIAGNOSTIC upstream_control_ping_received auto_pong=websocket_client")
    _set_state(
        control_ping_frames_received=int(_state.get("control_ping_frames_received", 0)) + 1,
        last_control_ping_at=datetime.now(timezone.utc).isoformat(),
    )


def _on_pong(ws: websocket.WebSocketApp, payload: Any) -> None:
    """Record control-pong replies from SiftingIO."""
    _set_state(
        control_pong_frames_received=int(_state.get("control_pong_frames_received", 0)) + 1,
        last_control_pong_at=datetime.now(timezone.utc).isoformat(),
    )


def _on_close(ws: websocket.WebSocketApp, close_status_code: Any, close_msg: Any) -> None:
    _application_pong_event.set()
    with _lock:
        _state["last_disconnected_at"] = datetime.now(timezone.utc).isoformat()
        was_authenticated = bool(_state.get("authenticated"))
        was_subscribed = bool(_state.get("subscribed"))
        ticks_received = int(_state.get("ticks_received", 0))
        last_provider_frame_type = _state.get("last_provider_frame_type")
        app_pings_sent = int(_state.get("application_pings_sent", 0))
        app_pongs_received = int(_state.get("application_pongs_received", 0))
        last_app_ping_at = _state.get("last_application_ping_at")
        last_app_pong_at = _state.get("last_application_pong_at")
        control_pings = int(_state.get("control_ping_frames_received", 0))
        control_pongs = int(_state.get("control_pong_frames_received", 0))
    reason = str(close_msg or "")[:240]
    close_code = int(close_status_code) if isinstance(close_status_code, int) else None
    detail = reason or (
        "Connection closed before authentication was acknowledged."
        if not was_authenticated else
        "Connection closed by SiftingIO."
    )
    _set_state(
        connected=False,
        authenticated=False,
        subscribed=False,
        status="DISCONNECTED",
        last_close_code=close_code,
        last_close_reason=reason or None,
        last_error=f"{close_code}: {detail}" if close_code is not None else detail,
    )
    LOGGER.warning(
        "SiftingIO WebSocket closed code=%s reason=%s authenticated=%s subscribed=%s "
        "ticks_received=%s last_provider_frame=%s app_pings_sent=%s app_pongs_received=%s "
        "last_app_ping_at=%s last_app_pong_at=%s control_pings=%s control_pongs=%s",
        close_code, detail, was_authenticated, was_subscribed, ticks_received,
        last_provider_frame_type, app_pings_sent, app_pongs_received,
        last_app_ping_at, last_app_pong_at, control_pings, control_pongs,
    )
    _clear_all_subscription_retries()
    with _lock:
        _provider_subscribed_symbols.clear()
        _provider_pending_symbols.clear()
        _provider_pending_unsubscribe.clear()
        _provider_initial_ticks_pending.clear()
    _broadcast_relay_event({
        "f": "status",
        "status": "DISCONNECTED",
        "detail": f"Backend SiftingIO connection closed ({close_code}: {detail}). Reconnecting upstream.",
    })


def _run() -> None:
    global _ws
    retry_seconds = 1.0
    # Render rolling deployments start the replacement before stopping the old
    # instance. Give the predecessor time to close its single SiftingIO socket.
    if _stop_event.wait(STARTUP_STAGGER_SECONDS):
        LOGGER.info("SiftingIO XAUUSD startup grace period cancelled during shutdown")
        return
    attempt = 0
    while not _stop_event.is_set():
        attempt += 1
        LOGGER.warning("SIFTING_DIAGNOSTIC connection_attempt=%s", attempt)
        key = os.getenv("SIFTING_API_KEY", "").strip()
        if not key:
            _set_state(status="OFFLINE", connected=False, last_error="SIFTING_API_KEY is not configured.")
            return
        url = _stream_url_for_key(key)
        app = websocket.WebSocketApp(
            url,
            on_open=_guard_websocket_callback("on_open", _on_open),
            on_message=_guard_websocket_callback("on_message", _on_message),
            on_error=_on_error,
            on_close=_guard_websocket_callback("on_close", _on_close),
            on_ping=_guard_websocket_callback("on_ping", _on_ping),
            on_pong=_guard_websocket_callback("on_pong", _on_pong),
        )
        # Do not let a previous socket's timestamps make a failed new attempt
        # look like a stable session when calculating reconnect backoff.
        _set_state(last_connected_at=None, last_disconnected_at=None)
        with _lock:
            _ws = app
        try:
            # SiftingIO's documented keepalive is the JSON application ping.
            # Do not originate RFC 6455 control pings: some provider edges do
            # not return control pongs and websocket-client then times out an
            # otherwise active market-data stream. Incoming control pings are
            # still handled automatically by websocket-client.
            app.run_forever()
        except Exception as exc:
            _set_state(connected=False, status="ERROR", last_error=type(exc).__name__)
            LOGGER.warning("SiftingIO stream loop failed type=%s", type(exc).__name__)
        finally:
            with _lock:
                if _ws is app:
                    _ws = None
        state = get_xau_stream_status()
        close_reason = str(state.get("last_close_reason") or state.get("last_error") or "")
        connection_uptime_seconds = _connection_uptime_seconds(state)
        retry_seconds = _next_retry_delay(
            retry_seconds,
            close_reason,
            connection_uptime_seconds=connection_uptime_seconds,
        )
        LOGGER.warning(
            "SiftingIO XAUUSD reconnect scheduled in %.1fs after %.1fs connection; close reason=%s",
            retry_seconds, connection_uptime_seconds, close_reason[:120] or "unknown",
        )
        if _stop_event.wait(retry_seconds):
            break
    _set_state(status="STOPPED", connected=False, subscribed=False)


def start_xau_stream() -> None:
    global _thread
    key_configured = bool(os.getenv("SIFTING_API_KEY", "").strip())
    if not key_configured:
        _set_state(status="OFFLINE", connected=False, authenticated=False, subscribed=False,
                   last_error="SIFTING_API_KEY is not configured.")
        LOGGER.error(
            "SiftingIO XAUUSD stream worker not started reason=missing_api_key "
            "environment_variable=SIFTING_API_KEY"
        )
        return
    if SYMBOL in _desired_stream_symbols():
        _start_active_persistence_worker()
    with _lock:
        if _thread is not None and _thread.is_alive():
            LOGGER.info("SiftingIO XAUUSD stream worker already running")
            return
        _stop_event.clear()
        _thread = threading.Thread(target=_run, name="siftingio-xau-stream", daemon=True)
        _thread.start()
    _set_state(status="CONNECTING", connected=False, authenticated=False, subscribed=False, last_error=None)
    LOGGER.warning(
        "SIFTING_DIAGNOSTIC worker_started api_key_configured=true "
        "startup_stagger_seconds=%.1f application_ping_interval_seconds=%.1f",
        STARTUP_STAGGER_SECONDS, APPLICATION_PING_INTERVAL_SECONDS,
    )


def stop_xau_stream() -> None:
    global _thread, _ws, _active_persist_thread
    _cancel_relay_idle_shutdown()
    _stop_event.set()
    _application_pong_event.set()
    _clear_all_subscription_retries()
    with _lock:
        app = _ws
        thread = _thread
        _ws = None
        # Keep the thread reference until it has actually exited. A new
        # session must not start a second provider socket during this window.
        _provider_subscribed_symbols.clear()
        _provider_pending_symbols.clear()
        _provider_pending_unsubscribe.clear()
        _provider_initial_ticks_pending.clear()
    if app is not None:
        try:
            app.close()
        except Exception:
            LOGGER.exception("Failed to close SiftingIO WebSocket cleanly")
    if thread is not None and thread.is_alive():
        thread.join(timeout=10)
    with _lock:
        if _thread is thread and (thread is None or not thread.is_alive()):
            _thread = None

    # Flush one last active snapshot on graceful shutdown. It is quarantined on
    # the next boot and cannot be promoted into a completed signal candle.
    _active_persist_stop.set()
    with _lock:
        persist_thread = _active_persist_thread
    if persist_thread is not None and persist_thread.is_alive():
        persist_thread.join(timeout=5)
    with _lock:
        if _active_persist_thread is persist_thread and (
            persist_thread is None or not persist_thread.is_alive()
        ):
            _active_persist_thread = None
    _persist_active_snapshot()
    _set_state(status="STOPPED", connected=False, subscribed=False)


def get_xau_stream_status() -> dict[str, Any]:
    with _lock:
        result = dict(_state)
        if result.get("last_tick"):
            result["last_tick"] = dict(result["last_tick"])
    tick = result.get("last_tick")
    if tick:
        age = max(0.0, time.time() - (int(tick["timestamp_ms"]) / 1000.0))
        result["last_tick_age_seconds"] = round(age, 3)
        if age > STALE_AFTER_SECONDS:
            result["status"] = "STALE"
    return result
