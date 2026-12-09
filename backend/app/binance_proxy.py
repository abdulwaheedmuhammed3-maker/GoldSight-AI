"""Shared, read-only Binance BTCUSDT market-data relay for V2 Android clients."""
from __future__ import annotations

import asyncio
import json
import logging
import math
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from typing import Any

import websocket
from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect

LOGGER = logging.getLogger("tradesight.binance_proxy")
router = APIRouter(prefix="/api/v1/direct-feed/binance/btc", tags=["market-data"])

_SYMBOL = "BTCUSDT"
_STREAM_URLS = (
    "wss://stream.binance.com:9443/ws/btcusdt@ticker",
    "wss://stream.binance.com:443/ws/btcusdt@ticker",
    "wss://data-stream.binance.vision/ws/btcusdt@ticker",
)
_REST_URLS = (
    "https://api-gcp.binance.com/api/v3/ticker/price?symbol=BTCUSDT",
    "https://data-api.binance.vision/api/v3/ticker/price?symbol=BTCUSDT",
    "https://api.binance.com/api/v3/ticker/price?symbol=BTCUSDT",
)
_REST_TIMEOUT_SECONDS = 3.0
_REST_CACHE_SECONDS = 5.0
_BINANCE_WS_PING_INTERVAL_SECONDS = 20
_BINANCE_WS_PING_TIMEOUT_SECONDS = 10
_MAX_CLIENTS = 6
_CLIENT_QUEUE_SIZE = 64
_lock = threading.RLock()
_worker_start_lock = threading.Lock()
_worker_stop = threading.Event()
_worker_thread: threading.Thread | None = None
_upstream_socket: websocket.WebSocketApp | None = None
_clients: dict[str, dict[str, Any]] = {}
_latest_tick: dict[str, Any] | None = None
_latest_rest_quote: dict[str, Any] | None = None
_latest_rest_quote_at = 0.0
_status: dict[str, Any] = {
    "status": "STOPPED",
    "detail": "Binance BTC relay has not been requested yet.",
    "connected": False,
    "updated_at": None,
    "last_tick_at": None,
    "ticks_received": 0,
    "last_attempt_at": None,
    "last_attempt_host": None,
}


def normalize_binance_ticker(payload: Any, now_ms: int | None = None) -> dict[str, Any] | None:
    """Validate one Binance 24-hour ticker frame before sharing it with V2."""
    if not isinstance(payload, dict) or payload.get("e") != "24hrTicker" or payload.get("s") != _SYMBOL:
        return None
    try:
        event_time = int(payload.get("E"))
        price = float(payload.get("c"))
        bid = float(payload.get("b"))
        ask = float(payload.get("a"))
        trade_id = int(payload.get("L"))
    except (TypeError, ValueError, OverflowError):
        return None
    current_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    if (
        event_time <= 0
        or event_time > current_ms + 5_000
        or current_ms - event_time > 30_000
        or not all(math.isfinite(value) and value > 0 for value in (price, bid, ask))
        or ask < bid
        or trade_id < 0
    ):
        return None
    return {
        "e": "24hrTicker",
        "E": event_time,
        "s": _SYMBOL,
        "c": str(payload.get("c")),
        "b": str(payload.get("b")),
        "a": str(payload.get("a")),
        "L": trade_id,
    }


def _enqueue_latest(queue: asyncio.Queue, payload: dict[str, Any]) -> None:
    """Keep the relay queue fresh by dropping its oldest frame when a client lags."""
    try:
        queue.put_nowait(payload)
        return
    except asyncio.QueueFull:
        pass
    try:
        queue.get_nowait()
    except asyncio.QueueEmpty:
        pass
    try:
        queue.put_nowait(payload)
    except asyncio.QueueFull:
        return


def _broadcast(payload: dict[str, Any]) -> None:
    with _lock:
        clients = list(_clients.values())
    for client in clients:
        try:
            client["loop"].call_soon_threadsafe(_enqueue_latest, client["queue"], dict(payload))
        except RuntimeError:
            # A WebView event loop can close while its socket is being released.
            continue


def _set_status(status: str, detail: str) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with _lock:
        _status.update({
            "status": status,
            "detail": detail,
            "connected": status == "CONNECTED",
            "updated_at": now,
        })
    _broadcast({"f": "status", "status": status, "detail": detail})


