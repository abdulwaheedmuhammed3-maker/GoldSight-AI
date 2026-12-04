"""Read-only NGX stock intelligence using Kobo Terminal delayed market data."""
from __future__ import annotations

import json
import os
import time
import urllib.request
import urllib.error
from datetime import datetime, timezone
from typing import Any
from app.stock_intelligence import research_coverage

BASE = "https://koboterminal.com"
# Kobo refreshes NGX equities/market data about every 20 minutes. Cache longer
# than the provider cadence to stay within the Personal tier's 100 requests/day.
CACHE_TTL_SECONDS = 1200
WATCHLIST = {
    "GTCO": "Guaranty Trust Holding Company Plc",
    "ZENITHBANK": "Zenith Bank Plc",
    "UBA": "United Bank for Africa Plc",
    "FIDELITYBK": "Fidelity Bank Plc",
    "DANGCEM": "Dangote Cement Plc",
    "BUACEMENT": "BUA Cement Plc",
    "MTNN": "MTN Nigeria Communications Plc",
    "AIRTELAFRI": "Airtel Africa Plc",
    "PRESCO": "Presco Plc",
    "SEPLAT": "Seplat Energy Plc",
}
CACHE: dict[str, Any] = {"at": 0.0, "data": None}
OPTIONAL_CACHE_TTL_SECONDS = 6 * 60 * 60
OPTIONAL_CACHE: dict[str, dict[str, Any]] = {
    "fundamentals": {"at": 0.0, "rows": [], "meta": {"status": "NOT_CONFIGURED"}},
    "dividends": {"at": 0.0, "rows": [], "meta": {"status": "NOT_CONFIGURED"}},
}


def _get(path: str) -> Any:
    headers = {"Accept": "application/json", "User-Agent": "TradeSight/1.0"}
    key = os.getenv("NGX_KOBO_API_KEY", "").strip()
    if key:
        headers["X-API-Key"] = key
    request = urllib.request.Request(BASE + path, headers=headers)
    with urllib.request.urlopen(request, timeout=8) as response:
        return json.loads(response.read(2_000_000).decode("utf-8"))


def _unwrap_rows(payload: Any) -> list[dict]:
    """Accept Kobo's documented array and common success/data envelopes."""
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if not isinstance(payload, dict):
        return []
    candidates = [
        payload.get("data"),
        payload.get("stocks"),
        payload.get("equities"),
        payload.get("fundamentals"),
        payload.get("dividends"),
        payload.get("results"),
        payload.get("history"),
    ]
    for candidate in candidates:
        if isinstance(candidate, list):
            return [row for row in candidate if isinstance(row, dict)]
        if isinstance(candidate, dict):
            for key in ("stocks", "equities", "fundamentals", "dividends", "items", "results", "data", "history"):
                nested = candidate.get(key)
                if isinstance(nested, list):
                    return [row for row in nested if isinstance(row, dict)]
    return []


def _unwrap_market(payload: Any) -> dict:
    if not isinstance(payload, dict):
        return {}
    data = payload.get("data")
    # Market responses may be a direct object or {success: true, data: {...}}.
    if isinstance(data, dict):
        return data
    return payload


def _symbol(value: Any) -> str:
    text = str(value or "").strip().upper()
    for suffix in (".NG", ".NGX", ":NGX"):
        if text.endswith(suffix):
            text = text[: -len(suffix)]
    return text.replace(" ", "").replace("-", "")


def _num(value):
    try:
        n = float(value)
        return n if n == n and abs(n) != float("inf") else None
    except (TypeError, ValueError):
        return None


