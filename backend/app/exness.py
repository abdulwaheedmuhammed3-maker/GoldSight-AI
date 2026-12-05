"""Exness Trader API read-only market-data adapter.

Uses signed REST requests for account discovery/candle history and a signed
WebSocket handshake for fresh ticks. This module never places orders.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import math
import os
import time
from datetime import datetime, timezone
from threading import Lock
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError, URLError

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

try:
    import websocket
except ImportError:  # pragma: no cover - surfaced as a controlled offline state
    websocket = None

from app.market import MarketUnavailable, _parse_quote_pair, _quote_midpoint_spread

logger = logging.getLogger(__name__)


class _NoRedirectHandler(HTTPRedirectHandler):
    """Never forward signed EXN headers to a redirect destination."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _open_signed_request(request: Request, timeout: float = 15):
    """Open a signed request without following HTTP redirects."""
    opener = build_opener(_NoRedirectHandler)
    return opener.open(request, timeout=timeout)


TIMEFRAMES = {
    "1m": ("M1", 60),
    "5m": ("M5", 300),
    "15m": ("M15", 900),
    "30m": ("M30", 1800),
    "1h": ("H1", 3600),
    "2h": ("H2", 7200),
    "4h": ("H4", 14400),
    "1d": ("D1", 86400),
    "1w": ("W1", 604800),
    "1M": ("MN1", 2678400),
}
_LOCK = Lock()
_ACCESS_POINT: str | None = None
_INSTRUMENT_CACHE: tuple[float, set[str]] | None = None
_INSTRUMENT_CACHE_TTL_SECONDS = 300


def _discovery_gateway() -> str:
    """Require the account-specific Gateway host shown in Exness Key Management."""
    configured = os.getenv("EXN_DISCOVERY_BASE_URL", "").strip()
    if not configured:
        raise MarketUnavailable(
            "EXN_DISCOVERY_BASE_URL is missing. Copy the Gateway host from "
            "Exness Key Management's DNS widget; do not use a documentation example host."
        )
    parsed = urlsplit(configured)
    if (
        parsed.scheme.lower() != "https"
        or not parsed.hostname
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
        or parsed.username
        or parsed.password
    ):
        raise MarketUnavailable(
            "EXN_DISCOVERY_BASE_URL must be the HTTPS Gateway base URL from the "
            "Exness Key Management DNS widget, without a path or query."
        )
    return configured.rstrip("/")


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _private_key() -> Ed25519PrivateKey:
    raw = os.getenv("EXN_PRIVATE_KEY", "").strip()
    if not raw:
        raise MarketUnavailable("Exness API is not configured: EXN_PRIVATE_KEY is missing.")
    # Preferred format documented by Exness is a PEM-encoded Ed25519 private key.
    try:
        key = serialization.load_pem_private_key(raw.replace("\\n", "\n").encode(), password=None)
    except (ValueError, TypeError):
        key = None
    if isinstance(key, Ed25519PrivateKey):
        return key
    # Exness-generated secrets may be provided as a 64-character hexadecimal
    # encoding of the 32-byte Ed25519 seed. Decode this before trying Base64URL,
    # because hexadecimal strings are also valid Base64URL characters.
    if len(raw) == 64 and all(ch in "0123456789abcdefABCDEF" for ch in raw):
        try:
            return Ed25519PrivateKey.from_private_bytes(bytes.fromhex(raw))
        except ValueError:
            pass
    # Some Ed25519 libraries serialize a secret as 64 bytes: 32-byte seed
    # followed by the matching 32-byte public key. Accept this only when the
    # public half matches the public key derived from the seed.
    if len(raw) == 128 and all(ch in "0123456789abcdefABCDEF" for ch in raw):
        try:
            secret = bytes.fromhex(raw)
            candidate = Ed25519PrivateKey.from_private_bytes(secret[:32])
            derived_public = candidate.public_key().public_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PublicFormat.Raw,
            )
            if derived_public == secret[32:]:
                return candidate
        except ValueError:
            pass
    # Also accept a base64url-encoded 32-byte Ed25519 seed.
    try:
        seed = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
        if len(seed) == 32:
            return Ed25519PrivateKey.from_private_bytes(seed)
    except Exception:
        pass
    # Diagnostic details deliberately exclude the secret itself. This helps detect
    # Render values with extra quotes, prefixes, whitespace, or unexpected length.
    is_hex64 = len(raw) == 64 and all(ch in "0123456789abcdefABCDEF" for ch in raw)
    is_hex128 = len(raw) == 128 and all(ch in "0123456789abcdefABCDEF" for ch in raw)
    has_outer_quotes = len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("'", '"')
    has_0x_prefix = raw.lower().startswith("0x")
    has_whitespace = any(ch.isspace() for ch in raw)
    raise MarketUnavailable(
        "EXN_PRIVATE_KEY format rejected (secret not shown): "
        f"length={len(raw)}, hex64={is_hex64}, hex128={is_hex128}, outer_quotes={has_outer_quotes}, "
        f"0x_prefix={has_0x_prefix}, whitespace={has_whitespace}. "
        "Expected PEM, a 64-character hexadecimal seed, a validated 128-character seed+public-key hex pair, or a base64url 32-byte seed."
    )