def _on_open(ws: websocket.WebSocketApp) -> None:
    LOGGER.warning("BINANCE_RELAY upstream_open")
    _set_status("CONNECTING", "Connected to Binance; waiting for the first validated BTCUSDT ticker.")


def _on_message(ws: websocket.WebSocketApp, raw: str) -> None:
    global _latest_tick
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        return
    tick = normalize_binance_ticker(payload)
    if tick is None:
        return
    with _lock:
        if ws is not _upstream_socket:
            return
        _latest_tick = tick
        _status["ticks_received"] = int(_status.get("ticks_received", 0)) + 1
        _status["last_tick_at"] = datetime.now(timezone.utc).isoformat()
        was_connected = bool(_status.get("connected"))
    _broadcast(tick)
    # Update backend diagnostics without sending a status frame after the tick.
    # The V2 client marks LIVE only after it validates and ingests that tick.
    if not was_connected:
        with _lock:
            _status.update({
                "status": "CONNECTED",
                "detail": "Fresh validated Binance BTCUSDT ticker received.",
                "connected": True,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            })


def _on_error(ws: websocket.WebSocketApp, error: Any) -> None:
    error_type = type(error).__name__
    LOGGER.warning("BINANCE_RELAY upstream_error type=%s", error_type)
    _set_status("ERROR", "Binance upstream WebSocket error: " + error_type + ".")


def _on_close(ws: websocket.WebSocketApp, code: Any, reason: Any) -> None:
    detail = str(reason or "Binance WebSocket closed.")[:180]
    LOGGER.warning("BINANCE_RELAY upstream_closed code=%s", code)
    _set_status("DISCONNECTED", detail)


def _run_upstream() -> None:
    global _upstream_socket
    retry_delay = 1.0
    url_index = 0
    while not _worker_stop.is_set():
        url = _STREAM_URLS[url_index % len(_STREAM_URLS)]
        app = websocket.WebSocketApp(
            url,
            on_open=_on_open,
            on_message=_on_message,
            on_error=_on_error,
            on_close=_on_close,
        )
        host = url.split("/")[2]
        with _lock:
            _upstream_socket = app
            _status["last_attempt_at"] = datetime.now(timezone.utc).isoformat()
            _status["last_attempt_host"] = host
        try:
            LOGGER.warning("BINANCE_RELAY connecting host=%s", host)
            # Keep the upstream transport alive and detect half-open sockets.
            # The V2 client still requires a validated ticker event before LIVE.
            app.run_forever(
                ping_interval=_BINANCE_WS_PING_INTERVAL_SECONDS,
                ping_timeout=_BINANCE_WS_PING_TIMEOUT_SECONDS,
            )
        except Exception as exc:
            LOGGER.warning("BINANCE_RELAY upstream loop failed type=%s", type(exc).__name__)
        finally:
            with _lock:
                if _upstream_socket is app:
                    _upstream_socket = None
        if _worker_stop.is_set():
            break
        _set_status("DISCONNECTED", "Binance stream disconnected; rotating to the next official host.")
        url_index = (url_index + 1) % len(_STREAM_URLS)
        _worker_stop.wait(retry_delay)
        retry_delay = min(retry_delay * 2, 30.0)
    with _lock:
        _upstream_socket = None
    _set_status("STOPPED", "Binance BTC relay worker stopped.")


def _ensure_worker() -> None:
    global _worker_thread
    with _worker_start_lock:
        if _worker_thread is not None and _worker_thread.is_alive():
            return
        _worker_stop.clear()
        _worker_thread = threading.Thread(
            target=_run_upstream,
            name="tradesight-binance-btc-relay",
            daemon=True,
        )
        _worker_thread.start()


def _remove_client(client_id: str) -> None:
    with _lock:
        _clients.pop(client_id, None)