def _optional_kobo_rows(cache_name: str, path: str, response_key: str) -> tuple[list[dict], dict[str, Any]]:
    """Fetch a slow-changing optional dataset without breaking core NGX prices."""
    now = time.time()
    cached = OPTIONAL_CACHE[cache_name]
    if cached["at"] and now - cached["at"] < OPTIONAL_CACHE_TTL_SECONDS:
        return cached["rows"], cached["meta"]
    if not os.getenv("NGX_KOBO_API_KEY", "").strip():
        meta = {"status": "NOT_CONFIGURED", "source": "Kobo Terminal", "note": "Configure NGX_KOBO_API_KEY to load this dataset."}
        OPTIONAL_CACHE[cache_name] = {"at": now, "rows": [], "meta": meta}
        return [], meta
    try:
        payload = _get(path)
        rows = payload.get(response_key) if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            rows = _unwrap_rows(payload)
        rows = [row for row in rows if isinstance(row, dict)]
        meta = {"status": "AVAILABLE" if rows else "EMPTY", "source": "Kobo Terminal", "updated_at": datetime.now(timezone.utc).isoformat(), "count": len(rows)}
    except urllib.error.HTTPError as exc:
        status = "PLAN_REQUIRED" if exc.code == 403 and cache_name == "fundamentals" else ("INVALID_KEY" if exc.code == 401 else "RATE_LIMITED" if exc.code == 429 else "UNAVAILABLE")
        rows = []
        meta = {"status": status, "source": "Kobo Terminal", "http_status": exc.code, "note": "Fundamentals require a Starter plan or above." if status == "PLAN_REQUIRED" else "Optional company data could not be loaded."}
    except Exception as exc:
        rows = []
        meta = {"status": "UNAVAILABLE", "source": "Kobo Terminal", "note": str(exc)[:160]}
    OPTIONAL_CACHE[cache_name] = {"at": now, "rows": rows, "meta": meta}
    return rows, meta


def _normalise_fundamentals(row: dict | None) -> dict[str, Any]:
    if not row:
        return {}
    extra = row.get("extra") if isinstance(row.get("extra"), dict) else {}
    return {
        "pe_ratio": _num(row.get("pe_ratio")),
        "forward_pe": _num(row.get("forward_pe")),
        "eps": _num(row.get("eps")),
        "dividend_per_share": _num(row.get("dividend_per_share")),
        "dividend_yield": _num(row.get("dividend_yield")),
        "beta": _num(row.get("beta")),
        "roe": _num(row.get("roe")),
        "roa": _num(row.get("roa")),
        "current_ratio": _num(row.get("current_ratio")),
        "pb_ratio": _num(row.get("pb_ratio")),
        "debt_equity": _num(row.get("debt_equity")),
        "profit_margin": _num(row.get("profit_margin")),
        "gross_margin": _num(row.get("gross_margin")),
        "payout_ratio": _num(extra.get("payout_ratio")),
        "peg_ratio": _num(extra.get("peg_ratio")),
        "ev_ebitda": _num(extra.get("ev_ebitda")),
        "f_score": _num(extra.get("f_score")),
        "updated_at": row.get("updated_at"),
        "source": "Kobo Terminal",
    }


def _next_dividend(rows: list[dict], symbol: str, today: str | None = None) -> dict | None:
    """Return the nearest upcoming NGX ex-dividend event for one symbol."""
    today = today or datetime.now(timezone.utc).date().isoformat()
    matches = [
        row for row in rows
        if _symbol(row.get("symbol")) == symbol
        and isinstance(row.get("ex_dividend_date"), str)
        and row["ex_dividend_date"] >= today
    ]
    if not matches:
        return None
    event = min(matches, key=lambda row: row["ex_dividend_date"])
    return {
        "ex_dividend_date": event.get("ex_dividend_date"),
        "record_date": event.get("record_date"),
        "pay_date": event.get("pay_date"),
        "dividend_per_share": _num(event.get("dividend_per_share")),
        "currency": event.get("currency") or "NGN",
        "source": "Kobo Terminal",
    }


def _score(stock: dict, fundamentals: dict | None = None) -> dict:
    """Conservative research state; available ratios never auto-create a BUY."""
    has_fundamentals = bool(fundamentals and any(value is not None for value in fundamentals.values() if not isinstance(value, str)))
    missing = ["Verified fundamentals"] if not has_fundamentals else []
    missing.extend(["Multi-session technical confirmation", "Liquidity review", "Risk-defined entry/exit plan"])
    return {
        "score": None,
        "status": "WAIT — RESEARCH REVIEW REQUIRED" if has_fundamentals else "WAIT — FUNDAMENTALS NOT INCLUDED",
        "suggested_horizon": "Not assigned",
        "checks": ["Company ratios available"] if has_fundamentals else [],
        "missing": missing,
        "entry": None,
        "stop_loss": None,
        "take_profit": None,
        "reason": "Company ratios are research inputs, not a buy signal. Check reporting period, sector comparables, filings, liquidity, and a defensible entry/exit plan." if has_fundamentals else "Delayed price snapshots alone cannot justify a BUY. Verified financial statements, valuation, multi-session history, liquidity and a defensible entry/exit plan are required.",
        "data_quality": "PARTIAL" if has_fundamentals else "INSUFFICIENT",
    }