def _signed_headers(method: str, path: str, body: bytes = b"") -> dict[str, str]:
    api_key = os.getenv("EXN_API_KEY", "").strip()
    if not api_key:
        raise MarketUnavailable("Exness API is not configured: EXN_API_KEY is missing.")
    timestamp = int(time.time() * 1000)
    idempotency_key = ""
    payload = {
        "api_key": api_key,
        "idempotency_key": idempotency_key,
        "timestamp": timestamp,
        "sign_version": 1,
        "method": method.upper(),
        "path": path,
        "body_hash": _b64url(hashlib.sha256(body).digest()),
    }
    # Serialize once: EXN-DATA and EXN-SIGN must be built from these exact bytes.
    payload_bytes = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    signature = _private_key().sign(payload_bytes)
    return {
        "Accept": "application/json",
        "EXN-API-KEY": api_key,
        "EXN-IDEMPOTENCY-KEY": idempotency_key,
        "EXN-TIMESTAMP": str(timestamp),
        "EXN-SIGN-VERSION": "1",
        "EXN-DATA": _b64url(payload_bytes),
        "EXN-SIGN": _b64url(signature),
        "User-Agent": "GoldSightAI/1.0",
    }


def _request_auth_diagnostics(
    request: Request,
    expected_path: str,
    headers: dict[str, str],
    response_headers: Any = None,
) -> dict[str, Any]:
    """Return safe signing/path/clock checks without exposing credentials or account IDs."""
    result: dict[str, Any] = {
        "signed_path_matches_transmitted_path": False,
        "payload_matches_auth_headers": False,
        "local_ed25519_signature_valid": False,
        "server_date_present": False,
        "signed_timestamp_minus_server_date_ms": None,
    }
    try:
        actual_url = urlsplit(request.full_url)
        actual_path = actual_url.path + (("?" + actual_url.query) if actual_url.query else "")
        result["signed_path_matches_transmitted_path"] = (
            expected_path == actual_path
            and request.get_method().upper() == str(headers.get("EXN-DATA", "") and "GET" or request.get_method()).upper()
        )

        encoded_data = headers["EXN-DATA"]
        encoded_signature = headers["EXN-SIGN"]
        payload_bytes = base64.urlsafe_b64decode(
            encoded_data + "=" * (-len(encoded_data) % 4)
        )
        signature = base64.urlsafe_b64decode(
            encoded_signature + "=" * (-len(encoded_signature) % 4)
        )
        payload = json.loads(payload_bytes.decode("utf-8"))
        request_body = getattr(request, "data", None) or b""
        body_hash = _b64url(hashlib.sha256(request_body).digest())
        result["payload_matches_auth_headers"] = all((
            payload.get("api_key") == headers.get("EXN-API-KEY"),
            payload.get("idempotency_key") == headers.get("EXN-IDEMPOTENCY-KEY", ""),
            str(payload.get("timestamp")) == headers.get("EXN-TIMESTAMP"),
            str(payload.get("sign_version")) == headers.get("EXN-SIGN-VERSION"),
            payload.get("method") == request.get_method().upper(),
            payload.get("path") == actual_path == expected_path,
            payload.get("body_hash") == body_hash,
        ))
        _private_key().public_key().verify(signature, payload_bytes)
        result["local_ed25519_signature_valid"] = True
    except Exception:
        # Diagnostics must never interrupt normal error handling or expose inputs.
        pass

    date_value = response_headers.get("Date") if response_headers is not None else None
    if isinstance(date_value, str) and date_value.strip():
        try:
            server_date = parsedate_to_datetime(date_value)
            if server_date.tzinfo is None:
                server_date = server_date.replace(tzinfo=timezone.utc)
            timestamp_ms = int(headers.get("EXN-TIMESTAMP", ""))
            result["server_date_present"] = True
            result["signed_timestamp_minus_server_date_ms"] = round(
                timestamp_ms - server_date.timestamp() * 1000
            )
        except (TypeError, ValueError, OverflowError):
            pass
    return result