@router.websocket("/stream")
async def btc_stream(websocket_client: WebSocket) -> None:
    """Fan one official Binance BTC ticker stream out to connected TradeSight clients."""
    await websocket_client.accept()
    with _lock:
        if len(_clients) >= _MAX_CLIENTS:
            await websocket_client.close(code=1013, reason="Binance relay is at client capacity")
            return
        client_id = uuid.uuid4().hex
        session = {
            "loop": asyncio.get_running_loop(),
            "queue": asyncio.Queue(maxsize=_CLIENT_QUEUE_SIZE),
        }
        _clients[client_id] = session
        current_status = dict(_status)
        latest = dict(_latest_tick) if _latest_tick else None
    _enqueue_latest(session["queue"], {
        "f": "status",
        "status": current_status["status"] if current_status["status"] != "STOPPED" else "CONNECTING",
        "detail": current_status["detail"],
    })
    if latest and int(time.time() * 1000) - int(latest["E"]) <= 5_000:
        _enqueue_latest(session["queue"], latest)
    _ensure_worker()

    async def send_events() -> None:
        while True:
            payload = await session["queue"].get()
            await websocket_client.send_json(payload)

    async def receive_frames() -> None:
        while True:
            try:
                raw = await websocket_client.receive_text()
            except WebSocketDisconnect:
                return
            try:
                frame = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if isinstance(frame, dict) and frame.get("op") == "ping":
                await websocket_client.send_json({"f": "pong"})

    sender = asyncio.create_task(send_events())
    receiver = asyncio.create_task(receive_frames())
    try:
        done, pending = await asyncio.wait(
            {sender, receiver},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            if task.cancelled():
                continue
            error = task.exception()
            if error:
                raise error
    except WebSocketDisconnect:
        pass
    except Exception:
        # Mobile WebView network changes are expected; never expose raw socket details.
        pass
    finally:
        sender.cancel()
        receiver.cancel()
        await asyncio.gather(sender, receiver, return_exceptions=True)
        _remove_client(client_id)
        try:
            await websocket_client.close()
        except Exception:
            pass


def _fetch_rest_quote() -> dict[str, str]:
    global _latest_rest_quote, _latest_rest_quote_at
    with _lock:
        cached = dict(_latest_rest_quote) if _latest_rest_quote else None
        cached_at = _latest_rest_quote_at
        latest = dict(_latest_tick) if _latest_tick else None
    now = time.time()
    if latest and now - int(latest["E"]) / 1000 <= 5.0:
        return {"symbol": _SYMBOL, "price": str(latest["c"])}
    if cached and now - cached_at <= _REST_CACHE_SECONDS:
        return cached

    failures: list[str] = []
    for url in _REST_URLS:
        try:
            request = urllib.request.Request(
                url,
                headers={"Accept": "application/json", "User-Agent": "TradeSight-Binance-Relay/1.0"},
            )
            with urllib.request.urlopen(request, timeout=_REST_TIMEOUT_SECONDS) as response:
                payload = json.loads(response.read().decode("utf-8"))
            if not isinstance(payload, dict) or payload.get("symbol") != _SYMBOL:
                raise ValueError("invalid Binance ticker payload")
            price = float(payload.get("price"))
            if not math.isfinite(price) or price <= 0:
                raise ValueError("invalid Binance ticker price")
            result = {"symbol": _SYMBOL, "price": str(payload["price"])}
            with _lock:
                _latest_rest_quote = result
                _latest_rest_quote_at = time.time()
            return result
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            failures.append(type(exc).__name__)
    raise HTTPException(
        status_code=503,
        detail="Binance public BTC snapshot unavailable from the backend (" + ", ".join(failures) + ").",
    )


@router.get("/quote")
def btc_quote() -> dict[str, str]:
    """Return a display-only latest BTC price snapshot through the backend."""
    return _fetch_rest_quote()


@router.get("/status")
def btc_stream_status() -> dict[str, Any]:
    """Expose non-sensitive relay diagnostics for deployment verification."""
    with _lock:
        return {
            "symbol": _SYMBOL,
            "status": _status.get("status", "STOPPED"),
            "connected": bool(_status.get("connected")),
            "detail": str(_status.get("detail") or ""),
            "last_attempt_at": _status.get("last_attempt_at"),
            "last_attempt_host": _status.get("last_attempt_host"),
            "last_tick_at": _status.get("last_tick_at"),
            "ticks_received": int(_status.get("ticks_received", 0)),
            "active_clients": len(_clients),
            "worker_running": bool(_worker_thread and _worker_thread.is_alive()),
        }


def stop_binance_relay() -> None:
    """Close the shared upstream socket during application shutdown."""
    _worker_stop.set()
    with _lock:
        ws = _upstream_socket
    if ws is not None:
        try:
            ws.close()
        except Exception:
            pass