def get_ngx_intelligence(force: bool = False) -> dict:
    now = time.time()
    if not force and CACHE["data"] is not None and now - CACHE["at"] < CACHE_TTL_SECONDS:
        return CACHE["data"]

    key_configured = bool(os.getenv("NGX_KOBO_API_KEY", "").strip())
    errors: dict[str, str] = {}
    raw_stocks: Any = None
    raw_market: Any = None

    # Fetch independently: a failure in one endpoint must not discard the
    # successful response from the other.
    try:
        raw_stocks = _get("/api/ngxdata/stocks")
    except Exception as exc:
        errors["stocks"] = str(exc)[:180]
    try:
        raw_market = _get("/api/ngxdata/market")
    except Exception as exc:
        errors["market"] = str(exc)[:180]

    by_symbol = {
        _symbol(row.get("symbol") or row.get("ticker")): row
        for row in _unwrap_rows(raw_stocks)
        if row.get("symbol") or row.get("ticker")
    }
    raw_fundamentals, fundamentals_meta = _optional_kobo_rows("fundamentals", "/api/ngxdata/fundamentals", "fundamentals")
    raw_dividends, dividends_meta = _optional_kobo_rows("dividends", "/api/ngxdata/dividends-calendar?upcoming=true&limit=200", "dividends")
    fundamentals_by_symbol = {_symbol(row.get("symbol")): row for row in raw_fundamentals if row.get("symbol")}

    rows = []
    for symbol, fallback_name in WATCHLIST.items():
        quote = by_symbol.get(symbol)
        if not quote:
            continue
        fundamental_row = fundamentals_by_symbol.get(symbol)
        fundamentals = _normalise_fundamentals(fundamental_row)
        next_dividend = _next_dividend(raw_dividends, symbol)
        analysis = _score(quote, fundamentals=fundamentals)
        rows.append({
            "symbol": symbol,
            "name": quote.get("name") or fallback_name,
            "sector": quote.get("sector"),
            "price": _num(quote.get("current_price", quote.get("price", quote.get("close")))),
            "change_percent": _num(quote.get("change_percent", quote.get("changePercentage"))),
            "volume": _num(quote.get("volume")),
            "market_cap": _num(quote.get("market_cap", quote.get("marketCap"))),
            "pe_ratio": fundamentals.get("pe_ratio") if fundamentals else _num(quote.get("pe_ratio", quote.get("peRatio"))),
            "fundamentals": fundamentals,
            "research_coverage": research_coverage(fundamentals, fundamentals_meta["status"]),
            "fundamental_status": "AVAILABLE" if fundamentals else "NOT_RETURNED" if fundamentals_meta["status"] == "AVAILABLE" else fundamentals_meta["status"],
            "fundamentals_updated_at": fundamentals.get("updated_at"),
            "next_dividend": next_dividend,
            "dividend_status": "AVAILABLE" if next_dividend else "NO_UPCOMING_DIVIDEND" if dividends_meta["status"] == "AVAILABLE" else dividends_meta["status"],
            "analysis": analysis,
        })

    market = _unwrap_market(raw_market)
    market_ok = any(_num(market.get(field)) is not None for field in ("asi", "market_cap", "volume"))
    if rows and market_ok:
        status = "LIVE"
    elif rows or market_ok:
        status = "PARTIAL"
    else:
        status = "OFFLINE"

    data = {
        "status": status,
        "provider": "Kobo Terminal NGX data (delayed snapshot)",
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "market": market,
        "watchlist": rows,
        "coverage": {"requested": len(WATCHLIST), "returned": len(rows)},
        "research_data": {"fundamentals": fundamentals_meta, "dividends": dividends_meta},
        "endpoint_status": {
            "stocks": "LIVE" if rows else ("ERROR" if "stocks" in errors else "EMPTY"),
            "market": "LIVE" if market_ok else ("ERROR" if "market" in errors else "EMPTY"),
        },
        "errors": errors,
        "data_entitlement": "API key configured" if key_configured else "Public snapshot only; configure NGX_KOBO_API_KEY for authenticated access",
        "note": "Delayed market data · research only · no broker orders.",
    }
    if status == "PARTIAL":
        data["note"] += " One NGX data component is unavailable; available market data is still shown."
    elif status == "OFFLINE":
        data["note"] += " No usable NGX market or stock data was returned. No sample prices or recommendations are shown."

    CACHE.update({"at": now, "data": data})
    return data