def _json_request(base_url: str, path: str) -> dict[str, Any]:
    # Exness may return HTTP 429 during multi-timeframe history downloads.
    # Retry a few times with bounded backoff; do not spin indefinitely.
    last_error = None
    for attempt in range(4):
        headers = _signed_headers("GET", path)
        request = Request(base_url.rstrip("/") + path, headers=headers, method="GET")
        try:
            with _open_signed_request(request, timeout=15) as response:
                data = json.loads(response.read().decode("utf-8"))
                logger.info("Exness REST discovery/request succeeded: host=%s path=%s status=%s", base_url, path.split("?", 1)[0], response.status)
            if not isinstance(data, dict):
                raise MarketUnavailable("Exness returned an unexpected response format.")
            return data
        except HTTPError as exc:
            try:
                details = exc.read().decode("utf-8")[:500]
            except Exception:
                details = str(exc)
            if exc.code == 429 and attempt < 3:
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                try:
                    wait = max(1.0, min(20.0, float(retry_after)))
                except (TypeError, ValueError):
                    wait = min(2.0 ** attempt, 8.0)
                time.sleep(wait)
                last_error = exc
                continue
            if exc.code in {301, 302, 303, 307, 308}:
                location = exc.headers.get("Location", "") if exc.headers else ""
                try:
                    redirect_host = urlsplit(location).hostname or "unknown"
                except ValueError:
                    redirect_host = "unknown"
                logger.error(
                    "Exness signed REST redirect blocked: source_host=%s path=%s status=%s destination_host=%s",
                    urlsplit(base_url).hostname or "unknown",
                    path.split("?", 1)[0],
                    exc.code,
                    redirect_host,
                )
                raise MarketUnavailable(
                    f"Exness redirected a signed request (HTTP {exc.code}) to "
                    f"{redirect_host}; the redirect was blocked to protect EXN credentials. "
                    "Use the exact Gateway hostname shown in the Exness DNS widget."
                ) from exc
            if exc.code in {401, 403}:
                # Provider error codes are safe operational diagnostics; never log
                # the response body, API key, signature, or private key.
                provider_code = None
                try:
                    provider_payload = json.loads(details)
                    if isinstance(provider_payload, dict):
                        raw_code = provider_payload.get("code")
                        if isinstance(raw_code, (str, int)):
                            provider_code = str(raw_code)[:80]
                except (TypeError, ValueError):
                    pass
                auth_diagnostics = _request_auth_diagnostics(
                    request, path, headers, exc.headers,
                )
                logger.error(
                    "Exness REST authentication rejected: host=%s path=%s status=%s provider_code=%s "
                    "signed_path_match=%s payload_headers_match=%s local_signature_valid=%s "
                    "server_date_present=%s signed_timestamp_minus_server_date_ms=%s",
                    urlsplit(base_url).hostname or "unknown",
                    path.split("?", 1)[0],
                    exc.code,
                    provider_code or "unknown",
                    auth_diagnostics["signed_path_matches_transmitted_path"],
                    auth_diagnostics["payload_matches_auth_headers"],
                    auth_diagnostics["local_ed25519_signature_valid"],
                    auth_diagnostics["server_date_present"],
                    auth_diagnostics["signed_timestamp_minus_server_date_ms"],
                )
                # Keep credentials and provider response bodies out of logs and
                # client responses while making the error code actionable.
                if provider_code in {"AUTH_INVALID_API_KEY", "1000"}:
                    auth_hint = (
                        " Exness returned AUTH_INVALID_API_KEY (1000), which means the "
                        "API key identifier was rejected. Confirm EXN_API_KEY is the "
                        "active identifier for the account and that the credential pair "
                        "belongs together. This is different from a signature error. "
                        "Do not expose secrets."
                    )
                elif provider_code in {"AUTH_INVALID_SIGNATURE", "1001"}:
                    auth_hint = (
                        " Exness returned AUTH_INVALID_SIGNATURE (1001), which means "
                        "the signed request or timestamp was rejected. Check the exact "
                        "signed path and query, timestamp, payload bytes, and signature "
                        "generation; this response does not mean the API key identifier "
                        "was rejected. Do not expose secrets."
                    )
                else:
                    auth_hint = (
                        " Exness rejected the authenticated request. Check the provider "
                        "code and signed-request diagnostics; do not expose secrets."
                    )
                diagnostic_hint = (
                    " Runtime checks: "
                    f"path_match={auth_diagnostics['signed_path_matches_transmitted_path']}, "
                    f"payload_headers_match={auth_diagnostics['payload_matches_auth_headers']}, "
                    f"local_signature_valid={auth_diagnostics['local_ed25519_signature_valid']}, "
                    f"signed_timestamp_minus_server_date_ms={auth_diagnostics['signed_timestamp_minus_server_date_ms']}."
                )
                raise MarketUnavailable(
                    f"Exness REST authentication failed (HTTP {exc.code}, provider_code={provider_code or 'unknown'})."
                    f"{auth_hint}{diagnostic_hint}"
                ) from exc
            hint = " Rate limit reached; retry after a short pause or reduce request frequency." if exc.code == 429 else ""
            raise MarketUnavailable(f"Exness REST request failed (HTTP {exc.code}): {details}.{hint}") from exc
        except (URLError, TimeoutError, ValueError) as exc:
            raise MarketUnavailable(f"Exness REST request failed: {exc}") from exc
    raise MarketUnavailable(f"Exness REST request rate-limited after retries: {last_error}")


