"""Read-only SiftingIO REST proxy for browser clients, including cursor-paged history.

The client supplies its own provider key per request. TradeSight does not persist it.
"""
import logging
from typing import Literal

import httpx
from fastapi import APIRouter, Header, HTTPException, Query
from fastapi.responses import JSONResponse

router = APIRouter()
LOGGER = logging.getLogger("goldsight.direct_feed")
_FOREX_SYMBOLS = {"EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "NZDUSD", "EURGBP"}
_COMMODITY_SYMBOLS = {
    "XAUUSD", "XAGUSD", "XPTUSD", "XPDUSD", "XALUSD", "XCUUSD",
    "XNIUSD", "XPBUSD", "XZNUSD", "WTIUSD", "UKOUSD", "NATGAS",
}
_TIMEOUT = httpx.Timeout(12.0, connect=5.0)


def _require_key(value: str | None) -> str:
    key = (value or "").strip()
    if not 8 <= len(key) <= 512:
        raise HTTPException(status_code=400, detail="A valid SiftingIO API key is required.")
    return key


async def _get_provider_json(url: str, key: str, params: dict | None = None) -> JSONResponse:
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            response = await client.get(
                url,
                params=params,
                headers={"X-API-Key": key, "Accept": "application/json"},
            )
    except httpx.TimeoutException as exc:
        raise HTTPException(status_code=504, detail="SiftingIO request timed out.") from exc
    except httpx.RequestError as exc:
        raise HTTPException(status_code=502, detail="TradeSight could not reach SiftingIO.") from exc

    try:
        payload = response.json()
    except ValueError as exc:
        if response.is_success:
            raise HTTPException(
                status_code=502,
                detail="SiftingIO returned an invalid JSON response.",
            ) from exc
        payload = {"detail": f"SiftingIO returned a non-JSON error response (HTTP {response.status_code})."}

    # Preserve provider status codes so callers can distinguish bad credentials
    # (401), missing market entitlement (403), and rate limits (429) from an
    # actual TradeSight-to-provider network failure. Never log or return the key.
    forwarded_headers = {
        name: response.headers[name]
        for name in ("Retry-After", "X-RateLimit-Limit", "X-RateLimit-Remaining")
        if name in response.headers
    }
    status_code = response.status_code if response.is_success or 400 <= response.status_code < 600 else 502
    if not response.is_success:
        error_code = ""
        if isinstance(payload, dict):
            error_code = str(payload.get("code") or payload.get("error") or "")[:80]
        LOGGER.warning(
            "SiftingIO REST proxy provider_error status=%s code=%s path=%s",
            response.status_code, error_code, url.split("?", 1)[0],
        )
    return JSONResponse(content=payload, status_code=status_code, headers=forwarded_headers)


@router.get("/api/v1/direct-feed/siftingio/snapshot/forex")
async def siftingio_forex_snapshot(
    symbols: str = Query(min_length=1, max_length=64),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
):
    requested = [item.strip().upper() for item in symbols.split(",") if item.strip()]
    if not requested or len(requested) > 8 or any(item not in _FOREX_SYMBOLS for item in requested):
        raise HTTPException(status_code=422, detail="Unsupported Forex symbols.")
    return await _get_provider_json(
        "https://api.sifting.io/v1/snapshot/forex",
        _require_key(x_api_key),
        {"symbols": ",".join(dict.fromkeys(requested))},
    )


@router.get("/api/v1/direct-feed/siftingio/quote/commodities/{symbol}")
async def siftingio_commodity_quote(
    symbol: str,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
):
    normalized = symbol.upper()
    if normalized not in _COMMODITY_SYMBOLS:
        raise HTTPException(status_code=404, detail="Unsupported commodity symbol.")
    return await _get_provider_json(
        f"https://api.sifting.io/v1/last/quote/commodities/{normalized}",
        _require_key(x_api_key),
    )


@router.get("/api/v1/direct-feed/siftingio/history/{symbol}")
async def siftingio_history(
    symbol: str,
    start: str = Query(min_length=20, max_length=40),
    end: str = Query(min_length=20, max_length=40),
    interval: Literal["5m", "15m", "1h"] = Query(),
    limit: int = Query(ge=1, le=2000),
    cursor: str | None = Query(default=None, min_length=1, max_length=2048),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
):
    normalized = symbol.upper()
    if normalized in _FOREX_SYMBOLS:
        product = "forex"
    elif normalized in _COMMODITY_SYMBOLS:
        product = "commodities"
    else:
        raise HTTPException(status_code=404, detail="Unsupported SiftingIO symbol.")
    return await _get_provider_json(
        f"https://api.sifting.io/v1/hist/{product}/{normalized}/bars",
        _require_key(x_api_key),
        {
            "start": start,
            "end": end,
            "interval": interval,
            "limit": limit,
            "order": "desc",
            **({"cursor": cursor} if cursor else {}),
        },
    )
