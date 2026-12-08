"""Narrow, read-only SiftingIO proxy for V2 user-supplied market-data keys.

The browser sends the user's own SiftingIO key in X-API-Key. This router
forwards it only to fixed, allow-listed SiftingIO endpoints; keys are never
stored, returned, or written to logs.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
import http.client
import gzip
import json
import math
import urllib.error
import urllib.parse
import urllib.request

from fastapi import APIRouter, Header, HTTPException, Query, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from app.siftingio_stream import (
    claim_v2_relay_session,
    create_v2_relay_session,
    release_v2_relay_session,
)

router = APIRouter(prefix="/api/v1/direct-feed/siftingio", tags=["market-data"])

COMMODITY_SYMBOLS = frozenset({
    "XAUUSD", "XAGUSD", "XPTUSD", "XPDUSD", "XALUSD", "XCUUSD",
    "XNIUSD", "XPBUSD", "XZNUSD", "WTIUSD", "UKOUSD", "NATGAS",
})
FOREX_SYMBOLS = frozenset({
    "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF",
    "NZDUSD", "EURGBP",
})
HISTORY_INTERVALS = frozenset({"1m", "5m", "15m", "30m", "1h", "1d", "1w"})
MAX_FX_BATCH = 8
QUOTE_TIMEOUT_SECONDS = 8
HISTORY_TIMEOUT_SECONDS = 12


class V2StreamSessionRequest(BaseModel):
    symbols: list[str] = Field(min_length=1, max_length=5)


def _validated_api_key(value: str) -> str:
    key = value.strip()
    if not key or len(key) > 512 or "\r" in key or "\n" in key or not key.isascii():
        raise HTTPException(status_code=401, detail="A valid SiftingIO API key is required.")
    return key


def _safe_retry_after(value: object) -> str | None:
    try:
        seconds = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(seconds) or seconds <= 0:
        return None
    return str(max(1, int(math.ceil(seconds))))


def _provider_rate_limit_error(exc: urllib.error.HTTPError) -> tuple[str, dict[str, str]]:
    """Preserve safe quota diagnostics without exposing the API key or raw body."""
    payload: dict[str, object] = {}
    try:
        raw = exc.read(16_384)
        parsed = json.loads(raw.decode("utf-8"))
        if isinstance(parsed, dict):
            payload = parsed
    except (http.client.HTTPException, OSError, UnicodeDecodeError, ValueError):
        payload = {}

    code = str(payload.get("error") or "").strip().lower()
    if not code.replace("_", "").isalnum():
        code = ""

    raw_retry = payload.get("retry_after")
    if raw_retry is None and exc.headers is not None:
        raw_retry = exc.headers.get("Retry-After")
    retry_after = _safe_retry_after(raw_retry)

    response_headers: dict[str, str] = {}
    if retry_after:
        response_headers["Retry-After"] = retry_after
    if exc.headers is not None:
        for name in (
            "X-RateLimit-Limit",
            "X-RateLimit-Remaining",
            "X-Quota-Limit",
            "X-Quota-Used",
            "X-Quota-Remaining",
        ):
            value = exc.headers.get(name)
            if value is not None and len(str(value)) <= 64:
                response_headers[name] = str(value)

    if code == "monthly_quota_exceeded":
        used = payload.get("used")
        quota = payload.get("quota")
        detail = "SiftingIO monthly REST quota exhausted"
        if isinstance(used, (int, float)) and isinstance(quota, (int, float)):
            detail += f" ({int(used)}/{int(quota)} calls used)"
        if retry_after:
            detail += f"; provider says retry after {retry_after} seconds"
        detail += ". REST snapshots will remain unavailable until the quota resets."
        return detail, response_headers

    if code == "rate_limit_exceeded":
        detail = "SiftingIO REST rate limit reached"
        if retry_after:
            detail += f"; wait {retry_after} seconds before retrying"
        detail += "."
        return detail, response_headers

    detail = "SiftingIO returned HTTP 429 but did not provide a recognised rate-limit code."
    if retry_after:
        detail += f" Provider retry-after: {retry_after} seconds."
    return detail, response_headers


def _provider_json(
    path: str,
    api_key: str,
    params: dict[str, str] | None = None,
    *,
    timeout: int = QUOTE_TIMEOUT_SECONDS,
    compressed: bool = False,
) -> dict:
    """Call one fixed SiftingIO API path without persisting or logging the key."""
    url = "https://api.sifting.io" + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    headers = {
        "X-API-Key": api_key,
        "Accept": "application/json",
        "User-Agent": "TradeSight-V2/1.0",
    }
    if compressed:
        headers["Accept-Encoding"] = "gzip"

    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            if response.headers.get("Content-Encoding", "").lower() == "gzip" or raw[:2] == b"\\x1f\\x8b":
                raw = gzip.decompress(raw)
        payload = json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        status = exc.code if 400 <= exc.code < 500 else 502
        if exc.code == 429:
            detail, response_headers = _provider_rate_limit_error(exc)
            raise HTTPException(
                status_code=429,
                detail=detail,
                headers=response_headers or None,
            ) from exc
        detail = {
            401: "SiftingIO rejected this API key.",
            403: "This SiftingIO key is not permitted to access the requested market data.",
            404: "SiftingIO does not have this symbol or endpoint available.",
            503: "SiftingIO temporarily has no fresh data for this request.",
        }.get(exc.code, "SiftingIO market-data request failed.")
        raise HTTPException(status_code=status, detail=detail) from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, gzip.BadGzipFile) as exc:
        raise HTTPException(status_code=502, detail="SiftingIO could not be reached or returned invalid data.") from exc

    if not isinstance(payload, dict):
        raise HTTPException(status_code=502, detail="SiftingIO returned an invalid response.")
    if payload.get("error") and not isinstance(payload.get("data"), list):
        raise HTTPException(status_code=502, detail="SiftingIO returned an error response.")
    return payload


def _validate_quote(payload: dict, expected_symbol: str) -> dict:
    symbol = str(payload.get("s") or "").upper()
    bid_raw, ask_raw, stamp = payload.get("b"), payload.get("a"), payload.get("t")
    try:
        bid, ask = float(bid_raw), float(ask_raw)
        timestamp = float(stamp)
    except (TypeError, ValueError, OverflowError) as exc:
        raise HTTPException(status_code=502, detail=f"SiftingIO returned an invalid {expected_symbol} quote.") from exc

    if (
        symbol != expected_symbol
        or isinstance(bid_raw, bool) or isinstance(ask_raw, bool)
        or not math.isfinite(bid) or not math.isfinite(ask)
        or bid <= 0 or ask <= 0 or ask < bid
        or isinstance(stamp, bool) or not math.isfinite(timestamp)
        or timestamp <= 0 or not timestamp.is_integer()
    ):
        raise HTTPException(status_code=502, detail=f"SiftingIO returned an invalid {expected_symbol} quote.")

    # Keep the provider's original decimal strings and millisecond timestamp.
    return {"s": symbol, "b": bid_raw, "a": ask_raw, "t": int(timestamp)}


def _quote_for(symbol: str, venue: str, api_key: str) -> dict:
    payload = _provider_json(
        f"/v1/last/quote/{venue}/{symbol}",
        api_key,
    )
    return _validate_quote(payload, symbol)


def _parse_iso_datetime(value: str, field: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=f"{field} must be an ISO-8601 timestamp with a timezone.") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise HTTPException(status_code=422, detail=f"{field} must include a timezone.")
    return parsed


@router.get("/snapshot/forex")
def forex_snapshot(
    symbols: str = Query(..., min_length=6, max_length=80),
    x_api_key: str = Header(..., alias="X-API-Key"),
):
    """Return bid/ask snapshots for selected FX pairs using the documented per-pair API."""
    api_key = _validated_api_key(x_api_key)
    requested = list(dict.fromkeys(item.strip().upper() for item in symbols.split(",") if item.strip()))
    if not requested or len(requested) > MAX_FX_BATCH:
        raise HTTPException(status_code=422, detail=f"Request between 1 and {MAX_FX_BATCH} Forex symbols.")
    unsupported = [symbol for symbol in requested if symbol not in FOREX_SYMBOLS]
    if unsupported:
        raise HTTPException(status_code=422, detail="Unsupported Forex symbol in snapshot request.")

    # One compressed request retrieves the selected pairs; avoid a per-symbol
    # REST fan-out that would exhaust lower-tier monthly quotas.
    payload = _provider_json(
        "/v1/snapshot/forex",
        api_key,
        {"symbols": ",".join(requested)},
        compressed=True,
    )
    rows = payload.get("data")
    if not isinstance(rows, list):
        raise HTTPException(status_code=502, detail="SiftingIO returned an invalid Forex snapshot payload.")

    by_symbol: dict[str, dict] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        symbol = str(row.get("s") or "").upper()
        if symbol not in requested or symbol in by_symbol:
            continue
        try:
            by_symbol[symbol] = _validate_quote(row, symbol)
        except HTTPException:
            continue

    data = [by_symbol[symbol] for symbol in requested if symbol in by_symbol]
    errors = {
        symbol: "No valid quote for this pair in the latest SiftingIO Forex snapshot."
        for symbol in requested if symbol not in by_symbol
    }
    if not data:
        raise HTTPException(status_code=502, detail="SiftingIO returned no valid Forex quotes.")
    return {"data": data, "errors": errors}


@router.get("/quote/commodities/{symbol}")
def commodity_quote(
    symbol: str,
    x_api_key: str = Header(..., alias="X-API-Key"),
):
    """Return one timestamped commodity top-of-book snapshot."""
    normalized = symbol.strip().upper()
    if normalized not in COMMODITY_SYMBOLS:
        raise HTTPException(status_code=404, detail="Unsupported SiftingIO commodity symbol.")
    return _quote_for(normalized, "commodities", _validated_api_key(x_api_key))


@router.post("/stream-session")
async def create_stream_session(
    payload: V2StreamSessionRequest,
    x_api_key: str = Header(..., alias="X-API-Key"),
):
    """Create a short-lived ticket for the backend-owned shared SiftingIO stream."""
    api_key = _validated_api_key(x_api_key)
    try:
        ticket = create_v2_relay_session(api_key, payload.symbols, asyncio.get_running_loop())
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        "ticket": ticket,
        "expires_in_seconds": 60,
        "symbols": [str(symbol).strip().upper() for symbol in payload.symbols],
        "transport": "BACKEND_RELAY",
    }


@router.websocket("/stream")
async def shared_stream(websocket: WebSocket):
    """Fan provider ticks out to one V2 client without exposing a provider key or ticket in the URL."""
    protocol_header = websocket.headers.get("sec-websocket-protocol", "")
    ticket_prefix = "tradesight-ticket."
    ticket = next(
        (
            part.strip()[len(ticket_prefix):]
            for part in protocol_header.split(",")
            if part.strip().startswith(ticket_prefix)
        ),
        "",
    )
    if not ticket or len(ticket) < 20 or len(ticket) > 128:
        await websocket.close(code=4401, reason="Missing or invalid feed session ticket")
        return
    session = claim_v2_relay_session(ticket)
    if session is None:
        await websocket.close(code=4401, reason="Feed session expired or already used")
        return

    symbols = session["symbols"]
    queue_ref = session["queue"]
    accepted = False
    send_lock = asyncio.Lock()

    async def send(payload: dict) -> None:
        async with send_lock:
            await websocket.send_json(payload)

    try:
        await websocket.accept(subprotocol="tradesight-relay")
        accepted = True
        # This is a downstream application relay, not a second SiftingIO
        # connection. Omit max_conn so the provider's one-connection limit is
        # never confused with the browser-to-backend socket.
        await send({
            "f": "ack", "op": "auth", "tier": "backend-relay",
            "max_subs": len(symbols), "relay": True,
        })
        await send({
            "f": "status", "status": "CONNECTING", "symbols": symbols,
            "detail": "Using the backend-owned SiftingIO connection.",
        })

        async def send_provider_events() -> None:
            while True:
                try:
                    event = await asyncio.wait_for(queue_ref.get(), timeout=15)
                except asyncio.TimeoutError:
                    await send({"f": "pong", "relay": True})
                    continue
                await send(event)

        async def receive_client_frames() -> None:
            while True:
                try:
                    raw = await websocket.receive_text()
                except WebSocketDisconnect:
                    # A normal Android/WebView socket close ends this task
                    # cleanly so asyncio does not report an unobserved task error.
                    return
                try:
                    frame = json.loads(raw)
                except (TypeError, ValueError):
                    continue
                if not isinstance(frame, dict):
                    continue
                if frame.get("op") == "ping":
                    await send({"f": "pong", "relay": True})
                elif frame.get("op") in {"subscribe", "unsubscribe"}:
                    # The relay client may request only symbols in its short-lived
                    # ticket. The provider ACK is forwarded by the single upstream
                    # socket; do not claim LIVE merely because this relay accepted it.
                    requested = frame.get("symbols")
                    if isinstance(requested, list):
                        invalid = [
                            str(item).upper() for item in requested
                            if not isinstance(item, str) or str(item).upper() not in symbols
                        ]
                        if invalid:
                            await send({
                                "f": "status", "status": "ERROR",
                                "symbols": invalid,
                                "detail": "Requested symbols are not included in this backend relay session.",
                            })

        event_task = asyncio.create_task(send_provider_events())
        receive_task = asyncio.create_task(receive_client_frames())
        done, pending = await asyncio.wait(
            {event_task, receive_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            if task.cancelled():
                continue
            exception = task.exception()
            if exception:
                raise exception
    except WebSocketDisconnect:
        pass
    except Exception:
        # Socket closure and mobile network changes are expected; never log ticket material.
        pass
    finally:
        release_v2_relay_session(ticket)
        if accepted:
            try:
                await websocket.close()
            except Exception:
                pass


@router.get("/history/{symbol}")
def instrument_history(
    symbol: str,
    start: str = Query(..., min_length=10, max_length=40),
    end: str = Query(..., min_length=10, max_length=40),
    interval: str = Query(..., pattern="^(1m|5m|15m|30m|1h|1d|1w)$"),
    limit: int = Query(240, ge=45, le=2000),
    cursor: str | None = Query(None, max_length=512),
    order: str | None = Query(None, pattern="^(asc|desc)$"),
    x_api_key: str = Header(..., alias="X-API-Key"),
):
    """Proxy provider-pure OHLCV history for the V2 instrument catalogue."""
    normalized = symbol.strip().upper()
    if normalized in COMMODITY_SYMBOLS:
        venue = "commodities"
    elif normalized in FOREX_SYMBOLS:
        venue = "forex"
    else:
        raise HTTPException(status_code=404, detail="Unsupported SiftingIO history symbol.")

    start_dt = _parse_iso_datetime(start, "start")
    end_dt = _parse_iso_datetime(end, "end")
    if start_dt >= end_dt:
        raise HTTPException(status_code=422, detail="History start must be before end.")

    params = {
        "start": start,
        "end": end,
        "interval": interval,
        "limit": str(limit),
    }
    if cursor:
        params["cursor"] = cursor
    if order:
        params["order"] = order

    payload = _provider_json(
        f"/v1/hist/{venue}/{normalized}/bars",
        _validated_api_key(x_api_key),
        params,
        timeout=HISTORY_TIMEOUT_SECONDS,
        compressed=True,
    )
    if not isinstance(payload.get("data"), list):
        raise HTTPException(status_code=502, detail="SiftingIO returned an invalid candle history payload.")
    return payload