def _access_point() -> str:
    global _ACCESS_POINT
    if _ACCESS_POINT:
        return _ACCESS_POINT
    with _LOCK:
        if _ACCESS_POINT:
            return _ACCESS_POINT
        account_id = os.getenv("EXN_ACCOUNT_ID", "").strip()
        gateway = _discovery_gateway()
        if not account_id or not account_id.isdigit():
            raise MarketUnavailable("Exness API is not configured: EXN_ACCOUNT_ID is missing or invalid.")
        path = "/v1/trading/access-point?" + urlencode({"account_id": account_id})
        logger.info("Exness Access Point discovery started: gateway=%s account_id_present=%s", gateway, bool(account_id))
        data = _json_request(gateway, path)
        host = data.get("access_point")
        if not isinstance(host, str) or not host.strip():
            logger.error("Exness Access Point discovery response omitted access_point")
            raise MarketUnavailable("Exness host discovery did not return an access_point.")
        if not host.startswith(("https://", "http://")):
            host = "https://" + host
        _ACCESS_POINT = host.rstrip("/")
        logger.info("Exness Access Point discovered successfully: host=%s", _ACCESS_POINT)
        return _ACCESS_POINT


def _tick(symbol: str, timeout: float = 6.0) -> dict[str, Any]:
    if websocket is None:
        raise MarketUnavailable("websocket-client is not installed; cannot obtain Exness live ticks.")
    account_id = os.getenv("EXN_ACCOUNT_ID", "").strip()
    instrument = os.getenv("EXN_INSTRUMENT_" + symbol, symbol).strip()
    path = f"/v1/server-events/accounts/{account_id}/ws/ticks"
    base = _access_point()
    ws_url = base.replace("https://", "wss://", 1).replace("http://", "ws://", 1) + path
    headers = _signed_headers("GET", path)
    try:
        logger.info("Exness tick WebSocket connecting: host=%s path=%s instrument=%s", base, path, instrument)
        conn = websocket.create_connection(
            ws_url, header=[f"{k}: {v}" for k, v in headers.items()],
            timeout=timeout, subprotocols=["exness-ws-protocol"],
            enable_multithread=False,
        )
        logger.info("Exness tick WebSocket handshake succeeded: instrument=%s", instrument)
        try:
            conn.send(json.dumps({
                "id": "goldsight-live-tick",
                "subscribe": {"event": "ticks", "instruments": [instrument]},
            }, separators=(",", ":")))
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                try:
                    raw_message = conn.recv()
                except Exception as exc:
                    # websocket-client raises its timeout exception when no frame
                    # arrives before the socket deadline. Treat this as an empty
                    # tick window, not a generic stream failure.
                    timeout_error = getattr(websocket, "WebSocketTimeoutException", ())
                    if timeout_error and isinstance(exc, timeout_error):
                        break
                    raise
                message = json.loads(raw_message)
                if isinstance(message, dict) and (message.get("error") or message.get("id") == "goldsight-live-tick" or message.get("event") in {"error", "subscribed"}):
                    logger.info("Exness tick WebSocket control frame: instrument=%s keys=%s error=%s", instrument, sorted(message.keys()), str(message.get("error", ""))[:240])
                if not isinstance(message, dict):
                    continue
                if message.get("instrument") != instrument:
                    continue
                stamp = message.get("timestamp")
                if not isinstance(stamp, str) or not stamp.strip():
                    continue
                try:
                    parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                    if parsed.tzinfo is None or parsed.utcoffset() is None:
                        continue
                    age = datetime.now(timezone.utc).timestamp() - parsed.timestamp()
                    if not math.isfinite(age) or age > 180 or age < -30:
                        continue
                    bid, ask = _parse_quote_pair(message.get("bid"), message.get("ask"), "Exness")
                    _quote_midpoint_spread(bid, ask, "Exness")
                except (TypeError, ValueError, OverflowError, MarketUnavailable):
                    continue
                return {"instrument": instrument, "bid": bid, "ask": ask, "timestamp": parsed.astimezone(timezone.utc).isoformat()}
        finally:
            conn.close()
    except MarketUnavailable:
        raise
    except Exception as exc:
        # websocket-client exposes the HTTP response for a rejected upgrade via
        # WebSocketBadStatusException. Never forward its raw body or headers:
        # they may contain request metadata or credential material.
        bad_status_type = getattr(websocket, "WebSocketBadStatusException", ()) if websocket is not None else ()
        if bad_status_type and isinstance(exc, bad_status_type):
            status_code = getattr(exc, "status_code", None)
            response_body = getattr(exc, "resp_body", b"")
            if isinstance(response_body, bytes):
                response_body = response_body.decode("utf-8", errors="replace")
            provider_code = None
            try:
                payload = json.loads(response_body) if isinstance(response_body, str) else {}
                if isinstance(payload, dict):
                    candidate = payload.get("code") or payload.get("error_code")
                    if isinstance(candidate, (str, int)) and not isinstance(candidate, bool):
                        candidate = str(candidate)
                        if len(candidate) <= 80 and all(ch.isalnum() or ch in "_.-" for ch in candidate):
                            provider_code = candidate
            except (TypeError, ValueError):
                pass
            logger.warning(
                "Exness tick WebSocket handshake rejected: instrument=%s http_status=%s provider_code=%s",
                instrument, status_code if isinstance(status_code, int) else "unknown",
                provider_code or "unknown",
            )
            status_label = str(status_code) if isinstance(status_code, int) else "unknown"
            code_label = provider_code or "unknown"
            if status_code in {401, 403}:
                detail = "Exness rejected the signed WebSocket handshake; compare the REST signing payload with the WebSocket upgrade requirements."
            else:
                detail = "Exness rejected the WebSocket upgrade; inspect the HTTP status and provider code."
            raise MarketUnavailable(
                f"Exness live tick WebSocket handshake rejected (HTTP {status_label}, provider_code={code_label}). {detail}"
            ) from exc
        logger.warning(
            "Exness live tick WebSocket failed: instrument=%s error_type=%s",
            instrument, type(exc).__name__,
        )
        raise MarketUnavailable(
            f"Exness live tick stream failed for {instrument} ({type(exc).__name__})."
        ) from exc
    logger.warning("Exness tick WebSocket connected but no fresh tick arrived: instrument=%s timeout_seconds=%s", instrument, timeout)
    raise MarketUnavailable(f"No fresh Exness tick received for {instrument} within {timeout:g} seconds.")




def _available_instruments(base_url: str, account_id: str) -> set[str]:
    """Cache account instrument metadata to avoid repeated API calls during history downloads."""
    global _INSTRUMENT_CACHE
    now = time.monotonic()
    with _LOCK:
        if _INSTRUMENT_CACHE and now - _INSTRUMENT_CACHE[0] < _INSTRUMENT_CACHE_TTL_SECONDS:
            return set(_INSTRUMENT_CACHE[1])
    response = _json_request(base_url, f"/v1/configuration/accounts/{account_id}/instruments")
    available = response.get("instruments", [])
    names = {
        item if isinstance(item, str) else item.get("name", item.get("instrument", ""))
        for item in available
    }
    names.discard("")
    with _LOCK:
        _INSTRUMENT_CACHE = (time.monotonic(), names)
    return set(names)


def _validated_candle(item: dict[str, Any]) -> dict[str, Any]:
    """Parse one provider candle, rejecting malformed timestamps and OHLC geometry."""
    dt = datetime.fromisoformat(str(item["time"]).replace("Z", "+00:00"))
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("Candle timestamp must include a timezone.")
    bid = item.get("bid", item)
    raw_prices = tuple(bid[key] for key in ("open", "high", "low", "close"))
    if any(isinstance(value, bool) for value in raw_prices):
        raise ValueError("Candle OHLC values must be numeric, not boolean.")
    opening, high, low, close = (float(value) for value in raw_prices)
    values = (opening, high, low, close)
    if not all(math.isfinite(value) for value in values):
        raise ValueError("Candle OHLC values must be finite.")
    if low <= 0 or high < low or low > min(opening, close) or high < max(opening, close):
        raise ValueError("Candle OHLC geometry is invalid.")
    raw_volume = item.get("volume", 0)
    if isinstance(raw_volume, bool):
        raise ValueError("Candle volume must be a finite nonnegative integer.")
    volume_value = float(raw_volume)
    if not math.isfinite(volume_value) or volume_value < 0 or not volume_value.is_integer():
        raise ValueError("Candle volume must be a finite nonnegative integer.")
    volume = int(volume_value)
    return {
        "time": int(dt.timestamp()), "open": opening, "high": high,
        "low": low, "close": close, "volume": volume,
    }


def exness_quote(symbol: str, timeout: float = 8.0) -> dict[str, Any]:
    """Read a fresh Exness tick without requesting candles or invoking analysis."""
    # Use the signed tick stream as the quote authority. The REST instrument
    # metadata endpoint is not required to subscribe to ticks and may be denied
    # for some API account/key scopes even when the signed WebSocket handshake
    # is accepted. A metadata preflight would therefore incorrectly block a
    # valid XAUUSD quote before the live stream is attempted.
    tick = _tick(symbol, timeout=timeout)
    bid, ask = float(tick["bid"]), float(tick["ask"])
    return {
        "symbol": symbol, "provider_symbol": tick["instrument"], "provider": "Exness Trader API · tick feed",
        "status": "LIVE", "price": (bid + ask) / 2, "bid": bid, "ask": ask,
        "spread": ask - bid, "digits": 3 if symbol == "XAUUSD" else 5 if symbol in {"EURUSD", "GBPUSD"} else 2,
        "updated_at": tick["timestamp"], "quote_type": "broker_quote",
    }


def exness_market(symbol: str, timeframe: str, limit: int = 240) -> dict[str, Any]:
    if timeframe not in TIMEFRAMES:
        raise MarketUnavailable("Unsupported Exness chart timeframe.")
    account_id = os.getenv("EXN_ACCOUNT_ID", "").strip()
    instrument = os.getenv("EXN_INSTRUMENT_" + symbol, symbol).strip()
    ap = _access_point()
    # Confirm this symbol is enabled for the API key's trading account.
    names = _available_instruments(ap, account_id)
    if instrument not in names:
        raise MarketUnavailable(f"{instrument} is not listed as available to this Exness API account.")

    exn_tf, seconds = TIMEFRAMES[timeframe]
    start = datetime.fromtimestamp(time.time() - seconds * (limit + 2), timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    query = urlencode([
        ("instrument", instrument), ("price_type", "both"), ("timeframe", exn_tf),
        ("from", start), ("count", str(limit)),
    ])
    candles_path = f"/v1/market-data/accounts/{account_id}/candles?{query}"
    response = _json_request(ap, candles_path)
    raw_candles = response.get("candles")
    if not isinstance(raw_candles, list) or len(raw_candles) < 40:
        raise MarketUnavailable(f"Exness returned insufficient {timeframe} candles for {instrument}.")
    candles_by_time: dict[int, dict[str, Any]] = {}
    for item in raw_candles:
        if not isinstance(item, dict):
            continue
        try:
            candle = _validated_candle(item)
            # Provider pages may contain repeated timestamps. Keep one bar per
            # candle boundary so duplicates cannot inflate history sufficiency.
            candles_by_time[candle["time"]] = candle
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    candles = [candles_by_time[stamp] for stamp in sorted(candles_by_time)]
    if len(candles) < 40:
        raise MarketUnavailable("Exness candle response did not contain at least 40 distinct valid OHLC candles.")
    # Candle history and the tick stream are independent Exness endpoints. A
    # tick authentication/outage must not hide valid candles from the chart.
    # Live entry analysis still requires a validated spread (enforced by the
    # API layer), so this fallback cannot create trades from candles alone.
    tick_error = None
    try:
        tick = _tick(symbol)
    except MarketUnavailable as exc:
        tick = None
        tick_error = str(exc)
    bid = tick["bid"] if tick else None
    ask = tick["ask"] if tick else None
    return {
        "symbol": symbol, "provider_symbol": instrument, "provider": "Exness Trader API",
        "status": "LIVE", "candle_status": "LIVE",
        "quote_status": "LIVE" if tick else "OFFLINE",
        "quote_error": tick_error,
        "price": (bid + ask) / 2 if tick else None, "bid": bid, "ask": ask,
        "spread": ask - bid if tick else None,
        "digits": 3 if symbol == "XAUUSD" else 5 if symbol in {"EURUSD", "GBPUSD"} else 2,
        "updated_at": tick["timestamp"] if tick else None, "candles": candles,
    }



def exness_historical_candles(
    symbol: str,
    timeframe: str,
    start_ts: int,
    end_ts: int,
    page_size: int = 1000,
) -> list[dict[str, Any]]:
    """Fetch historical candles in bounded pages without requiring a live tick."""
    if timeframe not in TIMEFRAMES:
        raise MarketUnavailable("Unsupported Exness historical timeframe.")
    if start_ts >= end_ts:
        raise MarketUnavailable("Historical start must be before end.")
    if page_size < 50 or page_size > 1000:
        raise MarketUnavailable("Historical page size must be between 50 and 1000.")

    account_id = os.getenv("EXN_ACCOUNT_ID", "").strip()
    instrument = os.getenv("EXN_INSTRUMENT_" + symbol, symbol).strip()
    ap = _access_point()
    names = _available_instruments(ap, account_id)
    if instrument not in names:
        raise MarketUnavailable(f"{instrument} is not listed as available to this Exness API account.")

    exn_tf, seconds = TIMEFRAMES[timeframe]
    candles_by_time: dict[int, dict[str, Any]] = {}
    cursor = start_ts
    # Bound the number of pages to prevent runaway requests if the provider repeats data.
    max_pages = 100
    pages = 0
    while cursor < end_ts and pages < max_pages:
        start = datetime.fromtimestamp(cursor, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        query = urlencode([
            ("instrument", instrument), ("price_type", "both"), ("timeframe", exn_tf),
            ("from", start), ("count", str(page_size)),
        ])
        path = f"/v1/market-data/accounts/{account_id}/candles?{query}"
        response = _json_request(ap, path)
        rows = response.get("candles")
        if not isinstance(rows, list) or not rows:
            break
        page_times: list[int] = []
        for item in rows:
            if not isinstance(item, dict):
                continue
            try:
                bar = _validated_candle(item)
                stamp = bar["time"]
                if stamp < start_ts or stamp > end_ts:
                    continue
                candles_by_time[stamp] = bar
                page_times.append(stamp)
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
        if not page_times:
            break
        newest = max(page_times)
        pages += 1
        if newest < cursor or newest >= end_ts:
            break
        # Advance beyond the latest returned candle to avoid repeated-page loops.
        next_cursor = newest + seconds
        if next_cursor <= cursor:
            break
        cursor = next_cursor
    if pages >= max_pages and cursor < end_ts:
        raise MarketUnavailable("Historical candle request exceeded 100 pages; narrow the requested date range.")
    return [candles_by_time[t] for t in sorted(candles_by_time)]

