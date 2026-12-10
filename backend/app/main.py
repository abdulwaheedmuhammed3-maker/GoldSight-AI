from datetime import datetime, timezone, timedelta
import math
import asyncio
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
import os
import hmac
import uuid
from threading import Lock
from time import monotonic, perf_counter
from fastapi import FastAPI, HTTPException, Query, Header, Body
from pydantic import BaseModel, Field
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from app.market import MarketUnavailable, TIMEFRAME_SECONDS, analyze, build_quality_zone_trade_plan, fetch_market, fetch_cycle_weekly_history, no_setup, normalize_candles, completed_candles, candle_close_timestamp, calculate_trend, siftingio_history_diagnostics
from app.gold_cycle import calculate_gold_cycle_index, validate_gold_cycle_index
from app.multi_asset_cycle import ASSET_PROFILES as MCI_ASSET_PROFILES, calculate_multi_asset_cycle_index
from app.liquidity_delivery import analyze_liquidity_delivery
from app.market_data_manager import start_market_data_manager, stop_market_data_manager, get_tracked_quote, SYMBOLS
from app.forming_setups import evaluate_forming_candidate, update_forming_lifecycle
from app.siftingio_stream import start_xau_stream, stop_xau_stream, get_xau_stream_status, get_xau_stream_candles, restore_xau_stream_candles, set_internal_xau_required
from app.xau_candle_store import initialize_xau_candle_store, xau_candle_store_status
from app.xau_candle_integrity import audit_persisted_xau_candles
from app.backtest import run_backtest
from app.walk_forward import run_walk_forward_validation, run_rolling_walk_forward_folds
from app.cost_sensitivity import run_cost_sensitivity
from app.regime_analysis import run_regime_analysis
from app.timeframes import aggregate_15m_to_45m
from app.exness import exness_historical_candles, exness_quote
from app.exness import _json_request, _discovery_gateway
from app.market_hours import xauusd_market_status, instrument_market_status
from app.setup_history import database_configured, list_setups, import_local_setups
from app.database_diagnostics import run_database_diagnostics
from app.setup_performance import summarize_setup_performance
from app.setup_recorder import recorder_status, start_recorder, stop_recorder
from app.fundamentals import get_fundamental_news, get_fundamental_news_fast, classify_trade_context

from app.news_translation import translate_news
from app.opportunity_news import get_opportunity_news, start_news_monitor, stop_news_monitor
from app.risk_calculator import calculate_position_size
from app.currency_rates import get_currency_rates
from app.nigeria_economy import get_nigeria_economy
from app.ngx_intelligence import get_ngx_intelligence
from app.stock_intelligence import get_stock_intelligence, get_stock_fundamentals
from app.stock_portfolio import initialize_portfolio_store, get_portfolio, deposit as stock_wallet_deposit, trade as stock_portfolio_trade
from app.siftingio_proxy import router as siftingio_direct_feed_router
from app.binance_proxy import router as binance_direct_feed_router, stop_binance_relay
from app.auth import (
    initialize_auth_store, register_user, login_user, authenticate_session,
    logout_session, list_workspaces, get_workspace, create_workspace, update_workspace, delete_workspace,
)


import logging

LOGGER = logging.getLogger("tradesight.market_data")
_CLOSED_HISTORY_ERROR_LOCK = Lock()
_CLOSED_HISTORY_LAST_ERRORS: dict[tuple[str, str], str] = {}


def _log_closed_market_history_failure(symbol: str, timeframe: str, detail: str) -> None:
    """Log a new provider history failure once, without flooding request logs."""
    key = (symbol.upper(), timeframe)
    with _CLOSED_HISTORY_ERROR_LOCK:
        if _CLOSED_HISTORY_LAST_ERRORS.get(key) == detail:
            return
        _CLOSED_HISTORY_LAST_ERRORS[key] = detail
    LOGGER.warning(
        "CLOSED_MARKET_HISTORY_UNAVAILABLE symbol=%s timeframe=%s detail=%s",
        symbol.upper(), timeframe, detail,
    )


class AuthRequest(BaseModel):
    name: str = Field(..., min_length=3, max_length=40)
    pin: str = Field(..., pattern=r"^\d{4}$")


class AuthRegisterRequest(AuthRequest):
    starting_balance: float = Field(default=300000, gt=0, le=1_000_000_000_000)


class WorkspaceCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=48)
    starting_balance: float = Field(default=300000, gt=0, le=1_000_000_000_000)


class WorkspaceUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=48)
    broker: str | None = None
    accountType: str | None = None
    symbols: list[str] | None = None


class DemoAccountCreateRequest(BaseModel):
    starting_balance: float = Field(..., gt=0, le=1_000_000_000_000)


LIVE_QUOTE_MAX_AGE_SECONDS = 60
DEMO_WRITE_TOKEN_MIN_LENGTH = 24


def _require_workspace_demo_scope(session_token: str | None, workspace_id: str | None):
    """Authenticate a real user and prove ownership of the requested workspace."""
    if not session_token:
        raise HTTPException(status_code=401, detail="Sign in with your TradeSight name and PIN.")
    try:
        user = authenticate_session(session_token)
    except (PermissionError, RuntimeError) as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    if not workspace_id:
        raise HTTPException(status_code=400, detail="Select a workspace before opening its trading account.")
    workspace = get_workspace(user["id"], workspace_id)
    if not workspace:
        raise HTTPException(status_code=403, detail="You do not own this workspace.")
    from app.demo_trading import demo_workspace_scope
    return user, workspace, demo_workspace_scope(workspace_id)


def _read_authenticated_user(session_token: str | None):
    try:
        return authenticate_session(session_token)
    except (PermissionError, RuntimeError) as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc

def _require_demo_write_token(supplied_token: str | None) -> dict | None:
    """Accept a valid user session; retain the old server key for admin/legacy tooling."""
    try:
        return authenticate_session(supplied_token)
    except (PermissionError, RuntimeError):
        pass
    configured_token = os.getenv("DEMO_WRITE_TOKEN", "").strip()
    if len(configured_token) >= DEMO_WRITE_TOKEN_MIN_LENGTH and supplied_token and hmac.compare_digest(supplied_token, configured_token):
        return None
    raise HTTPException(status_code=401, detail="Sign in with your TradeSight name and PIN.")


def _require_demo_device_id(supplied_device_id: str | None) -> str:
    """Require the persistent installation UUID used to scope V1 demo data."""
    try:
        if not supplied_device_id:
            raise ValueError("missing")
        return str(uuid.UUID(supplied_device_id))
    except (ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(
            status_code=400,
            detail="A valid TradeSight device identifier is required. Update the app and retry.",
        ) from exc



# Coalesce concurrent internal V1 scanner requests for the same instrument.
# The public batch endpoint remains uncached so the dashboard always requests
# a fresh, complete snapshot; the short TTL only removes duplicate scanner work.
_MARKET_SCAN_BATCH_CACHE_TTL_SECONDS = 20.0

# Bound per-symbol timeframe fan-out on the small production CPU allocation.
try:
    _configured_market_batch_fetch_concurrency = int(
        os.getenv("MARKET_BATCH_FETCH_CONCURRENCY", "2")
    )
except ValueError:
    _configured_market_batch_fetch_concurrency = 2
MARKET_BATCH_FETCH_CONCURRENCY = max(
    1, min(3, _configured_market_batch_fetch_concurrency)
)
_SCANNER_MARKET_BATCH_CACHE_TTL_SECONDS = 600.0
_MARKET_SCAN_BATCH_CACHE: dict[str, tuple[float, dict]] = {}
_MARKET_SCAN_BATCH_LOCKS: dict[str, Lock] = {}
_MARKET_SCAN_BATCH_LOCKS_GUARD = Lock()


def _cached_market_scan_batch(symbol: str, scanner_mode: bool = False) -> dict:
    normalized = symbol.upper()
    cache_key = f"{normalized}:scanner" if scanner_mode else normalized
    cache_ttl = (
        _SCANNER_MARKET_BATCH_CACHE_TTL_SECONDS
        if scanner_mode else _MARKET_SCAN_BATCH_CACHE_TTL_SECONDS
    )
    with _MARKET_SCAN_BATCH_LOCKS_GUARD:
        symbol_lock = _MARKET_SCAN_BATCH_LOCKS.setdefault(cache_key, Lock())
    with symbol_lock:
        cached = _MARKET_SCAN_BATCH_CACHE.get(cache_key)
        now = monotonic()
        if cached is not None and now - cached[0] < cache_ttl:
            return deepcopy(cached[1])
        fresh = (
            market_batch(normalized, scanner_mode=True)
            if scanner_mode else market_batch(normalized)
        )
        if isinstance(fresh, dict):
            _MARKET_SCAN_BATCH_CACHE[cache_key] = (monotonic(), deepcopy(fresh))
        return deepcopy(fresh)


def _cached_scanner_market_batch(symbol: str) -> dict:
    return _cached_market_scan_batch(symbol, scanner_mode=True)


def clear_scanner_market_batch_cache() -> None:
    """Force one fresh scanner snapshot per recorder poll without clearing chart cache."""
    with _MARKET_SCAN_BATCH_LOCKS_GUARD:
        scanner_keys = [
            key for key in _MARKET_SCAN_BATCH_CACHE
            if key.endswith(":scanner")
        ]
        for key in scanner_keys:
            _MARKET_SCAN_BATCH_CACHE.pop(key, None)

# Lower-timeframe setup scans use higher timeframes only as directional context.
# Cache those candle snapshots until shortly after their next expected close so
# eleven instruments do not refetch the same 15m/1h/4h history on every poll.
CONTEXT_TIMEFRAMES = ("1M", "1w", "1d", "4h")
# V1 scans each execution timeframe independently; higher-timeframe trend context
# is not used to qualify or name a trade.
SCANNER_TIMEFRAMES = ("4h", "1h", "15m", "5m")
V1_ZONE_QUALITY_THRESHOLD = 80
EXECUTION_TIMEFRAMES = ("1M", "1w", "1d", "4h", "2h", "1h", "45m", "30m", "15m", "5m", "1m")
TRADE_TIMEFRAMES = ("4h", "2h", "1h", "45m", "30m", "15m", "5m", "1m")

def timeframe_display_label(timeframe: str) -> str:
    return timeframe if timeframe.endswith("m") else timeframe.upper()
_CONTEXT_FRAME_CACHE_TTL_SECONDS = {
    "1M": 3600.0, "1w": 3600.0, "1d": 300.0, "4h": 600.0,
    # Reuse completed execution-context candles until their normal refresh window.
    # TTLs remain within the signal freshness allowance for those intervals.
    "1h": 900.0, "15m": 600.0,
}
FETCH_CACHE_TIMEFRAMES = tuple(_CONTEXT_FRAME_CACHE_TTL_SECONDS)
_FETCH_CACHE_FRAME_SECONDS = {
    frame: TIMEFRAME_SECONDS[frame] for frame in FETCH_CACHE_TIMEFRAMES
}
# Trend diagnostics apply only to the original four context frames.
_CONTEXT_FRAME_SECONDS = {
    frame: TIMEFRAME_SECONDS[frame] for frame in CONTEXT_TIMEFRAMES
}
_CONTEXT_FRAME_MAX_AGE_SECONDS = {
    "1M": 3888000, "1w": 864000, "1d": 172800, "4h": 28800,
}
_CONTEXT_FRAME_CACHE_LOCK = Lock()
_CONTEXT_FRAME_MARKET_CACHE: dict[tuple[str, str], tuple[float, dict]] = {}

# MCI history is a research-only read and does not require a fresh live quote.
# Keep each instrument's validated weekly candles warm across Markets refreshes.
_MCI_WEEKLY_HISTORY_TTL_SECONDS = 3600.0
_MCI_WEEKLY_HISTORY_LOCK = Lock()
_MCI_WEEKLY_HISTORY_CACHE: dict[str, tuple[float, dict]] = {}
MCI_SYMBOLS = tuple(MCI_ASSET_PROFILES.keys())


def _fetch_cached_mci_weekly_history(symbol: str) -> dict:
    normalized = symbol.upper()
    now = monotonic()
    with _MCI_WEEKLY_HISTORY_LOCK:
        cached = _MCI_WEEKLY_HISTORY_CACHE.get(normalized)
    if cached is not None and now - cached[0] < _MCI_WEEKLY_HISTORY_TTL_SECONDS:
        return dict(cached[1])
    try:
        fresh = fetch_cycle_weekly_history(normalized, limit=500)
        candles = fresh.get("candles") if isinstance(fresh, dict) else None
        if not isinstance(candles, list) or len(candles) < 2:
            raise MarketUnavailable(f"{normalized} returned insufficient weekly history.")
        # Store only a validated, non-empty history result. A failed refresh must
        # never replace a previously verified weekly candle set.
        normalized_candles = normalize_candles(candles)
        if len(normalized_candles) < 2:
            raise MarketUnavailable(f"{normalized} returned invalid weekly OHLC history.")
        snapshot = {**fresh, "candles": normalized_candles}
        with _MCI_WEEKLY_HISTORY_LOCK:
            _MCI_WEEKLY_HISTORY_CACHE[normalized] = (monotonic(), snapshot)
        return dict(snapshot)
    except MarketUnavailable:
        if cached is not None:
            return {**cached[1], "status": "LAST_KNOWN_HISTORY"}
        raise


def _calculate_mci_asset(symbol: str) -> dict:
    try:
        weekly = _fetch_cached_mci_weekly_history(symbol)
        bars = completed_candles(
            normalize_candles(weekly.get("candles") or []), "1w",
        )
        result = calculate_multi_asset_cycle_index(
            bars, symbol=symbol, provider=weekly.get("provider"),
        )
        result["source_status"] = weekly.get("status", "HISTORY_ONLY")
        result["source_updated_at"] = weekly.get("updated_at")
        result["source_diagnostics"] = {
            "completed_weekly_candles": len(bars),
            "latest_completed_week": int(bars[-1]["time"]) if bars else None,
            "history_only": True,
        }
        if bars:
            age_seconds = max(
                0.0,
                datetime.now(timezone.utc).timestamp()
                - (int(bars[-1]["time"]) + 7 * 24 * 60 * 60),
            )
            result["source_age_days"] = round(age_seconds / 86400, 1)
            if age_seconds > 21 * 86400:
                result["source_status"] = "STALE_HISTORY"
        else:
            result["source_age_days"] = None
        return result
    except MarketUnavailable as exc:
        return {
            "symbol": symbol, "asset_class": MCI_ASSET_PROFILES[symbol]["asset_class"],
            "timeframe": "1w", "status": "OFFLINE", "score": None,
            "history_weeks": 0, "source_status": "OFFLINE",
            "reason": str(exc), "research_only": True, "trade_signal": False,
        }



def _context_frame_diagnostics(
    market_data: dict | None,
    timeframe: str,
    now_ts: float | None = None,
) -> dict:
    """Return a trend only when enough completed higher-timeframe candles are recent."""
    seconds = _CONTEXT_FRAME_SECONDS.get(timeframe)
    max_age = _CONTEXT_FRAME_MAX_AGE_SECONDS.get(timeframe)
    if seconds is None or max_age is None:
        return {"timeframe": timeframe, "trend": "UNKNOWN", "status": "OFFLINE", "age_seconds": None}
    if not isinstance(market_data, dict) or market_data.get("status") != "LIVE":
        return {"timeframe": timeframe, "trend": "UNKNOWN", "status": "OFFLINE", "age_seconds": None}
    now = datetime.now(timezone.utc).timestamp() if now_ts is None else float(now_ts)
    try:
        bars = completed_candles(market_data.get("candles") or [], timeframe, now_ts=now)
    except (MarketUnavailable, TypeError, ValueError, OverflowError):
        return {"timeframe": timeframe, "trend": "UNKNOWN", "status": "OFFLINE", "age_seconds": None}
    if len(bars) < 40:
        return {"timeframe": timeframe, "trend": "UNKNOWN", "status": "INSUFFICIENT", "age_seconds": None}
    latest = bars[-1]
    age = now - candle_close_timestamp(int(latest["time"]), timeframe)
    if age < -30 or age > max_age:
        return {
            "timeframe": timeframe, "trend": "UNKNOWN", "status": "STALE",
            "age_seconds": round(age, 1),
        }
    trend = calculate_trend(bars, timeframe)
    if trend == "UNKNOWN":
        return {
            "timeframe": timeframe, "trend": "UNKNOWN", "status": "INSUFFICIENT",
            "age_seconds": round(max(0.0, age), 1),
        }
    return {
        "timeframe": timeframe, "trend": trend, "status": "LIVE",
        "age_seconds": round(max(0.0, age), 1),
    }


def _fetch_cached_context_market(symbol: str, timeframe: str) -> dict:
    """Reuse recent higher-timeframe candles; the trend gate still validates their age."""
    ttl = _CONTEXT_FRAME_CACHE_TTL_SECONDS.get(timeframe)
    if ttl is None:
        return fetch_market(symbol, timeframe)

    key = (symbol.upper(), timeframe)
    now_mono = monotonic()
    now_epoch = datetime.now(timezone.utc).timestamp()
    seconds = _FETCH_CACHE_FRAME_SECONDS[timeframe]

    with _CONTEXT_FRAME_CACHE_LOCK:
        cached = _CONTEXT_FRAME_MARKET_CACHE.get(key)

    if cached is not None:
        cached_at, cached_data = cached
        candles = cached_data.get("candles") or []
        latest = max(candles, key=lambda candle: int(candle.get("time", 0)), default=None)
        forming_bar_expired = bool(
            latest
            and latest.get("closed") is False
            and int(latest.get("time", 0)) + seconds <= now_epoch
        )
        if now_mono - cached_at < ttl and not forming_bar_expired:
            return dict(cached_data)

    fresh = fetch_market(symbol, timeframe)
    if fresh.get("status") == "LIVE" and isinstance(fresh.get("candles"), list):
        with _CONTEXT_FRAME_CACHE_LOCK:
            _CONTEXT_FRAME_MARKET_CACHE[key] = (monotonic(), dict(fresh))
    return fresh

# Post-close grace is timeframe-specific and never turns missing candles into data.
SIGNAL_FRESHNESS_GRACE_SECONDS = {
    "1m": 180, "5m": 300, "15m": 600, "30m": 600, "45m": 600,
    "1h": 900, "2h": 1200, "4h": 1800, "1d": 3600,
    "1w": 172800, "1M": 604800,
}

def _signal_freshness_grace_seconds(timeframe: str) -> int:
    return SIGNAL_FRESHNESS_GRACE_SECONDS.get(timeframe, 0)


def _signal_freshness_window_seconds(timeframe: str) -> int:
    """Allow the current timeframe to form, plus its bounded post-close grace."""
    duration = TIMEFRAME_SECONDS.get(timeframe, 0)
    return duration + _signal_freshness_grace_seconds(timeframe) if duration else 0


def _market_intelligence(data: dict, timeframe: str) -> dict:
    """Translate verified market/signal state into concise dashboard language."""
    candle_status = str(data.get("candle_status") or data.get("status") or "OFFLINE").upper()
    signal = data.get("signal") if isinstance(data.get("signal"), dict) else {}
    side = str(signal.get("status") or signal.get("side") or "NO SETUP").upper()
    reasons = signal.get("reasons") if isinstance(signal.get("reasons"), list) else []
    technical_reason = str(reasons[0])[:500] if reasons else None

    if candle_status == "MARKET_CLOSED":
        market_name = str(data.get("symbol") or "This market")
        return {"state": "MARKET_CLOSED", "headline": "Market is closed",
                "message": f"{market_name} trading is paused until the market reopens.",
                "action": "Wait for the next market session.", "technical_reason": technical_reason}
    if candle_status != "LIVE":
        return {"state": "DATA_WAIT", "headline": "Waiting for reliable chart data",
                "message": "The latest completed candles are not fresh enough to support a dependable analysis.",
                "action": "GoldSight is keeping new setups on hold until fresh candles arrive.",
                "technical_reason": technical_reason}
    if side in {"BUY", "SELL"}:
        return {"state": "SETUP", "headline": f"{side} setup detected",
                "message": f"A {side.lower()} setup passed the current {timeframe} analysis checks.",
                "action": "Review the entry, stop loss, targets and risk before taking any trade.",
                "technical_reason": technical_reason}
    return {"state": "NO_SETUP", "headline": "No qualifying setup yet",
            "message": "Market data is available, but no zone has passed the V1 quality and risk checks.",
            "action": "Wait for a qualifying zone setup. Do not force an entry.",
            "technical_reason": technical_reason}


def _batch_candle_feed_status(states: list[str], session_closed: bool = False) -> str:
    """Report LIVE only when every required timeframe has fresh completed candles."""
    if session_closed:
        return "MARKET_CLOSED"
    if states and all(state == "LIVE" for state in states):
        return "LIVE"
    if any(state == "STALE" for state in states):
        return "STALE"
    if any(state == "LIVE" for state in states):
        return "PARTIAL"
    return "MARKET_CLOSED" if session_closed else "OFFLINE"


def _batch_provider_errors(timeframe_errors: dict[str, str], quote_snapshot: dict) -> dict[str, str]:
    """Report independent quote-tracker failures alongside candle-provider errors."""
    errors = dict(timeframe_errors)
    quote_status = str(quote_snapshot.get("status") or "OFFLINE").upper()
    detail = quote_snapshot.get("detail")
    if quote_status != "LIVE" and isinstance(detail, str) and detail.strip():
        errors["live_quote_tracker"] = detail.strip()[:500]
    return errors



def _apply_required_timeframe_context(
    signal: dict,
    required_context: tuple[str, ...],
    context_diagnostics: dict[str, dict],
    *,
    timeframe: str,
) -> dict:
    """Attach M/W/D/4H confluence without vetoing a confirmed zone reaction.

    Supply/demand and support/resistance define setup location and entry trigger.
    The higher-timeframe trends remain context and confidence inputs only.
    """
    result = dict(signal)
    diagnostics = {
        frame: {
            "timeframe": frame,
            "trend": str((context_diagnostics.get(frame) or {}).get("trend") or "UNKNOWN"),
            "status": str((context_diagnostics.get(frame) or {}).get("status") or "OFFLINE"),
            "age_seconds": (context_diagnostics.get(frame) or {}).get("age_seconds"),
        }
        for frame in CONTEXT_TIMEFRAMES
    }
    result["higher_timeframe_alignment"] = [
        {"timeframe": frame, "trend": diagnostics[frame]["trend"]}
        for frame in CONTEXT_TIMEFRAMES
    ]
    status = str(result.get("status") or result.get("side") or "NO SETUP").upper()
    candidate_side = status if status in {"BUY", "SELL"} else result.get("candidate_side")
    if candidate_side not in {"BUY", "SELL"}:
        result.setdefault("setup_state", "WATCHING")
        result["timeframe_confluence"] = {
            "direction": None,
            "aligned_count": 0,
            "minimum_required": 0,
            "aligned_timeframes": [],
            "required_timeframes": [],
            "weekly_required": False,
            "weekly_status": diagnostics["1w"]["status"],
            "weekly_trend": diagnostics["1w"]["trend"],
            "four_hour_status": diagnostics["4h"]["status"],
            "four_hour_trend": diagnostics["4h"]["trend"],
            "passed": False,
            "role": "CONTEXT_ONLY",
        }
        return result

    expected = "BULLISH" if candidate_side == "BUY" else "BEARISH"
    aligned_frames = [
        frame for frame in CONTEXT_TIMEFRAMES
        if diagnostics[frame]["status"] == "LIVE" and diagnostics[frame]["trend"] == expected
    ]
    weekly = diagnostics["1w"]
    four_hour = diagnostics["4h"]
    weekly_aligned = weekly["status"] == "LIVE" and weekly["trend"] == expected
    four_hour_aligned = four_hour["status"] == "LIVE" and four_hour["trend"] == expected
    passed = weekly_aligned and four_hour_aligned
    result["timeframe_confluence"] = {
        "direction": candidate_side,
        "aligned_count": len(aligned_frames),
        "minimum_required": 0,
        "aligned_timeframes": aligned_frames,
        "required_timeframes": [],
        "weekly_required": False,
        "weekly_status": weekly["status"],
        "weekly_trend": weekly["trend"],
        "four_hour_status": four_hour["status"],
        "four_hour_trend": four_hour["trend"],
        "passed": passed,
        "role": "CONTEXT_ONLY",
    }

    context_notes: list[str] = []
    for frame in ("1w", "4h"):
        item = diagnostics[frame]
        if item["status"] != "LIVE":
            context_notes.append(
                f"{frame} context is {item['trend']} ({item['status']}); the confirmed zone reaction remains primary while this context is unavailable."
            )
        elif item["trend"] != expected:
            context_notes.append(
                f"{frame} context is {item['trend']} against this {candidate_side} zone reaction; retained as counter-context, not vetoed."
            )

    if status in {"BUY", "SELL"}:
        result["pending_conditions"] = []
        if context_notes:
            reasons = list(result.get("reasons") or [])
            reasons.extend(note for note in context_notes if note not in reasons)
            result["reasons"] = reasons
            try:
                confidence = float(result.get("confidence"))
                if math.isfinite(confidence):
                    penalty = (8 if not weekly_aligned else 0) + (4 if not four_hour_aligned else 0)
                    result["confidence"] = max(45, confidence - penalty)
            except (TypeError, ValueError, OverflowError):
                pass
    else:
        pending = list(result.get("pending_conditions") or [])
        pending.extend(note for note in context_notes if note not in pending)
        result.update({
            "setup_state": result.get("setup_state") or "DEVELOPING",
            "candidate_side": candidate_side,
            "pending_conditions": pending,
            "trade_type": "NO TRADE",
            "news_context": None,
            "news_context_status": "NO_ACTIVE_SETUP",
        })
    return result


def _apply_batch_timeframe_context(
    signal: dict,
    timeframe: str,
    trends: dict[str, str],
    timeframes: tuple[str, ...] = EXECUTION_TIMEFRAMES,
    context_diagnostics: dict[str, dict] | None = None,
) -> dict:
    """Apply only the four configured top-down context frames to a scan result."""
    diagnostics = {
        key: dict(value)
        for key, value in (context_diagnostics or {}).items()
    }
    for frame in CONTEXT_TIMEFRAMES:
        diagnostics.setdefault(frame, {
            "timeframe": frame,
            "trend": trends.get(frame, "UNKNOWN"),
            "status": "LIVE" if trends.get(frame) not in {None, "UNKNOWN", "NONE"} else "OFFLINE",
            "age_seconds": None,
        })
    return _apply_required_timeframe_context(
        signal, CONTEXT_TIMEFRAMES, diagnostics, timeframe=timeframe,
    )


def _apply_v1_trade_quality_gates(
    results: dict[str, dict],
    context_diagnostics: dict[str, dict],
    *,
    minimum_confidence: int = 65,
) -> dict[str, dict]:
    """Apply V1 structure, liquidity and confidence gates without a timeframe-count veto.

    The 1W, 4H, 1H, 15M and 5M readings remain visible as directional context.
    No fixed number of timeframes is required to agree. A confirmed setup still
    needs a directionally matching liquidity sweep, BOS/CHoCH and minimum
    rule-alignment score. The score is not a win-probability estimate.
    """
    required_timeframes = ("1w", "4h", "1h", "15m", "5m")
    readings: dict[str, dict[str, str]] = {}

    for frame in required_timeframes:
        if frame in {"1w", "4h"}:
            diagnostic = context_diagnostics.get(frame) or {}
            status = str(diagnostic.get("status") or "OFFLINE").upper()
            trend = str(diagnostic.get("trend") or "UNKNOWN").upper()
        else:
            market_data = results.get(frame) or {}
            signal = market_data.get("signal") if isinstance(market_data.get("signal"), dict) else {}
            status = str(market_data.get("candle_status") or market_data.get("status") or "OFFLINE").upper()
            trend = str(signal.get("trend") or "UNKNOWN").upper()
        readings[frame] = {"status": status, "trend": trend}

    for timeframe, market_data in results.items():
        if not isinstance(market_data, dict):
            continue
        signal = market_data.get("signal")
        if not isinstance(signal, dict):
            continue
        side = str(signal.get("status") or signal.get("side") or "").upper()
        if side not in {"BUY", "SELL"}:
            continue

        expected = "BULLISH" if side == "BUY" else "BEARISH"
        aligned = [
            frame for frame in required_timeframes
            if readings[frame]["status"] == "LIVE"
            and readings[frame]["trend"] == expected
        ]
        structure = signal.get("structure_evidence") if isinstance(signal.get("structure_evidence"), dict) else {}
        sweep = signal.get("liquidity_sweep_evidence") if isinstance(signal.get("liquidity_sweep_evidence"), dict) else {}
        has_structure_shift = bool(
            structure.get("bullish_bos" if side == "BUY" else "bearish_bos")
            or structure.get("bullish_choch" if side == "BUY" else "bearish_choch")
        )
        has_liquidity_sweep = bool(sweep.get("bullish" if side == "BUY" else "bearish"))
        try:
            score = float(signal.get("confidence"))
        except (TypeError, ValueError, OverflowError):
            score = float("nan")

        higher_context_aligned = all(
            readings[frame]["status"] == "LIVE"
            and readings[frame]["trend"] == expected
            for frame in ("1w", "4h")
        )
        confluence = {
            "direction": side,
            "aligned_count": len(aligned),
            "minimum_required": 0,
            "aligned_timeframes": aligned,
            "required_timeframes": [],
            "observed_timeframes": list(required_timeframes),
            "required": False,
            "weekly_required": False,
            "weekly_status": readings["1w"]["status"],
            "weekly_trend": readings["1w"]["trend"],
            "four_hour_status": readings["4h"]["status"],
            "four_hour_trend": readings["4h"]["trend"],
            "passed": higher_context_aligned,
            "role": "CONTEXT_ONLY",
        }
        signal["timeframe_confluence"] = confluence

        score_passed = math.isfinite(score) and score >= minimum_confidence
        blockers: list[str] = []
        if not has_liquidity_sweep:
            blockers.append("A directionally matching liquidity sweep is required before a V1 entry.")
        if not has_structure_shift:
            blockers.append("A directionally matching BOS or CHoCH is required before a V1 entry.")
        if not score_passed:
            blockers.append(
                f"Signal alignment score is below the minimum required score of {minimum_confidence}."
            )

        # Keep the exact reason each setup passed or failed, including the
        # freshness/trend reading used for every one of the five alignment frames.
        signal["quality_gate_diagnostics"] = {
            "passed": not blockers,
            "readings": {
                frame: {
                    "status": readings[frame]["status"],
                    "trend": readings[frame]["trend"],
                    "counted_as_aligned": frame in aligned,
                }
                for frame in required_timeframes
            },
            "checks": {
                "timeframe_alignment": {
                    "required": False,
                    "passed": higher_context_aligned,
                    "role": "CONTEXT_ONLY",
                    "aligned_count": len(aligned),
                    "minimum_required": 0,
                    "aligned_timeframes": aligned,
                    "observed_timeframes": list(required_timeframes),
                },
                "liquidity_sweep": {
                    "passed": has_liquidity_sweep,
                    "required_direction": side,
                    "evidence": sweep,
                },
                "structure_shift": {
                    "passed": has_structure_shift,
                    "required": "directionally matching BOS or CHoCH",
                    "evidence": structure,
                },
                "minimum_confidence": {
                    "passed": score_passed,
                    "score": round(score, 2) if math.isfinite(score) else None,
                    "minimum_required": minimum_confidence,
                },
            },
            "blockers": list(blockers),
        }

        if blockers:
            signal.update({
                "status": "NO SETUP",
                "side": "NO SETUP",
                "setup_state": "DEVELOPING",
                "candidate_side": side,
                "entry": None,
                "stop_loss": None,
                "take_profits": [],
                "rr": None,
                "trade_type": "NO TRADE",
                "news_context": None,
                "news_context_status": "NO_ACTIVE_SETUP",
                "pending_conditions": blockers,
                "reasons": list(signal.get("reasons") or []) + blockers,
            })
        else:
            signal["pending_conditions"] = []
            signal["setup_state"] = "CONFIRMED"

    return results


def _select_highest_correlated_trade_timeframe(results: dict[str, dict]) -> str | None:
    """Select the highest independently qualified timeframe for the dashboard.

    This is a display choice only. Signals on other timeframes remain intact and
    are independently persisted by the V1 recorder; no correlation/confluence
    calculation is applied.
    """
    for timeframe in EXECUTION_TIMEFRAMES:
        market_data = results.get(timeframe) or {}
        signal = market_data.get("signal") if isinstance(market_data.get("signal"), dict) else {}
        side = str(signal.get("status") or signal.get("side") or "NO SETUP").upper()
        if side not in {"BUY", "SELL"} or signal.get("tradeable") is False:
            continue
        selected_signal = dict(signal)
        selected_signal["trigger_timeframe"] = timeframe
        selected_signal["timeframe"] = timeframe
        selected_signal["trade_timeframe"] = timeframe
        selected_signal["trade_name"] = timeframe_display_label(timeframe) + " " + side
        market_data["signal"] = selected_signal
        market_data["timeframe"] = timeframe
        market_data["trade_timeframe"] = timeframe
        return timeframe
    return None


def _zone_candidate_quality_score(raw: dict) -> int | None:
    """Score the active zone itself; this is not a probability or win-rate estimate."""
    side = str(raw.get("candidate_side") or raw.get("status") or "").upper()
    if side not in {"BUY", "SELL"}:
        return None
    context = raw.get("supply_demand_context") or raw.get("support_resistance_context") or {}
    zone = context.get("nearest_zone") if isinstance(context, dict) else None
    if not isinstance(zone, dict):
        return None
    try:
        lower, upper = float(zone.get("lower")), float(zone.get("upper"))
        if not (math.isfinite(lower) and math.isfinite(upper) and 0 < lower < upper):
            return None
        strength = max(0.0, min(100.0, float(zone.get("strength_score") or 0.0)))
        touches = max(0.0, min(6.0, float(zone.get("touch_count") or 0.0)))
        pivots = max(0.0, min(6.0, float(zone.get("pivot_count") or 0.0)))
        distance = context.get("distance_atr")
        distance = max(0.0, float(distance)) if distance is not None else 3.0
    except (TypeError, ValueError, OverflowError):
        return None
    evidence = raw.get("zone_reaction_evidence") or {}
    reaction_bonus = 8.0 if evidence.get("rejection_confirmed") or evidence.get("sweep_reclaim_confirmed") else 0.0
    # No higher-timeframe trend bonus or penalty is used by V1.
    return max(0, min(100, round(
        strength * 0.75 + touches * 1.5 + pivots
        + reaction_bonus - min(distance, 6.0) * 4.0
    )))


def _rank_developing_zone_opportunities(
    candidates: list[dict],
    limit: int = 3,
) -> list[dict]:
    """Keep the strongest distinct developing zones; scores are not probabilities."""
    timeframe_priority = {frame: index for index, frame in enumerate(EXECUTION_TIMEFRAMES)}
    ranked: list[dict] = []
    for raw in candidates:
        if raw.get("is_confirmed"):
            continue
        side = str(raw.get("candidate_side") or "").upper()
        state = str(raw.get("setup_state") or "").upper()
        if side not in {"BUY", "SELL"} or state not in {"WATCHING", "DEVELOPING", "FORMING"}:
            continue
        context = raw.get("supply_demand_context") or raw.get("support_resistance_context") or {}
        zone = context.get("nearest_zone") if isinstance(context, dict) else None
        if not isinstance(zone, dict):
            continue
        try:
            lower, upper = float(zone.get("lower")), float(zone.get("upper"))
            if not (math.isfinite(lower) and math.isfinite(upper) and 0 < lower < upper):
                continue
        except (TypeError, ValueError, OverflowError):
            continue
        quality = _zone_candidate_quality_score(raw)
        if quality is None:
            continue
        item = dict(raw)
        item["quality_score"] = quality
        item["zone_bounds"] = {"lower": lower, "upper": upper}
        item["_zone_side"] = side
        ranked.append(item)

    ranked.sort(key=lambda item: (
        -int(item.get("quality_score") or 0),
        timeframe_priority.get(str(item.get("timeframe")), 999),
        str(item.get("signal_time") or ""),
    ))

    selected: list[dict] = []
    for candidate in ranked:
        zone = candidate["zone_bounds"]
        width = zone["upper"] - zone["lower"]
        duplicate = False
        for existing in selected:
            if candidate["_zone_side"] != existing["_zone_side"]:
                continue
            other = existing["zone_bounds"]
            intersection = max(0.0, min(zone["upper"], other["upper"]) - max(zone["lower"], other["lower"]))
            smaller_width = min(width, other["upper"] - other["lower"])
            if smaller_width > 0 and intersection / smaller_width >= 0.65:
                duplicate = True
                break
        if duplicate:
            continue
        selected.append(candidate)
        if len(selected) >= max(1, min(3, int(limit))):
            break
    for candidate in selected:
        candidate.pop("_zone_side", None)
        candidate.pop("zone_bounds", None)
    return selected


def _apply_v1_zone_quality_eligibility(
    results: dict[str, dict],
    candidates: list[dict],
    *,
    capacity_blocked: bool = False,
) -> None:
    """Promote only >80 zone-score candidates with complete, validated risk plans."""
    for candidate in candidates:
        timeframe = str(candidate.get("timeframe") or "")
        market_data = results.get(timeframe)
        if not isinstance(market_data, dict):
            continue
        signal = market_data.get("signal") if isinstance(market_data.get("signal"), dict) else {}
        side = str(candidate.get("candidate_side") or candidate.get("status") or "").upper()
        quality = _zone_candidate_quality_score(candidate)
        candidate["quality_score"] = quality
        candidate["tradeable"] = False
        candidate["eligibility_reason"] = (
            f"Zone quality must be greater than {V1_ZONE_QUALITY_THRESHOLD}."
            if quality is None or quality <= V1_ZONE_QUALITY_THRESHOLD else
            "Waiting for trade-plan validation."
        )
        if side not in {"BUY", "SELL"} or quality is None:
            continue
        if quality <= V1_ZONE_QUALITY_THRESHOLD:
            if str(signal.get("status") or "").upper() in {"BUY", "SELL"}:
                signal.update({
                    "status": "NO SETUP", "side": "NO SETUP",
                    "setup_state": "WATCHING", "candidate_side": side,
                    "entry": None, "stop_loss": None, "take_profits": [],
                    "rr": None, "trade_type": "NO TRADE",
                    "pending_conditions": [f"Zone quality score {quality}/100 does not exceed the required threshold of {V1_ZONE_QUALITY_THRESHOLD}."],
                    "reasons": list(signal.get("reasons") or []) + [
                        f"Zone quality score {quality}/100 does not exceed the required threshold of {V1_ZONE_QUALITY_THRESHOLD}."
                    ],
                })
                market_data["signal"] = signal
            candidate.update({
                "status": "NO SETUP", "setup_state": "WATCHING",
                "candidate_side": side, "is_confirmed": False,
                "eligibility_reason": f"Score {quality} is not above {V1_ZONE_QUALITY_THRESHOLD}.",
            })
            continue
        if capacity_blocked:
            candidate["eligibility_reason"] = "The per-instrument active-setup limit is currently full."
            continue
        if str(market_data.get("candle_status") or market_data.get("status") or "").upper() != "LIVE":
            candidate["eligibility_reason"] = "Fresh completed candles are required."
            continue
        if signal.get("signal_fresh") is not True:
            candidate["eligibility_reason"] = "The completed-candle signal is stale."
            continue

        if str(signal.get("status") or signal.get("side") or "").upper() in {"BUY", "SELL"}:
            signal.update({
                "quality_score": quality,
                "confidence": quality,
                "confidence_label": "Zone quality score; not win probability",
                "tradeable": True,
            })
            candidate.update({
                "status": side, "setup_state": signal.get("setup_state") or "CONFIRMED",
                "candidate_side": side, "is_confirmed": True,
                "tradeable": True, "eligibility_reason": "Score is above 80 and the confirmed trade plan passed validation.",
            })
            market_data["signal"] = signal
            continue

        plan = build_quality_zone_trade_plan(
            market_data.get("candles") or [],
            timeframe,
            side,
            candidate.get("supply_demand_context") or candidate.get("support_resistance_context"),
            market_data.get("spread"),
        )
        if plan.get("status") != "READY":
            reason = str(plan.get("reason") or "The trade plan failed validation.")
            candidate["eligibility_reason"] = reason
            signal["pending_conditions"] = [reason]
            signal["reasons"] = list(signal.get("reasons") or []) + [reason]
            market_data["signal"] = signal
            continue

        signal_time = signal.get("signal_time") or signal.get("last_completed_candle_time")
        entry_style = str(plan.get("entry_style") or "ZONE_TOUCH")
        plan_reason = (
            f"V1 early-zone entry qualified with score {quality}/100 (>80). "
            "The entry is generated from the active zone and completed-candle risk structure; "
            "this score is not a win-probability estimate."
        )
        if entry_style == "ZONE_MIDPOINT_LIMIT":
            plan_reason += " Price is approaching the zone, so the planned entry is its midpoint and waits for price to reach it."
        else:
            plan_reason += " Price is inside the active zone; the plan uses the latest completed close."
        signal.update({
            "status": side,
            "side": side,
            "setup_state": "QUALIFIED_EARLY_ENTRY",
            "candidate_side": None,
            "entry": float(plan["entry"]),
            "stop_loss": float(plan["stop_loss"]),
            "take_profits": [float(value) for value in plan["take_profits"]],
            "rr": [1.0, 2.0, 3.0, 4.0],
            "confidence": quality,
            "quality_score": quality,
            "confidence_label": "Zone quality score; not win probability",
            "tradeable": True,
            "trade_type": "QUALITY-ZONE EARLY ENTRY",
            "entry_style": entry_style,
            "signal_time": signal_time,
            "pending_conditions": [],
            "reasons": list(signal.get("reasons") or []) + [plan_reason],
            "invalidation": (
                f"Invalid if a completed {timeframe} candle closes beyond stop-loss "
                f"{float(plan['stop_loss']):.5f} or invalidates the selected zone."
            ),
            "news_context": None,
            "news_context_status": "NOT_CHECKED",
        })
        candidate.update({
            "status": side,
            "setup_state": "QUALIFIED_EARLY_ENTRY",
            "candidate_side": side,
            "is_confirmed": True,
            "tradeable": True,
            "eligibility_reason": "Score is above 80 and entry, stop-loss and four targets passed validation.",
            "entry": float(plan["entry"]),
            "stop_loss": float(plan["stop_loss"]),
            "take_profits": [float(value) for value in plan["take_profits"]],
            "rr": [1.0, 2.0, 3.0, 4.0],
        })
        market_data["signal"] = signal
        market_data["market_intelligence"] = _market_intelligence(market_data, timeframe)


def _live_quote_age_seconds(market_data: dict, now: datetime | None = None) -> float | None:
    """Return age of the provider tick timestamp; unknown/malformed age stays unavailable."""
    updated_at = market_data.get("updated_at")
    if not isinstance(updated_at, str) or not updated_at.strip():
        return None
    try:
        stamp = datetime.fromisoformat(updated_at.strip().replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        age = (current.astimezone(timezone.utc) - stamp.astimezone(timezone.utc)).total_seconds()
    except (TypeError, ValueError, OverflowError):
        return None
    return age if age >= -5 else None



def _attach_completed_candle_diagnostics(
    market_data: dict,
    timeframe: str,
    *,
    now_ts: float | None = None,
) -> dict:
    """Attach the actual newest completed bar separately from a forming signal."""
    current_time = datetime.now(timezone.utc).timestamp() if now_ts is None else now_ts
    latest_time = None
    latest_age = None
    try:
        bars = completed_candles(
            market_data.get("candles") or [],
            timeframe,
            now_ts=current_time,
        )
        if bars:
            latest_time = int(bars[-1]["time"])
            latest_age = max(
                0.0,
                current_time - candle_close_timestamp(latest_time, timeframe),
            )
    except (MarketUnavailable, TypeError, ValueError, OverflowError):
        pass

    latest_iso = (
        datetime.fromtimestamp(latest_time, timezone.utc).isoformat()
        if latest_time is not None else None
    )
    market_data["last_completed_candle_time"] = latest_iso
    market_data["last_completed_candle_age_seconds"] = (
        round(latest_age, 1) if latest_age is not None else None
    )
    signal = market_data.get("signal")
    if isinstance(signal, dict):
        signal["last_completed_candle_time"] = latest_iso
        signal["last_completed_candle_age_seconds"] = (
            round(latest_age, 1) if latest_age is not None else None
        )
    return market_data


def _require_live_spread(signal: dict, market_data: dict) -> dict:
    """Charts may use candles, but new setups require a recent, timestamped broker tick."""
    quote_age = _live_quote_age_seconds(market_data)
    spread = market_data.get("spread")
    quote_offline = market_data.get("quote_status") == "OFFLINE"
    quote_stale = quote_age is None or quote_age > LIVE_QUOTE_MAX_AGE_SECONDS
    if spread is None or quote_offline or quote_stale:
        if quote_offline or spread is None:
            reason = "Fresh candles are available, but the broker tick/spread is unavailable; chart only, no new trade setup."
            status = market_data.get("quote_status", "UNAVAILABLE")
        elif quote_age is None:
            reason = "Broker quote timestamp is missing or invalid; chart only, no new trade setup."
            status = "STALE"
        else:
            reason = f"Broker quote is stale ({quote_age:.1f}s old; maximum {LIVE_QUOTE_MAX_AGE_SECONDS}s); chart only, no new trade setup."
            status = "STALE"
        signal = no_setup(reason)
        signal["quote_status"] = status
        signal["quote_age_seconds"] = quote_age
    return signal

app = FastAPI(title="GoldSight AI API", version="0.3.0", description="Live market data and explainable rule-based signals. No order execution.")
app.include_router(siftingio_direct_feed_router)
app.include_router(binance_direct_feed_router)

@app.get("/api/v1/providers/exness/diagnostics")
def exness_auth_diagnostics():
    """Perform fresh, read-only Exness signed requests; bypass discovery and instrument caches."""
    account_id = os.getenv("EXN_ACCOUNT_ID", "").strip()
    api_key_present = bool(os.getenv("EXN_API_KEY", "").strip())
    private_key_present = bool(os.getenv("EXN_PRIVATE_KEY", "").strip())
    configured_instrument = os.getenv("EXN_INSTRUMENT_XAUUSD", "XAUUSD").strip()

    result = {
        "provider": "Exness Trader API",
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "credentials_present": {
            "api_key": api_key_present,
            "private_key": private_key_present,
            "account_id": bool(account_id),
        },
        "fresh_access_point_discovery": "NOT_CHECKED",
        "fresh_account_instrument_metadata": "NOT_CHECKED",
        "cache_bypassed": True,
        "xauusd_instrument": configured_instrument,
        "xauusd_available": None,
        "overall": "NOT_CONFIGURED",
        "note": "Fresh signed read-only requests; no orders are placed. Secret values and account details are never returned.",
    }
    if not (api_key_present and private_key_present and account_id.isdigit()):
        result["note"] = "Set all three Exness credentials in the backend environment. Values are not displayed."
        return result

    def classify_error(exc: MarketUnavailable) -> str:
        message = str(exc)
        if "EXN_DISCOVERY_BASE_URL is missing" in message:
            return "GATEWAY_HOST_NOT_CONFIGURED"
        if "provider_code=AUTH_INVALID_API_KEY" in message or "provider_code=1000" in message:
            return "INVALID_API_KEY_OR_KEY_ID"
        if "provider_code=AUTH_INVALID_SIGNATURE" in message or "provider_code=1001" in message:
            return "INVALID_SIGNATURE"
        if "HTTP 403" in message:
            return "PERMISSION_DENIED"
        if "EXN_PRIVATE_KEY format rejected" in message:
            return "PRIVATE_KEY_FORMAT_INVALID"
        return "AUTH_OR_REQUEST_FAILED"

    discovery_path = f"/v1/trading/access-point?account_id={account_id}"
    try:
        gateway = _discovery_gateway()
        discovery = _json_request(gateway, discovery_path)
        access_point = discovery.get("access_point")
        if not isinstance(access_point, str) or not access_point.strip():
            raise MarketUnavailable("Exness host discovery did not return an access_point.")
        if not access_point.startswith(("https://", "http://")):
            access_point = "https://" + access_point
        access_point = access_point.rstrip("/")
        result["fresh_access_point_discovery"] = "PASS"
    except MarketUnavailable as exc:
        result["fresh_access_point_discovery"] = "FAIL"
        result["overall"] = "AUTHENTICATION_FAILED"
        result["error_category"] = classify_error(exc)
        result["error"] = str(exc)[:400]
        return result

    try:
        # Direct signed REST call deliberately avoids _available_instruments' 5-minute cache.
        metadata = _json_request(access_point, f"/v1/configuration/accounts/{account_id}/instruments")
        listed = metadata.get("instruments", [])
        names = {
            item if isinstance(item, str) else item.get("name", item.get("instrument", ""))
            for item in listed if isinstance(item, (str, dict))
        }
        names.discard("")
        result["fresh_account_instrument_metadata"] = "PASS"
        result["xauusd_available"] = configured_instrument in names
        result["overall"] = "PASS" if configured_instrument in names else "AUTHENTICATED_BUT_XAUUSD_UNAVAILABLE"
        if configured_instrument not in names:
            result["note"] = "Fresh authentication passed, but the configured gold instrument is not listed for this account. Set EXN_INSTRUMENT_XAUUSD to the exact account-listed name."
    except MarketUnavailable as exc:
        result["fresh_account_instrument_metadata"] = "FAIL"
        result["overall"] = "AUTHENTICATION_FAILED"
        result["error_category"] = classify_error(exc)
        result["error"] = str(exc)[:400]
    return result


@app.get("/api/v1/admin/database/diagnostics")
def database_connection_diagnostics(
    x_audit_token: str | None = Header(default=None, alias="X-GoldSight-Audit-Token"),
):
    """Run token-gated, read-only DNS/TCP/PostgreSQL checks without returning secrets."""
    configured_token = os.getenv("GOLDSIGHT_AUDIT_TOKEN", "").strip()
    if len(configured_token) < 32:
        raise HTTPException(status_code=503, detail="Database diagnostics are locked. Configure a strong GOLDSIGHT_AUDIT_TOKEN in the backend environment.")
    if not x_audit_token or not hmac.compare_digest(x_audit_token, configured_token):
        raise HTTPException(status_code=403, detail="Database diagnostic authorization failed.")
    return run_database_diagnostics()


@app.get("/api/v1/instruments/audit")
def instrument_market_data_audit(force_new: bool = Query(False)):
    """Return the latest audit by default; force_new=true explicitly starts a fresh audit."""
    from app.instrument_audit import start_or_get_audit
    return start_or_get_audit(force_new=force_new)


@app.get("/api/v1/instruments/audit/{audit_id}")
def instrument_market_data_audit_status(audit_id: str):
    """Return progress and results for a background market-data audit."""
    from app.instrument_audit import get_audit
    result = get_audit(audit_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Audit ID not found; start a new audit.")
    return result


@app.get("/api/v1/instruments/health")
def instrument_health():
    """Aggregate read-only freshness/provider health for every independently tracked instrument."""
    from app.market_data_manager import SYMBOLS, STALE_AFTER_SECONDS
    checked_at = datetime.now(timezone.utc)
    items = []
    for symbol in SYMBOLS:
        quote = get_tracked_quote(symbol)
        status = quote.get("status", "OFFLINE")
        age = quote.get("quote_age_seconds")
        if status == "LIVE" and (age is None or age > LIVE_QUOTE_MAX_AGE_SECONDS):
            status = "STALE"
        items.append({
            "symbol": symbol,
            "status": status,
            "provider": quote.get("provider"),
            "provider_symbol": quote.get("provider_symbol"),
            "price": quote.get("price"),
            "bid": quote.get("bid"),
            "ask": quote.get("ask"),
            "spread": quote.get("spread"),
            "digits": quote.get("digits"),
            "updated_at": quote.get("updated_at"),
            "quote_age_seconds": age,
            "detail": quote.get("detail"),
            "tradable_quote": bool(status == "LIVE" and quote.get("bid") is not None and quote.get("ask") is not None),
        })
    counts = {state: sum(item["status"] == state for item in items) for state in ("LIVE", "STALE", "OFFLINE")}
    return {
        "status": "ok",
        "checked_at": checked_at.isoformat(),
        "live_quote_max_age_seconds": LIVE_QUOTE_MAX_AGE_SECONDS,
        "tracker_stale_after_seconds": STALE_AFTER_SECONDS,
        "summary": counts,
        "instrument_count": len(items),
        "instruments": items,
        "note": "LIVE requires a validated fresh provider tick. Retained cached prices are shown only with their OFFLINE/STALE state and are not tradable quotes.",
    }

# The API is public/read-only, so allow the deployed static frontend even if a
# Render environment variable has not yet been synced from render.yaml.
# CORS_ORIGINS may add explicit origins; credentials are intentionally disabled.
configured_origins = [x.strip() for x in os.getenv("CORS_ORIGINS", "").split(",") if x.strip()]
default_origins = [
    "https://goldsight-ai-web.onrender.com",
    "https://goldsight-web-82yp.onrender.com",
    "https://tradesight-web.onrender.com",
    "https://tradesight-v2.abdulwaheedmuhammed3-996.workers.dev",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    # Capacitor Android WebView origins (native bundled frontend).
    "http://localhost",
    "https://localhost",
    "capacitor://localhost",
]
origins = ["*"] if "*" in configured_origins else list(dict.fromkeys(default_origins + configured_origins))
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)

def _xau_siftingio_is_primary() -> bool:
    """Return whether SiftingIO is explicitly selected for the XAUUSD signal feed."""
    from app.market import _primary_provider
    return _primary_provider("XAUUSD") == "siftingio"


def _restore_xau_stream_candles_if_selected() -> None:
    """Restore provider-specific XAU stream candles only when SiftingIO owns Gold."""
    import logging
    if not _xau_siftingio_is_primary():
        logging.getLogger("goldsight.startup").info(
            "STARTUP_STAGE_SKIPPED stage=xau_candle_restore reason=provider_not_selected"
        )
        return
    restore_xau_stream_candles()


def _start_xau_stream_if_selected() -> None:
    """Avoid a second SiftingIO socket when Gold is routed through OANDA or Exness."""
    import logging
    selected = _xau_siftingio_is_primary()
    set_internal_xau_required(selected)
    if not selected:
        logging.getLogger("goldsight.startup").info(
            "STARTUP_STAGE_SKIPPED stage=siftingio_xau_websocket reason=provider_not_selected"
        )
        return
    start_xau_stream()


@app.on_event("startup")
async def start_setup_history_recorder():
    """Start optional services independently and log each startup stage.

    Market-data APIs must remain available even if a persistence subsystem is
    unavailable. Database-backed features report their own degraded status.
    """
    import logging
    logger = logging.getLogger("goldsight.startup")

    async def run_stage(name, operation, *, threaded=False):
        started = perf_counter()
        try:
            if threaded:
                await asyncio.to_thread(operation)
            else:
                result = operation()
                if asyncio.iscoroutine(result):
                    await result
            logger.info("STARTUP_STAGE_OK stage=%s duration_seconds=%.2f",
                        name, perf_counter() - started)
            return True
        except Exception:
            logger.exception("STARTUP_STAGE_FAILED stage=%s duration_seconds=%.2f",
                             name, perf_counter() - started)
            return False

    logger.info("STARTUP_BEGIN service=GoldSight AI API")
    def initialize_v1_workspace_demo_store():
        from app.demo_trading import initialize_demo_store
        return initialize_demo_store()

    await run_stage("workspace_demo_store", initialize_v1_workspace_demo_store, threaded=True)
    await run_stage("auth_store", initialize_auth_store, threaded=True)
    await run_stage("stock_portfolio_store", initialize_portfolio_store, threaded=True)
    await run_stage("xau_candle_store", initialize_xau_candle_store, threaded=True)
    await run_stage("xau_candle_restore", _restore_xau_stream_candles_if_selected, threaded=True)
    await run_stage("market_data_manager", start_market_data_manager)
    await run_stage("siftingio_xau_websocket", _start_xau_stream_if_selected, threaded=True)
    recorder_enabled = os.getenv("TRADESIGHT_RECORDER_ENABLED", "true").strip().lower() in {"1", "true", "yes", "on"}
    if recorder_enabled:
        await run_stage("setup_recorder", start_recorder)
    else:
        logger.info("STARTUP_STAGE_SKIPPED stage=setup_recorder reason=TRADESIGHT_RECORDER_ENABLED_false")
    await run_stage("news_monitor", start_news_monitor)
    logger.info("STARTUP_COMPLETE service=GoldSight AI API")


@app.on_event("shutdown")
async def stop_setup_history_recorder():
    await asyncio.to_thread(stop_binance_relay)
    await asyncio.to_thread(stop_xau_stream)
    await stop_recorder()
    await stop_market_data_manager()
    await stop_news_monitor()




@app.get("/api/v1/stream/XAUUSD")
def xau_stream_status():
    """Read-only status for the SiftingIO XAUUSD live tick stream."""
    return get_xau_stream_status()


@app.get("/api/v1/stream/XAUUSD/candles")
def xau_stream_candles(
    timeframe: str = Query("15m", pattern="^(5m|15m|30m|1h|4h)$"),
    limit: int = Query(200, ge=1, le=500),
):
    """Read-only OHLC bars aggregated from validated live SiftingIO ticks."""
    payload = get_xau_stream_candles(timeframe, limit)
    payload["persistence"] = xau_candle_store_status()
    return payload


@app.get("/api/v1/stream/XAUUSD/diagnostics")
def xau_stream_candle_diagnostics(
    timeframe: str = Query("5m", pattern="^(5m|15m|30m|1h|4h)$"),
):
    """Compare live WebSocket candles with SiftingIO REST history without changing signal logic."""
    from app.market import TIMEFRAME_SECONDS, XAU_STREAM_CANDLE_MAX_AGE_SECONDS

    checked_at = datetime.now(timezone.utc)
    now_ts = checked_at.timestamp()
    stream_status = get_xau_stream_status()
    stream_payload = get_xau_stream_candles(timeframe, limit=500)
    bars = [
        row for row in stream_payload.get("candles", [])
        if isinstance(row, dict) and row.get("closed") is True
        and isinstance(row.get("time"), (int, float))
    ]
    bars.sort(key=lambda row: int(row["time"]))
    seconds = TIMEFRAME_SECONDS[timeframe]
    latest = bars[-1] if bars else None
    active = stream_payload.get("active_candle")
    latest_age = round(now_ts - int(latest["time"]), 3) if latest else None

    gaps = []
    recent_bars = bars[-100:]
    for previous, current in zip(recent_bars, recent_bars[1:]):
        previous_time = int(previous["time"])
        current_time = int(current["time"])
        missing = max(0, (current_time - previous_time) // seconds - 1)
        if missing:
            gaps.append({
                "after": datetime.fromtimestamp(previous_time, timezone.utc).isoformat(),
                "before": datetime.fromtimestamp(current_time, timezone.utc).isoformat(),
                "missing_intervals": missing,
            })

    rest = None
    rest_error = None
    try:
        rest = siftingio_history_diagnostics(timeframe, limit=240)
    except Exception as exc:
        rest_error = str(exc)[:300]

    rest_latest_at = rest.get("newest_valid_candle_at") if rest else None
    rest_latest_ts = (
        datetime.fromisoformat(rest_latest_at.replace("Z", "+00:00")).timestamp()
        if rest_latest_at else None
    )
    union_latest_ts = max(
        (stamp for stamp in (int(latest["time"]) if latest else None, int(rest_latest_ts) if rest_latest_ts is not None else None) if stamp is not None),
        default=None,
    )

    return {
        "symbol": "XAUUSD",
        "timeframe": timeframe,
        "checked_at": checked_at.isoformat(),
        "server_unix_timestamp": round(now_ts, 3),
        "tick_stream": {
            "status": stream_status.get("status"),
            "connected": stream_status.get("connected"),
            "subscribed": stream_status.get("subscribed"),
            "last_tick_at": stream_status.get("last_tick_at"),
            "last_tick_age_seconds": stream_status.get("last_tick_age_seconds"),
            "ticks_received": stream_status.get("ticks_received"),
            "rejected_ticks": stream_status.get("rejected_ticks"),
            "partial_candles_discarded": stream_status.get("partial_candles_discarded"),
            "recovered_active_candles": stream_status.get("recovered_active_candles"),
            "active_candles_not_signal_eligible": stream_status.get("active_candles_not_signal_eligible"),
            "last_error": stream_status.get("last_error"),
        },
        "feed_telemetry": {
            "connection_count": stream_status.get("connection_count"),
            "last_connected_at": stream_status.get("last_connected_at"),
            "last_disconnected_at": stream_status.get("last_disconnected_at"),
            "last_arrival_gap_seconds": stream_status.get("last_arrival_gap_seconds"),
            "max_arrival_gap_seconds": stream_status.get("max_arrival_gap_seconds"),
            "last_provider_timestamp_gap_seconds": stream_status.get("last_provider_timestamp_gap_seconds"),
            "max_provider_timestamp_gap_seconds": stream_status.get("max_provider_timestamp_gap_seconds"),
            "provider_timestamp_gap_events": stream_status.get("provider_timestamp_gap_events"),
            "validation_rejections_by_reason": stream_status.get("validation_rejections_by_reason"),
        },
        "websocket_candles": {
            "completed_count": len(bars),
            "latest_completed_at": (
                datetime.fromtimestamp(int(latest["time"]), timezone.utc).isoformat()
                if latest else None
            ),
            "latest_completed_age_since_open_seconds": latest_age,
            "maximum_age_since_open_seconds": XAU_STREAM_CANDLE_MAX_AGE_SECONDS[timeframe],
            "latest_completed_tick_count": latest.get("tick_count") if latest else None,
            "latest_completed_source": latest.get("source") if latest else None,
            "active_candle": ({
                "open_time": datetime.fromtimestamp(int(active["time"]), timezone.utc).isoformat(),
                "age_since_open_seconds": round(now_ts - int(active["time"]), 3),
                "tick_count": active.get("tick_count"),
                "closed": active.get("closed"),
                "signal_eligible": active.get("signal_eligible") is True,
                "integrity_status": active.get("integrity_status"),
                "integrity_reason": active.get("integrity_reason"),
                "recovered_after_restart": active.get("recovered_after_restart") is True,
            } if isinstance(active, dict) and isinstance(active.get("time"), (int, float)) else None),
            "gap_count_in_last_100_completed": len(gaps),
            "recent_gaps": gaps[-20:],
            "freshness_gate_passes": bool(
                latest is not None and -30 <= latest_age <= XAU_STREAM_CANDLE_MAX_AGE_SECONDS[timeframe]
            ),
        },
        "rest_history": ({
            "newest_candle_at": rest.get("newest_valid_candle_at"),
            "newest_candle_age_seconds": rest.get("newest_valid_candle_age_seconds"),
            "valid_unique_rows": rest.get("valid_unique_rows"),
            "gap_count": rest.get("gap_count"),
            "history_pages_fetched": rest.get("history_pages_fetched"),
        } if rest else None),
        "rest_history_error": rest_error,
        "selection_diagnostic": {
            "latest_timestamp_after_websocket_rest_union": (
                datetime.fromtimestamp(union_latest_ts, timezone.utc).isoformat()
                if union_latest_ts is not None else None
            ),
            "note": "Union timestamp is diagnostic only; it does not certify the source of the candle selected by signal analysis.",
        },
        "persistence": xau_candle_store_status(),
        "signal_generation": "NOT_RUN",
        "note": "Diagnostics only. Does not alter candles, bypass freshness gates, or generate signals.",
    }


@app.get("/api/v1/market-data/XAUUSD/history-diagnostics")
def xau_history_diagnostics(
    timeframe: str = Query("1h", pattern="^(5m|15m|30m|1h|4h)$"),
    limit: int = Query(240, ge=40, le=1000),
):
    """Read-only inspection of raw SiftingIO historical XAUUSD bars."""
    try:
        return siftingio_history_diagnostics(timeframe, limit)
    except MarketUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception:
        logger.exception("XAU historical-feed diagnostics failed")
        raise HTTPException(status_code=503, detail="XAU historical-feed diagnostics unavailable")


@app.get("/api/v1/stream/XAUUSD/candles/integrity")
def xau_candle_integrity():
    """Read-only integrity audit of persisted XAUUSD candle history."""
    try:
        return audit_persisted_xau_candles()
    except Exception:
        logger.exception("XAU candle integrity audit failed")
        raise HTTPException(status_code=503, detail="XAU candle integrity audit unavailable")


@app.get("/api/v1/push/public-key")
def push_public_key():
    from app.push_notifications import service_status
    return service_status()


@app.post("/api/v1/push/subscribe")
def push_subscribe(
    subscription: dict,
    x_demo_write_token: str | None = Header(default=None, alias="X-Demo-Write-Token"),
    x_tradesight_workspace: str | None = Header(default=None, alias="X-TradeSight-Workspace"),
):
    _user, workspace, _scope = _require_workspace_demo_scope(x_demo_write_token, x_tradesight_workspace)
    from app.push_notifications import save_subscription
    try:
        save_subscription(subscription, workspace_id=workspace["id"])
        from app.push_notifications import retry_pending_setup_notifications
        retried = retry_pending_setup_notifications()
        return {"status": "subscribed", "pending_setup_notifications_retried": retried}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/api/v1/push/test")
def push_test(
    subscription: dict,
    x_demo_write_token: str | None = Header(default=None, alias="X-Demo-Write-Token"),
    x_tradesight_workspace: str | None = Header(default=None, alias="X-TradeSight-Workspace"),
):
    """Send a test notification only to this device in the active workspace."""
    _user, workspace, _scope = _require_workspace_demo_scope(x_demo_write_token, x_tradesight_workspace)
    from app.push_notifications import send_test_notification
    try:
        send_test_notification(subscription, workspace_id=workspace["id"])
        return {"status": "sent", "message": "Test push accepted by the push provider for this device."}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.delete("/api/v1/push/subscribe")
def push_unsubscribe(
    payload: dict,
    x_demo_write_token: str | None = Header(default=None, alias="X-Demo-Write-Token"),
    x_tradesight_workspace: str | None = Header(default=None, alias="X-TradeSight-Workspace"),
):
    _user, workspace, _scope = _require_workspace_demo_scope(x_demo_write_token, x_tradesight_workspace)
    from app.push_notifications import remove_subscription
    endpoint = payload.get("endpoint")
    if not isinstance(endpoint, str):
        raise HTTPException(status_code=400, detail="Subscription endpoint is required.")
    remove_subscription(endpoint, workspace_id=workspace["id"])
    return {"status": "unsubscribed"}


@app.post("/api/v1/push/fcm/register")
def push_fcm_register(
    payload: dict,
    x_demo_write_token: str | None = Header(default=None, alias="X-Demo-Write-Token"),
    x_tradesight_workspace: str | None = Header(default=None, alias="X-TradeSight-Workspace"),
):
    _user, workspace, _scope = _require_workspace_demo_scope(x_demo_write_token, x_tradesight_workspace)
    from app.fcm_notifications import register_device
    try:
        register_device(payload, workspace_id=workspace["id"])
        return {"status": "registered", "message": "Android device token registered."}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/api/v1/push/fcm/test")
def push_fcm_test(
    payload: dict,
    x_demo_write_token: str | None = Header(default=None, alias="X-Demo-Write-Token"),
    x_tradesight_workspace: str | None = Header(default=None, alias="X-TradeSight-Workspace"),
):
    _user, workspace, _scope = _require_workspace_demo_scope(x_demo_write_token, x_tradesight_workspace)
    from app.fcm_notifications import send_test
    try:
        send_test(payload.get("token"), workspace_id=workspace["id"])
        return {"status": "sent", "message": "Firebase accepted the test notification."}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/api/v1/auth/register")
def auth_register(payload: AuthRegisterRequest):
    try:
        initialize_auth_store()
        from app.demo_trading import initialize_demo_store
        initialize_demo_store()
        result = register_user(payload.name, payload.pin)
        from app.demo_trading import demo_workspace_scope, demo_account_exists, create_demo_account, get_demo_account
        with demo_workspace_scope(result["active_workspace_id"]):
            if not demo_account_exists():
                create_demo_account(payload.starting_balance)
            result["account"] = get_demo_account()
        return result
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("TradeSight registration failed.")
        raise HTTPException(status_code=503, detail="Could not create your TradeSight account. Please try again.") from exc


@app.post("/api/v1/auth/login")
def auth_login(payload: AuthRequest):
    try:
        initialize_auth_store()
        result = login_user(payload.name, payload.pin)
        workspaces = result.get("workspaces") or []
        if not workspaces:
            raise HTTPException(status_code=403, detail="This account has no active workspace.")
        result["active_workspace_id"] = workspaces[0]["id"]
        return result
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("TradeSight sign-in failed.")
        raise HTTPException(status_code=503, detail="Could not sign in right now. Please try again.") from exc


@app.get("/api/v1/auth/me")
def auth_me(x_demo_write_token: str | None = Header(default=None, alias="X-Demo-Write-Token")):
    user = _read_authenticated_user(x_demo_write_token)
    workspaces = list_workspaces(user["id"])
    return {"user": user, "workspaces": workspaces}


@app.post("/api/v1/auth/logout")
def auth_logout(x_demo_write_token: str | None = Header(default=None, alias="X-Demo-Write-Token")):
    logout_session(x_demo_write_token)
    return {"status": "ok"}


@app.get("/api/v1/auth/workspaces")
def auth_list_workspaces(x_demo_write_token: str | None = Header(default=None, alias="X-Demo-Write-Token")):
    user = _read_authenticated_user(x_demo_write_token)
    return {"items": list_workspaces(user["id"])}


@app.post("/api/v1/auth/workspaces")
def auth_create_workspace(
    payload: WorkspaceCreateRequest,
    x_demo_write_token: str | None = Header(default=None, alias="X-Demo-Write-Token"),
):
    user = _read_authenticated_user(x_demo_write_token)
    try:
        item = create_workspace(user["id"], payload.name)
        from app.demo_trading import demo_workspace_scope, create_demo_account
        with demo_workspace_scope(item["id"]):
            item["account"] = create_demo_account(payload.starting_balance)
        return item
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Could not create workspace.")
        raise HTTPException(status_code=503, detail="Could not create the workspace trading account.") from exc


@app.patch("/api/v1/auth/workspaces/{workspace_id}")
def auth_update_workspace(
    workspace_id: str,
    payload: WorkspaceUpdateRequest,
    x_demo_write_token: str | None = Header(default=None, alias="X-Demo-Write-Token"),
):
    user = _read_authenticated_user(x_demo_write_token)
    try:
        item = update_workspace(user["id"], workspace_id, payload.model_dump(exclude_unset=True))
        if not item:
            raise HTTPException(status_code=404, detail="Workspace not found.")
        return {
            "id": item["id"], "name": item["name"], "broker": item["broker"],
            "accountType": item["account_type"], "symbols": item["symbols"],
            "createdAt": item["created_at"].isoformat(),
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/v1/auth/workspaces/{workspace_id}")
def auth_delete_workspace(
    workspace_id: str,
    x_demo_write_token: str | None = Header(default=None, alias="X-Demo-Write-Token"),
):
    user = _read_authenticated_user(x_demo_write_token)
    owned = get_workspace(user["id"], workspace_id)
    if not owned:
        raise HTTPException(status_code=404, detail="Workspace not found.")
    if len(list_workspaces(user["id"])) <= 1:
        raise HTTPException(status_code=409, detail="Keep at least one workspace.")
    try:
        from app.demo_trading import delete_demo_workspace_data
        delete_demo_workspace_data(workspace_id)
        if not delete_workspace(user["id"], workspace_id):
            raise HTTPException(status_code=404, detail="Workspace not found.")
        return {"status": "deleted"}
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Workspace deletion failed.")
        raise HTTPException(status_code=503, detail="Could not safely delete this workspace.") from exc


@app.get("/api/v1/notifications")
def notification_history(
    limit: int = Query(50, ge=1, le=100),
    x_demo_write_token: str | None = Header(default=None, alias="X-Demo-Write-Token"),
    x_tradesight_workspace: str | None = Header(default=None, alias="X-TradeSight-Workspace"),
):
    _user, workspace, _scope = _require_workspace_demo_scope(x_demo_write_token, x_tradesight_workspace)
    from app.push_notifications import list_notifications
    if not database_configured():
        raise HTTPException(status_code=503, detail="Notification history requires DATABASE_URL.")
    try:
        items = list_notifications(limit, workspace_id=workspace["id"])
        return {"status": "ok", "count": len(items), "items": items}
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Notification history is unavailable.") from exc




@app.get("/api/v1/demo/sizing-preview")
def demo_sizing_preview_endpoint(
    symbol: str = Query(..., min_length=3, max_length=8),
    side: str = Query(..., pattern="^(BUY|SELL|buy|sell)$"),
    entry: float = Query(..., gt=0),
    stop_loss: float = Query(..., gt=0),
    x_demo_write_token: str | None = Header(default=None, alias="X-Demo-Write-Token"),
    x_tradesight_workspace: str | None = Header(default=None, alias="X-TradeSight-Workspace"),
):
    """Read-only preview of the authenticated workspace's NGN demo sizing."""
    _user, _workspace, scope = _require_workspace_demo_scope(x_demo_write_token, x_tradesight_workspace)
    from app.demo_trading import get_demo_account, demo_sizing_preview
    try:
        with scope:
            account = get_demo_account()
            used_margin = sum(
                float(trade.get("estimated_margin") or 0)
                for trade in account.get("trades", [])
                if trade.get("status") == "OPEN"
            )
            preview = demo_sizing_preview(
                symbol=symbol, side=side, entry=entry, stop_loss=stop_loss,
                balance=float(account["balance"]), used_margin=used_margin,
                risk_pct=float(account.get("risk_per_trade_pct") or 1.0),
            )
            return {
                "status": "ok", "account_currency": account.get("currency", "NGN"),
                "account_balance_ngn": account["balance"], "open_positions": account["open_count"],
                "max_open_positions": account["max_open_trades"],
                "risk_per_trade_pct": account["risk_per_trade_pct"],
                "max_margin_utilization_pct": account["max_margin_utilization_pct"],
                "preview": preview,
                "note": "Read-only estimate; no demo position is opened. Market spread, commission, swap and slippage are not modeled.",
            }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/v1/demo/account")
def demo_account(
    x_demo_write_token: str | None = Header(default=None, alias="X-Demo-Write-Token"),
    x_tradesight_workspace: str | None = Header(default=None, alias="X-TradeSight-Workspace"),
):
    _user, _workspace, scope = _require_workspace_demo_scope(x_demo_write_token, x_tradesight_workspace)
    from app.demo_trading import get_demo_account
    try:
        with scope:
            return get_demo_account()
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Demo account unavailable.") from exc


@app.post("/api/v1/demo/account")
def create_demo_account_endpoint(
    payload: DemoAccountCreateRequest,
    x_demo_write_token: str | None = Header(default=None, alias="X-Demo-Write-Token"),
    x_tradesight_workspace: str | None = Header(default=None, alias="X-TradeSight-Workspace"),
):
    _user, _workspace, scope = _require_workspace_demo_scope(x_demo_write_token, x_tradesight_workspace)
    from app.demo_trading import demo_account_exists, create_demo_account
    try:
        with scope:
            if demo_account_exists():
                raise HTTPException(status_code=409, detail="This workspace already has a trading account.")
            return create_demo_account(payload.starting_balance)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Could not create the workspace trading account.") from exc


@app.get("/api/v1/demo/trades/history")
def demo_trade_history(
    limit: int = Query(200, ge=1, le=200),
    offset: int = Query(0, ge=0),
    x_demo_write_token: str | None = Header(default=None, alias="X-Demo-Write-Token"),
    x_tradesight_workspace: str | None = Header(default=None, alias="X-TradeSight-Workspace"),
):
    _user, _workspace, scope = _require_workspace_demo_scope(x_demo_write_token, x_tradesight_workspace)
    from app.demo_trading import list_demo_trade_history
    try:
        with scope:
            return list_demo_trade_history(limit=limit, offset=offset)
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Demo trade history is unavailable.") from exc


@app.post("/api/v1/demo/trades/{setup_id}/take")
def take_demo_trade(
    setup_id: int,
    x_demo_write_token: str | None = Header(default=None, alias="X-Demo-Write-Token"),
    x_tradesight_workspace: str | None = Header(default=None, alias="X-TradeSight-Workspace"),
):
    _user, _workspace, scope = _require_workspace_demo_scope(x_demo_write_token, x_tradesight_workspace)
    from app.demo_trading import take_demo_setup
    try:
        with scope:
            return take_demo_setup(setup_id)
    except ValueError as exc:
        try:
            from app.demo_trading import update_workspace_setup_execution_by_id, demo_workspace_scope
            reason = str(exc)
            state = "ALREADY_EXECUTED" if "already been taken" in reason.lower() else "REJECTED"
            with demo_workspace_scope(_workspace["id"]):
                update_workspace_setup_execution_by_id(setup_id, state, reason)
        except Exception:
            logger.exception("Could not persist manual demo rejection for setup %s.", setup_id)
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Could not open the selected demo trade.") from exc


@app.post("/api/v1/demo/trades/{trade_id}/exit")
def exit_demo_trade(
    trade_id: int,
    x_demo_write_token: str | None = Header(default=None, alias="X-Demo-Write-Token"),
    x_tradesight_workspace: str | None = Header(default=None, alias="X-TradeSight-Workspace"),
):
    _user, _workspace, scope = _require_workspace_demo_scope(x_demo_write_token, x_tradesight_workspace)
    from app.demo_trading import close_demo_trade
    try:
        with scope:
            return close_demo_trade(trade_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Could not close the selected demo trade.") from exc


@app.post("/api/v1/demo/risk")
def demo_risk(
    risk_pct: float = Query(..., ge=0.25, le=5.0),
    x_demo_write_token: str | None = Header(default=None, alias="X-Demo-Write-Token"),
    x_tradesight_workspace: str | None = Header(default=None, alias="X-TradeSight-Workspace"),
):
    _user, _workspace, scope = _require_workspace_demo_scope(x_demo_write_token, x_tradesight_workspace)
    from app.demo_trading import set_demo_risk
    try:
        with scope:
            return set_demo_risk(risk_pct)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Could not update demo risk.") from exc


@app.post("/api/v1/demo/max-open-trades")
def demo_max_open_trades(
    max_open_trades: int = Query(..., ge=1, le=3),
    x_demo_write_token: str | None = Header(default=None, alias="X-Demo-Write-Token"),
    x_tradesight_workspace: str | None = Header(default=None, alias="X-TradeSight-Workspace"),
):
    _user, _workspace, scope = _require_workspace_demo_scope(x_demo_write_token, x_tradesight_workspace)
    from app.demo_trading import set_demo_max_open_trades
    try:
        with scope:
            return set_demo_max_open_trades(max_open_trades)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Could not update the maximum open trades.") from exc


@app.post("/api/v1/demo/automation")
def demo_automation(
    enabled: bool = Query(...),
    x_demo_write_token: str | None = Header(default=None, alias="X-Demo-Write-Token"),
    x_tradesight_workspace: str | None = Header(default=None, alias="X-TradeSight-Workspace"),
):
    _user, _workspace, scope = _require_workspace_demo_scope(x_demo_write_token, x_tradesight_workspace)
    from app.demo_trading import set_demo_automation
    try:
        with scope:
            return set_demo_automation(enabled)
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Could not update demo Auto Trade.") from exc


@app.post("/api/v1/demo/account/reset")
def reset_workspace_demo_account(
    x_demo_write_token: str | None = Header(default=None, alias="X-Demo-Write-Token"),
    x_tradesight_workspace: str | None = Header(default=None, alias="X-TradeSight-Workspace"),
):
    """Reset the authenticated user's current demo workspace only."""
    _user, _workspace, scope = _require_workspace_demo_scope(x_demo_write_token, x_tradesight_workspace)
    from app.demo_trading import reset_demo_workspace_account
    try:
        with scope:
            return reset_demo_workspace_account()
    except Exception as exc:
        logger.exception("Workspace demo reset failed.")
        raise HTTPException(status_code=503, detail="Could not reset this workspace's demo account.") from exc


@app.post("/api/v1/demo/reset")
def demo_reset(
    x_demo_reset_token: str | None = Header(default=None, alias="X-Demo-Reset-Token"),
    x_demo_write_token: str | None = Header(default=None, alias="X-Demo-Write-Token"),
    x_tradesight_workspace: str | None = Header(default=None, alias="X-TradeSight-Workspace"),
):
    _user, _workspace, scope = _require_workspace_demo_scope(x_demo_write_token, x_tradesight_workspace)
    configured_token = os.getenv("DEMO_RESET_TOKEN", "")
    if len(configured_token) < 24:
        raise HTTPException(status_code=503, detail="Demo reset is locked. Configure a strong DEMO_RESET_TOKEN in the backend environment.")
    if not x_demo_reset_token or not hmac.compare_digest(x_demo_reset_token, configured_token):
        raise HTTPException(status_code=403, detail="Demo reset authorization failed.")
    from app.demo_trading import reset_demo_workspace_account
    try:
        with scope:
            return reset_demo_workspace_account()
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Workspace demo account reset failed.") from exc


@app.get("/api/v1/risk/profile")
def risk_profile():
    """GoldSight demo account and verified Exness XAUUSD sizing defaults."""
    return {
        "account_currency": "NGN",
        "account_balance": 300000,
        "leverage": 200,
        "default_risk_pct": 1,
        "maximum_risk_pct": 5,
        "max_open_demo_trades": 3,
        "symbols": {
            "XAUUSD": {
                "contract_size": 100, "minimum_volume": 0.01, "volume_step": 0.01, "maximum_volume": 1000,
                "digits": 2, "profit_currency": "USD", "margin_currency": "XAU",
                "margin_per_lot_usd_reference": 398.52,
                "margin_reference_side_values": {"buy": 398.52, "sell": 398.48},
                "margin_reference_is_indicative": True, "calculation_mode": "Forex"
            },
            "BTCUSD": {
                "contract_size": 1, "minimum_volume": 0.01, "volume_step": 0.01, "maximum_volume": 1000,
                "digits": 2, "profit_currency": "USD", "margin_currency": "BTC",
                "margin_per_lot_usd_reference": 234.54,
                "margin_reference_side_values": {"buy": 234.54, "sell": 234.36},
                "margin_reference_is_indicative": True, "calculation_mode": "Forex no leverage",
                "demo_execution_note": "Requires Exness BTCUSD quote feed; Binance BTCUSDT is analysis-only."
            },
            "EURUSD": {
                "contract_size": 100000, "minimum_volume": 0.01, "volume_step": 0.01, "maximum_volume": 1000,
                "digits": 5, "profit_currency": "USD", "margin_currency": "EUR",
                "calculation_mode": "Forex", "margin_uses_account_leverage": True
            },
            "GBPUSD": {
                "contract_size": 100000, "minimum_volume": 0.01, "volume_step": 0.01, "maximum_volume": 1000,
                "digits": 5, "profit_currency": "USD", "margin_currency": "GBP",
                "calculation_mode": "Forex", "margin_uses_account_leverage": True
            },
            "EURGBP": {
                "contract_size": 100000, "minimum_volume": 0.01, "volume_step": 0.01, "maximum_volume": 1000,
                "digits": 5, "profit_currency": "GBP", "margin_currency": "EUR",
                "calculation_mode": "Forex", "margin_uses_account_leverage": True
            }
        },
        "fx_conversion": "Demo sizing prefers configured broker USD-to-NGN conversion; if unavailable it uses a clearly labelled public reference estimate, never an execution or remittance quote."
    }


@app.post("/api/v1/risk/position-size")
def risk_position_size(payload: dict):
    """Calculate broker-configurable CFD volume; does not submit an order."""
    try:
        result = calculate_position_size(
            symbol=str(payload.get("symbol", "")),
            side=str(payload.get("side", "")),
            # Preserve JSON types until the calculator validates them. In Python,
            # bool is a subclass of int, and float(True) would bypass its guard.
            balance=payload.get("balance"),
            risk_pct=payload.get("risk_pct", 1),
            entry=payload.get("entry"),
            stop_loss=payload.get("stop_loss"),
            leverage=payload.get("leverage", 200),
            contract_size=payload.get("contract_size"),
            quote_to_account_rate=payload.get("quote_to_account_rate"),
            volume_step=payload.get("volume_step", 0.01),
            min_volume=payload.get("min_volume", 0.01),
            max_volume=payload.get("max_volume", 1000),
            margin_per_lot_quote=payload.get("margin_per_lot_quote"),
        )
        return result
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc



@app.get("/api/v1/currencies/{base_currency}")
def currency_rates(base_currency: str):
    """Latest reference FX rates for all currencies supported by the provider."""
    try:
        return get_currency_rates(base_currency)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

@app.get("/api/v1/setups/recorder-status")
def setup_recorder_status():
    return recorder_status()


@app.get("/api/v1/setups/history")
def setup_history(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    x_demo_write_token: str | None = Header(default=None, alias="X-Demo-Write-Token"),
    x_tradesight_workspace: str | None = Header(default=None, alias="X-TradeSight-Workspace"),
):
    _user, _workspace, scope = _require_workspace_demo_scope(x_demo_write_token, x_tradesight_workspace)
    if not database_configured():
        raise HTTPException(status_code=503, detail="Persistent setup history is not configured. Set DATABASE_URL to a persistent PostgreSQL database.")
    try:
        with scope:
            items = list_setups(limit, offset)
            from app.demo_trading import list_workspace_setup_execution
            states = list_workspace_setup_execution([
                int(item["id"]) for item in items if item.get("id") is not None
            ])
            for item in items:
                # Signal/outcome fields are global market facts. Execution state is
                # private to this workspace and must never leak from another account.
                item["demo_execution_status"] = states.get(int(item["id"]), {}).get(
                    "demo_execution_status", "NOT_EVALUATED"
                ) if item.get("id") is not None else "NOT_EVALUATED"
                item["demo_execution_reason"] = states.get(int(item["id"]), {}).get(
                    "demo_execution_reason"
                ) if item.get("id") is not None else None
                item["demo_execution_updated_at"] = states.get(int(item["id"]), {}).get(
                    "demo_execution_updated_at"
                ) if item.get("id") is not None else None
        return {"status": "ok", "count": len(items), "items": items, "limit": limit, "offset": offset}
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Setup history database is unavailable.") from exc

@app.post("/api/v1/admin/setup-history/import-local")
def import_local_setup_history(
    payload: dict = Body(...),
    x_audit_token: str | None = Header(default=None, alias="X-GoldSight-Audit-Token"),
):
    """Merge a bounded, authenticated local snapshot into shared setup history."""
    configured_token = os.getenv("GOLDSIGHT_AUDIT_TOKEN", "").strip()
    if len(configured_token) < 32:
        raise HTTPException(status_code=503, detail="History backup is locked. Configure a strong GOLDSIGHT_AUDIT_TOKEN in the backend environment.")
    if not x_audit_token or not hmac.compare_digest(x_audit_token, configured_token):
        raise HTTPException(status_code=403, detail="History backup authorization failed.")
    if not database_configured():
        raise HTTPException(status_code=503, detail="Persistent setup history is not configured. Set DATABASE_URL to a persistent PostgreSQL database.")
    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list) or len(items) > 2000:
        raise HTTPException(status_code=422, detail="Provide an items array containing no more than 2,000 local setup records.")
    try:
        return {"status": "ok", **import_local_setups(items)}
    except Exception as exc:
        # Never return database connection details or submitted local record data.
        raise HTTPException(status_code=503, detail="Could not back up local setup history. Check the shared database connection.") from exc


@app.post("/api/v1/admin/setup-audit/exness-candles")
def export_exness_setup_audit_candles(
    payload: dict = Body(...),
    x_audit_token: str | None = Header(default=None, alias="X-GoldSight-Audit-Token"),
):
    """Export broker-origin candles for offline replay; read-only and token-gated."""
    configured_token = os.getenv("GOLDSIGHT_AUDIT_TOKEN", "").strip()
    if len(configured_token) < 32:
        raise HTTPException(status_code=503, detail="Audit export is locked. Configure a strong GOLDSIGHT_AUDIT_TOKEN in the backend environment.")
    if not x_audit_token or not hmac.compare_digest(x_audit_token, configured_token):
        raise HTTPException(status_code=403, detail="Audit export authorization failed.")
    from app.setup_audit_export import build_exness_candle_archive
    try:
        archive = build_exness_candle_archive(payload)
        return StreamingResponse(
            iter([archive]),
            media_type="application/zip",
            headers={"Content-Disposition": 'attachment; filename="exness_setup_audit_candles.zip"',
                     "Cache-Control": "no-store"},
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        # Avoid leaking provider auth material or server configuration to clients.
        raise HTTPException(status_code=503, detail="Exness audit candle export failed. Check backend provider configuration.") from exc


@app.get("/api/v1/setups/performance")
def setup_performance(
    limit: int = Query(200, ge=1, le=200),
    x_demo_write_token: str | None = Header(default=None, alias="X-Demo-Write-Token"),
    x_tradesight_workspace: str | None = Header(default=None, alias="X-TradeSight-Workspace"),
):
    """Summarize shared market outcomes for the authenticated workspace."""
    _user, _workspace, scope = _require_workspace_demo_scope(x_demo_write_token, x_tradesight_workspace)
    if not database_configured():
        raise HTTPException(status_code=503, detail="Persistent setup history is not configured. Set DATABASE_URL to a persistent PostgreSQL database.")
    try:
        with scope:
            items = list_setups(limit)
        summary = summarize_setup_performance(items)
        return {
            "status": "ok",
            "records_scanned": len(items),
            "scope": "Most recent saved market setups; outcome records are shared market facts, bounded by limit.",
            **summary,
        }
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Setup performance database is unavailable.") from exc



@app.get("/api/v1/nigeria/economy")
def nigeria_economy():
    """Annual Nigeria macro trends and indicative NGN/USD reference rate."""
    return get_nigeria_economy()


@app.get("/api/v1/stocks/intelligence")
def stock_intelligence(country: str = Query("NG", pattern="^(NG|US|GB|CA|ZA|IN|DE|AU)$"), refresh: bool = False):
    """Multi-country signals-only equity research; never places orders."""
    try:
        return get_stock_intelligence(country=country, refresh=refresh)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/v1/stocks/fundamentals")
def stock_fundamentals(country: str = Query("US", pattern="^(US|GB|CA|ZA|IN|DE|AU)$"), refresh: bool = False):
    """Company fundamentals and dividend events; separate from fast technical stock rows."""
    try:
        return get_stock_fundamentals(country=country, refresh=refresh)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/v1/stocks/portfolio")
def stocks_portfolio(country: str = Query("NG", pattern="^(NG|US|GB|CA|ZA|IN|DE|AU)$"),
                     x_portfolio_key: str = Header(..., alias="X-Portfolio-Key", min_length=32)):
    try:
        return get_portfolio(x_portfolio_key,country)
    except (ValueError,RuntimeError) as exc:
        raise HTTPException(status_code=503 if isinstance(exc,RuntimeError) else 422,detail=str(exc)) from exc

@app.post("/api/v1/stocks/portfolio/deposit")
def stocks_portfolio_deposit(payload: dict = Body(...),
                             x_portfolio_key: str = Header(..., alias="X-Portfolio-Key", min_length=32)):
    try:
        return stock_wallet_deposit(x_portfolio_key,payload.get("country","NG"),payload.get("amount"),payload.get("note"))
    except (ValueError,TypeError) as exc:
        raise HTTPException(status_code=422,detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503,detail=str(exc)) from exc

@app.post("/api/v1/stocks/portfolio/trade")
def stocks_portfolio_trade(payload: dict = Body(...),
                           x_portfolio_key: str = Header(..., alias="X-Portfolio-Key", min_length=32)):
    try:
        return stock_portfolio_trade(x_portfolio_key,payload.get("country","NG"),payload.get("ticker"),payload.get("company"),payload.get("side"),payload.get("quantity"),payload.get("price"),payload.get("fees",0),payload.get("note"),payload.get("stop_loss"))
    except (ValueError,TypeError) as exc:
        raise HTTPException(status_code=422,detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503,detail=str(exc)) from exc

@app.get("/api/v1/ngx/intelligence")
def ngx_intelligence(refresh: bool = False):
    """Read-only NGX watchlist and conservative research scores; no order execution."""
    return get_ngx_intelligence(force=refresh)


@app.get("/api/v1/fundamentals/news")
def fundamental_news(
    limit: int = Query(30, ge=1, le=100),
    all_headlines: bool = Query(False, alias="all"),
    refresh: bool = False,
):
    """Curated RSS headlines from the trailing 24 hours; supports all retained items."""
    return get_fundamental_news_fast(limit=None if all_headlines else limit, force_refresh=refresh)




class NewsTranslationRequest(BaseModel):
    title: str = Field(min_length=1, max_length=700)
    summary: str = Field(default="", max_length=700)
    source_language: str = Field(default="autodetect", max_length=12)


@app.post("/api/v1/fundamentals/news/translate")
def translate_fundamental_news(request: NewsTranslationRequest):
    """Translate a headline and short summary on demand; original publisher link remains client-side."""
    try:
        return {"status": "translated", **translate_news(request.title, request.summary, request.source_language)}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/v1/opportunities/news")
def opportunity_news(limit: int = Query(60, ge=1, le=150), refresh: bool = False):
    """Curated technology, web-development and remote-career headlines."""
    return get_opportunity_news(limit=limit, force_refresh=refresh)

@app.get("/api/v1/opportunities/news/stream")
async def opportunity_news_stream():
    """Server-sent events: push feed snapshots whenever the background scan changes."""
    async def events():
        last_item_ids = None
        try:
            while True:
                snapshot = await asyncio.to_thread(get_opportunity_news, 150, False)
                item_ids = tuple(item.get("id") for item in snapshot.get("items", []))
                if item_ids != last_item_ids:
                    last_item_ids = item_ids
                    yield "event: news\\ndata: " + json.dumps(snapshot, separators=(",", ":")) + "\\n\\n"
                else:
                    yield ": keep-alive\\n\\n"
                await asyncio.sleep(3)
        except asyncio.CancelledError:
            return
    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control":"no-cache", "X-Accel-Buffering":"no"})


@app.get("/")
def root():
    return {"name": "GoldSight AI API", "docs": "/docs", "status": "ready"}


@app.get("/api/v1/provider/status")
def provider_status():
    """Report global credentials and per-instrument data-source roles without exposing secrets."""
    from app.market import _primary_provider

    provider = os.getenv("MARKET_DATA_PROVIDER", "exness").strip().lower()
    if provider == "exness":
        required = ("EXN_API_KEY", "EXN_PRIVATE_KEY", "EXN_ACCOUNT_ID")
        label = "Exness Trader API"
    elif provider == "oanda":
        required = ("OANDA_API_TOKEN", "OANDA_ACCOUNT_ID")
        label = "OANDA v20 API"
    else:
        required = ()
        label = provider

    missing = [name for name in required if not os.getenv(name, "").strip()]
    symbols = {}
    for symbol in ("XAUUSD", "BTCUSD", "EURUSD", "GBPUSD", "EURGBP", "USDNGN"):
        selected = _primary_provider(symbol)
        if selected == "binance":
            symbols[symbol] = {"provider": "Binance public spot API", "data_type": "SPOT", "role": "ANALYSIS_ONLY", "configured": True}
        elif selected == "exness":
            symbols[symbol] = {"provider": "Exness Trader API", "data_type": "CFD", "role": "BROKER_FEED", "configured": bool(os.getenv("EXN_API_KEY", "").strip() and os.getenv("EXN_PRIVATE_KEY", "").strip() and os.getenv("EXN_ACCOUNT_ID", "").strip())}
        elif selected == "oanda":
            symbols[symbol] = {
                "provider": "OANDA v20 API",
                "data_type": "METALS_CFD" if symbol == "XAUUSD" else "FX_PRICING",
                "role": "MARKET_DATA",
                "configured": bool(os.getenv("OANDA_API_TOKEN", "").strip() and os.getenv("OANDA_ACCOUNT_ID", "").strip()),
            }
        elif selected == "siftingio":
            symbols[symbol] = {
                "provider": "SiftingIO WebSocket",
                "data_type": "METALS_TICK",
                "role": "MARKET_DATA",
                "configured": bool(os.getenv("SIFTING_API_KEY", "").strip()),
            }
        elif selected == "biquote":
            symbols[symbol] = {
                "provider": "BiQuote REST / SignalR",
                "data_type": "MARKET_REFERENCE",
                "role": "MARKET_DATA",
                "configured": symbol in {"XAUUSD", "USDNGN"},
                "note": "Independent reference feed; not the user's broker execution quote.",
            }
        else:
            symbols[symbol] = {"provider": selected, "data_type": "UNKNOWN", "role": "UNVERIFIED", "configured": False}

    return {
        "provider": label, "configured": not missing and provider in {"exness", "oanda"},
        "credentials_present": {name: bool(os.getenv(name, "").strip()) for name in required},
        "missing_variables": missing, "symbols": symbols,
        "BTCUSD_demo": {"provider": "Exness Trader API", "data_type": "CFD", "enabled": symbols["BTCUSD"]["provider"] == "Exness Trader API" and symbols["BTCUSD"]["configured"], "note": "Binance BTCUSDT spot is analysis-only; demo trading requires a configured Exness BTCUSD CFD feed."},
        "note": "Credential presence is not proof of authentication or instrument access. Per-symbol sources are reported separately from the global provider setting."
    }


@app.get("/api/v1/provider/verify")
def verify_exness_provider():
    """Read-only verification from cached independent quote trackers; opens no broker sockets."""
    provider = os.getenv("MARKET_DATA_PROVIDER", "exness").strip().lower()
    if provider != "exness":
        return JSONResponse(status_code=409, content={
            "provider": provider, "verified": False,
            "message": "Set MARKET_DATA_PROVIDER=exness to run this verification."
        })
    from app.market_data_manager import SYMBOLS, get_tracked_quote
    from datetime import datetime, timezone

    symbols = ["XAUUSD", "BTCUSD", "EURUSD", "GBPUSD", "USDJPY", "USDCAD", "AUDUSD", "NZDUSD", "EURGBP", "GBPJPY"]
    results = {}
    weekend = datetime.now(timezone.utc).weekday() >= 5
    for symbol in symbols:
        quote = get_tracked_quote(symbol)
        status = quote.get("status", "OFFLINE")
        detail = quote.get("detail")
        if weekend and symbol != "BTCUSD" and status != "LIVE":
            status = "MARKET_CLOSED"
            detail = "Forex/metal market is closed for the weekend; retry during market hours."
        results[symbol] = {
            "status": status,
            "provider": quote.get("provider") or "Exness Trader API",
            "provider_symbol": quote.get("provider_symbol"),
            "updated_at": quote.get("updated_at"),
            "price": quote.get("price"),
            "quote_age_seconds": quote.get("quote_age_seconds"),
            "error": detail,
        }
    live_count = sum(1 for result in results.values() if result["status"] == "LIVE")
    return {
        "provider": "Exness Trader API", "verified": live_count == len(symbols),
        "live_count": live_count, "instrument_count": len(symbols), "results": results,
        "note": "Read-only verification from cached quote trackers. This endpoint opens no WebSocket connections, helping avoid extra Exness/Cloudflare handshakes. MARKET_CLOSED is expected on weekends; tracker states reflect actual quote availability."
    }

@app.get("/api/v1/health/storage")
def storage_health():
    """Verify persistent history storage without exposing private rows."""
    if not database_configured():
        raise HTTPException(status_code=503, detail="Persistent storage is not initialized.")
    try:
        # Read at most one row only to verify a real PostgreSQL query succeeds.
        list_setups(1)
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Persistent storage health check failed.") from exc
    return {"status": "ok", "storage": "available"}


@app.get("/api/v1/health")
async def health():
    from app.market import _primary_provider
    btc_provider = _primary_provider("BTCUSD")
    return {
        "status": "ok", "service": "goldsight-api",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "provider_mode": os.getenv("MARKET_DATA_PROVIDER", "exness"),
        "providers": {
            "XAUUSD": _primary_provider("XAUUSD"),
            "XAUUSD_spot_reference": "XAUS indicative spot endpoint; separate from signal candles",
            "BTCUSD": {"provider": btc_provider, "data_type": "SPOT" if btc_provider == "binance" else "CFD", "demo_execution": "Exness CFD only; Binance spot is analysis-only"},
            "EURUSD": _primary_provider("EURUSD"),
            "GBPUSD": _primary_provider("GBPUSD"),
            "EURGBP": _primary_provider("EURGBP"),
        },
    }

@app.get("/api/v1/spot/XAUUSD")
def gold_spot_reference():
    """Indicative spot reference only; intentionally not a signal/candle endpoint."""
    from app.spot_data import fetch_xaus_spot
    try:
        return fetch_xaus_spot()
    except MarketUnavailable as exc:
        return JSONResponse(
            status_code=503,
            content={
                "symbol": "XAUUSD",
                "provider": "XAUS indicative gold spot API",
                "status": "OFFLINE",
                "price": None,
                "bid": None,
                "ask": None,
                "spread": None,
                "tradable_quote": False,
                "candles_available": False,
                "detail": str(exc),
            },
        )

def fetch_timeframe_market(symbol: str, timeframe: str, limit: int = 240):
    """Fetch provider bars or aggregate aligned 45m candles from 15m bars."""
    if timeframe != "45m":
        return fetch_market(symbol, timeframe, limit=limit)
    base = fetch_market(symbol, "15m", limit=min(1000, limit * 3 + 3))
    candles = aggregate_15m_to_45m(base.get("candles", []), limit=limit)
    if len(candles) < 45:
        raise MarketUnavailable(
            f"Only {len(candles)} complete 45m candles could be built from 15m data; at least 45 are required."
        )
    base["candles"] = candles
    base["timeframe"] = "45m"
    base["provider_timeframe"] = "15m candles aggregated into aligned 45m candles"
    return base


@app.get("/api/v1/backtest/{symbol}/cost-sensitivity")
def backtest_cost_sensitivity(
    symbol: str,
    timeframe: str = Query("15m", pattern="^(5m|15m|45m|1h|4h)$"),
    target_r: float = Query(2.0, ge=1.0, le=3.0),
    max_hold_bars: int = Query(24, ge=1, le=100),
    candles_limit: int = Query(1000, ge=45, le=1000),
    commission_r: float = Query(0.0, ge=0.0),
    slippage_price: float = Query(0.0, ge=0.0),
):
    """Compare backtest outcomes under progressively harsher transaction costs."""
    normalized = symbol.upper()
    if normalized not in {"XAUUSD", "BTCUSD", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "NZDUSD", "USDNGN", "EURGBP"}:
        raise HTTPException(status_code=404, detail="Unsupported market symbol.")
    try:
        data = fetch_timeframe_market(normalized, timeframe, limit=candles_limit)
        higher_tf = {"5m": "15m", "15m": "1h", "45m": "1h", "1h": "4h"}.get(timeframe)
        higher_candles = fetch_market(normalized, higher_tf, limit=candles_limit).get("candles", []) if higher_tf else None
        return run_cost_sensitivity(
            symbol=normalized,
            timeframe=timeframe,
            candles=data.get("candles", [])[-candles_limit:],
            spread=data.get("spread"),
            higher_candles=higher_candles,
            target_r=target_r,
            max_hold_bars=max_hold_bars,
            commission_r=commission_r,
            slippage_price=slippage_price,
        )
    except MarketUnavailable as exc:
        raise HTTPException(status_code=503, detail=f"Historical market data unavailable: {exc}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc




@app.get("/api/v1/backtest/{symbol}/regime-analysis")
def backtest_regime_analysis(
    symbol: str,
    timeframe: str = Query("15m", pattern="^(5m|15m|45m|1h|4h)$"),
    target_r: int = Query(2, ge=1, le=3),
    max_hold_bars: int = Query(24, ge=1, le=100),
    candles_limit: int = Query(1000, ge=45, le=1000),
    commission_r: float = Query(0.0, ge=0.0),
    slippage_price: float = Query(0.0, ge=0.0),
):
    """Compare historical backtest slices in trending, ranging and high-volatility regimes."""
    normalized = symbol.upper()
    if normalized not in {"XAUUSD", "BTCUSD", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "NZDUSD", "USDNGN", "EURGBP"}:
        raise HTTPException(status_code=404, detail="Unsupported market symbol.")
    try:
        data = fetch_timeframe_market(normalized, timeframe, limit=candles_limit)
        higher_tf = {"5m": "15m", "15m": "1h", "45m": "1h", "1h": "4h"}.get(timeframe)
        higher_candles = fetch_market(normalized, higher_tf, limit=candles_limit).get("candles", []) if higher_tf else None
        return run_regime_analysis(
            candles=data.get("candles", [])[-candles_limit:], symbol=normalized,
            timeframe=timeframe, spread=data.get("spread"), higher_candles=higher_candles,
            target_r=target_r, max_hold_bars=max_hold_bars,
            commission_r=commission_r, slippage_price=slippage_price,
        )
    except MarketUnavailable as exc:
        raise HTTPException(status_code=503, detail=f"Historical market data unavailable: {exc}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/v1/backtest/{symbol}")
def backtest(
    symbol: str,
    timeframe: str = Query("15m", pattern="^(5m|15m|45m|1h|4h)$"),
    target_r: int = Query(2, ge=1, le=3),
    max_hold_bars: int = Query(24, ge=1, le=100),
    candles_limit: int = Query(1000, ge=45, le=1000),
    commission_r: float = Query(0.0, ge=0.0, description="Estimated round-trip commission expressed in R."),
    slippage_price: float = Query(0.0, ge=0.0, description="Estimated adverse slippage per side in the instrument's price units."),
):
    """Run a walk-forward backtest; costs are configurable estimates, not broker historical fills."""
    symbol = symbol.upper()
    if symbol not in {"XAUUSD", "BTCUSD", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "NZDUSD", "USDNGN", "EURGBP"}:
        raise HTTPException(status_code=404, detail="Supported symbols: XAUUSD, BTCUSD, EURUSD, GBPUSD, USDJPY, AUDUSD, USDCAD, USDCHF, NZDUSD and EURGBP.")
    try:
        data = fetch_timeframe_market(symbol, timeframe, limit=candles_limit)
        higher_map = {"5m": "15m", "15m": "1h", "45m": "1h", "1h": "4h"}
        higher_tf = higher_map.get(timeframe)
        higher_candles = None
        if higher_tf:
            higher_data = fetch_market(symbol, higher_tf, limit=candles_limit)
            higher_candles = higher_data.get("candles", [])
        return run_backtest(
            data.get("candles", []), symbol, timeframe, data.get("spread"),
            higher_candles=higher_candles, target_r=target_r, max_hold_bars=max_hold_bars,
            commission_r=commission_r, slippage_price=slippage_price,
        )
    except MarketUnavailable as exc:
        raise HTTPException(status_code=503, detail=f"Backtest data unavailable: {exc}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/v1/backtest/{symbol}/validation")
def backtest_validation(
    symbol: str,
    timeframe: str = Query("15m", pattern="^(5m|15m|45m|1h|4h)$"),
    target_r: int = Query(2, ge=1, le=3),
    max_hold_bars: int = Query(24, ge=1, le=100),
    candles_limit: int = Query(1000, ge=45, le=1000),
    commission_r: float = Query(0.0, ge=0.0, description="Estimated round-trip commission expressed in R."),
    slippage_price: float = Query(0.0, ge=0.0, description="Estimated adverse slippage per side in instrument price units."),
    train_fraction: float = Query(0.70, ge=0.50, le=0.85, description="Chronological in-sample fraction; remaining candles are held out."),
):
    """Evaluate a strategy on a chronological holdout segment without optimizing on OOS data."""
    symbol = symbol.upper()
    if symbol not in SYMBOLS:
        supported_symbols = ", ".join(SYMBOLS)
        raise HTTPException(status_code=404, detail=f"Supported symbols: {supported_symbols}.")
    try:
        data = fetch_timeframe_market(symbol, timeframe, limit=candles_limit)
        higher_map = {"5m": "15m", "15m": "1h", "45m": "1h", "1h": "4h"}
        higher_tf = higher_map.get(timeframe)
        higher_candles = None
        if higher_tf:
            higher_data = fetch_market(symbol, higher_tf, limit=candles_limit)
            higher_candles = higher_data.get("candles", [])
        return run_walk_forward_validation(
            data.get("candles", []), symbol, timeframe, data.get("spread"),
            higher_candles=higher_candles, target_r=target_r,
            max_hold_bars=max_hold_bars, commission_r=commission_r,
            slippage_price=slippage_price, train_fraction=train_fraction,
        )
    except MarketUnavailable as exc:
        raise HTTPException(status_code=503, detail=f"Validation data unavailable: {exc}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/v1/backtest/{symbol}/rolling-validation")
def rolling_backtest_validation(
    symbol: str,
    timeframe: str = Query("15m", pattern="^(5m|15m|45m|1h|4h)$"),
    target_r: int = Query(2, ge=1, le=3),
    max_hold_bars: int = Query(24, ge=1, le=100),
    candles_limit: int = Query(1000, ge=300, le=1000),
    folds: int = Query(3, ge=2, le=5),
    commission_r: float = Query(0.0, ge=0.0, description="Estimated round-trip commission expressed in R."),
    slippage_price: float = Query(0.0, ge=0.0, description="Estimated adverse slippage per side in instrument price units."),
    train_fraction: float = Query(0.60, ge=0.50, le=0.85, description="Initial chronological training fraction; later folds expand training."),
):
    """Evaluate sequential out-of-sample folds with an expanding training window."""
    symbol = symbol.upper()
    if symbol not in {"XAUUSD", "BTCUSD", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "NZDUSD", "USDNGN", "EURGBP"}:
        raise HTTPException(status_code=404, detail="Supported symbols: XAUUSD, BTCUSD, EURUSD, GBPUSD and EURGBP.")
    try:
        data = fetch_timeframe_market(symbol, timeframe, limit=candles_limit)
        higher_map = {"5m": "15m", "15m": "1h", "45m": "1h", "1h": "4h"}
        higher_tf = higher_map.get(timeframe)
        higher_candles = None
        if higher_tf:
            higher_data = fetch_market(symbol, higher_tf, limit=candles_limit)
            higher_candles = higher_data.get("candles", [])
        return run_rolling_walk_forward_folds(
            data.get("candles", []), symbol, timeframe, data.get("spread"),
            higher_candles=higher_candles, target_r=target_r,
            max_hold_bars=max_hold_bars, commission_r=commission_r,
            slippage_price=slippage_price, train_fraction=train_fraction,
            folds=folds,
        )
    except MarketUnavailable as exc:
        raise HTTPException(status_code=503, detail=f"Rolling validation data unavailable: {exc}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/v1/strategy-comparison/XAUUSD")
def compare_gold_strategies(
    history_months: int = Query(12, ge=3, le=24),
    target_r: int = Query(2, ge=1, le=3),
    max_hold_hours: int = Query(24, ge=4, le=168),
):
    """Compare 4H-only with 4H direction + 1H confirmation + 15M execution on one shared Exness history window."""
    if os.getenv("MARKET_DATA_PROVIDER", "exness").strip().lower() != "exness":
        raise HTTPException(status_code=400, detail="Strategy comparison currently requires MARKET_DATA_PROVIDER=exness.")
    end_ts = int(datetime.now(timezone.utc).timestamp())
    start_ts = int((datetime.now(timezone.utc) - timedelta(days=round(30.4375 * history_months))).timestamp())
    try:
        # Fetch every timeframe over the exact same UTC date window.
        candles_4h = exness_historical_candles("XAUUSD", "4h", start_ts, end_ts)
        candles_1h = exness_historical_candles("XAUUSD", "1h", start_ts, end_ts)
        candles_15m = exness_historical_candles("XAUUSD", "15m", start_ts, end_ts)
        if min(len(candles_4h), len(candles_1h), len(candles_15m)) < 45:
            raise MarketUnavailable("Insufficient shared historical candles. At least 45 candles per timeframe are required.")
        # Current spread is only a rough proxy; never present it as historical execution cost.
        current_spread = None
        spread_note = "No historical spread series is available; reported net R equals gross R and excludes spread, slippage, commission and financing."
        try:
            quote = fetch_market("XAUUSD", "15m", limit=45)
            current_spread = quote.get("spread")
            if current_spread is not None:
                spread_note = "Current observed spread is applied as a rough proxy to every historical trade; actual historical spreads, slippage, commission and financing are not modeled."
        except MarketUnavailable:
            pass
        hold_4h = max(1, round(max_hold_hours / 4))
        hold_15m = max(1, round(max_hold_hours * 4))
        baseline = run_backtest(
            candles_4h, "XAUUSD", "4h", current_spread,
            target_r=target_r, max_hold_bars=hold_4h,
        )
        hybrid = run_backtest(
            candles_15m, "XAUUSD", "15m", current_spread,
            higher_candles=candles_1h, trend_filter_candles=candles_4h,
            target_r=target_r, max_hold_bars=hold_15m,
        )
        baseline["strategy"] = "4H-only"
        baseline["execution_timeframe"] = "4h"
        baseline["max_hold_hours_approx"] = hold_4h * 4
        hybrid["strategy"] = "4H direction + 1H confirmation + 15M execution"
        hybrid["execution_timeframe"] = "15m"
        hybrid["max_hold_hours_approx"] = hold_15m / 4
        results = [baseline, hybrid]
        eligible = [
            x for x in results
            if x.get("trades", 0) >= 30
            and isinstance(x.get("net_r_total"), (int, float))
            and isinstance(x.get("profit_factor"), (int, float))
            and x["net_r_total"] > 0 and x["profit_factor"] > 1
        ]
        eligible.sort(key=lambda x: (x.get("average_net_r") or float("-inf"), x.get("profit_factor") or float("-inf")), reverse=True)
        return {
            "symbol": "XAUUSD",
            "comparison": "4H-only versus 4H bias + 1H confirmation + 15M execution",
            "comparison_mode": "same UTC history window",
            "history_months_requested": history_months,
            "sample_start": datetime.fromtimestamp(start_ts, timezone.utc).isoformat(),
            "sample_end": datetime.fromtimestamp(end_ts, timezone.utc).isoformat(),
            "target_r": target_r,
            "max_hold_hours_requested": max_hold_hours,
            "spread_cost_note": spread_note,
            "ranking_rule": "A provisional candidate requires at least 30 closed trades, positive net R and profit factor above 1. Rank by average net R, then profit factor. This is a research screen, not proof of an edge.",
            "provisional_candidate": eligible[0]["strategy"] if eligible else None,
            "winner_status": "PROVISIONAL_ONLY" if eligible else "NO_VALIDATED_WINNER",
            "warning": "Both strategies use walk-forward decisions and the same historical date window. The 4H-only strategy and hybrid have different execution frequencies; max holding periods are approximately time-matched. Results are not a substitute for out-of-sample validation.",
            "results": results,
        }
    except MarketUnavailable as exc:
        raise HTTPException(status_code=503, detail=f"Strategy comparison data unavailable: {exc}") from exc


@app.get("/api/v1/compare/{symbol}")
def compare_timeframes(
    symbol: str,
    target_r: int = Query(2, ge=1, le=3),
    max_hold_bars: int = Query(24, ge=1, le=100),
    candles_limit: int = Query(1000, ge=45, le=1000),
    comparison_mode: str = Query("available_history", pattern="^(available_history|common_window)$"),
    history_months: int = 0,
):
    """Compare timeframes; optionally fetch up to 12 months of paginated Exness history."""
    symbol = symbol.upper()
    if symbol not in {"XAUUSD", "BTCUSD", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "NZDUSD", "USDNGN", "EURGBP"}:
        raise HTTPException(status_code=404, detail="Supported markets: XAUUSD, BTCUSD, EURUSD, GBPUSD and EURGBP.")

    higher_map = {"5m": "15m", "15m": "1h", "45m": "1h", "1h": "4h"}
    timeframes = ["5m", "15m", "45m", "1h", "4h"]
    prepared = []
    history_end = int(datetime.now(timezone.utc).timestamp())
    history_start = int((datetime.now(timezone.utc) - timedelta(days=round(30.4375 * history_months))).timestamp()) if history_months else None
    historical_provider = os.getenv("MARKET_DATA_PROVIDER", "exness").strip().lower()
    historical_spread = None
    spread_cost_note = "Historical spread adjustment unavailable: Exness current quote could not be assumed for the entire six-month period. Net R equals gross R until spread is supplied; do not treat this as cost-adjusted performance."
    if history_months:
        if historical_provider != "exness":
            raise HTTPException(status_code=400, detail="Multi-month historical comparison currently requires MARKET_DATA_PROVIDER=exness.")
        # Do not block historical data retrieval on a live quote. Exness may rate-limit
        # the tick/candle endpoints separately; if a quote is unavailable, continue with
        # explicit zero spread-cost adjustment and disclose that limitation.
        try:
            live_quote = fetch_market(symbol, "5m", limit=45)
            historical_spread = live_quote.get("spread")
            if historical_spread is not None:
                spread_cost_note = "Current observed spread is applied as a rough proxy to historical trades; actual historical spreads, slippage and commission are not modeled."
        except MarketUnavailable:
            historical_spread = None

    def load_historical(tf: str):
        source_tf = "15m" if tf == "45m" else tf
        candles = exness_historical_candles(symbol, source_tf, history_start, history_end)
        if tf == "45m":
            candles = aggregate_15m_to_45m(candles, limit=100000)
        return candles

    for timeframe in timeframes:
        try:
            if history_months:
                candles = load_historical(timeframe)
                data = {"candles": candles, "spread": historical_spread, "provider": "Exness paginated historical candles"}
            else:
                data = fetch_timeframe_market(symbol, timeframe, limit=candles_limit)
                candles = data.get("candles", [])
            higher_tf = higher_map.get(timeframe)
            higher_candles = None
            if higher_tf:
                if history_months:
                    higher_candles = load_historical(higher_tf)
                else:
                    higher_data = fetch_market(symbol, higher_tf, limit=candles_limit)
                    higher_candles = higher_data.get("candles", [])
            times = [int(c["time"]) for c in candles if "time" in c]
            prepared.append({
                "timeframe": timeframe, "data": data, "candles": candles,
                "higher_candles": higher_candles, "error": None,
                "start": min(times) if times else None, "end": max(times) if times else None,
            })
        except MarketUnavailable as exc:
            prepared.append({
                "timeframe": timeframe, "data": {}, "candles": [],
                "higher_candles": None, "error": f"Data unavailable: {exc}",
                "start": None, "end": None,
            })

    common_start = common_end = None
    if comparison_mode == "common_window":
        available = [x for x in prepared if x["start"] is not None and x["end"] is not None]
        if len(available) >= 2:
            common_start = max(x["start"] for x in available)
            common_end = min(x["end"] for x in available)
            if common_start > common_end:
                common_start = common_end = None

    results = []
    for item in prepared:
        timeframe = item["timeframe"]
        if item["error"]:
            results.append({
                "symbol": symbol, "timeframe": timeframe, "trades": 0,
                "win_rate_pct": None, "net_r_total": None, "average_net_r": None,
                "profit_factor": None, "max_drawdown_r": None, "error": item["error"],
            })
            continue
        candles = item["candles"]
        higher_candles = item["higher_candles"]
        if comparison_mode == "common_window":
            if common_start is None or common_end is None:
                # Never silently fall back to incomparable full-history samples.
                candles = []
                higher_candles = []
            else:
                candles = [c for c in candles if common_start <= int(c.get("time", 0)) <= common_end]
                # Keep earlier higher-timeframe candles for indicator warm-up, but never
                # allow higher-timeframe bars after the shared comparison end.
                if higher_candles is not None:
                    higher_candles = [c for c in higher_candles if int(c.get("time", 0)) <= common_end]
        result = run_backtest(
            candles, symbol, timeframe, item["data"].get("spread"),
            higher_candles=higher_candles, target_r=target_r, max_hold_bars=max_hold_bars,
        )
        results.append(result)

    # Do not crown a winner from a tiny sample or a non-positive result.
    eligible = [
        item for item in results
        if item.get("trades", 0) >= 20
        and isinstance(item.get("net_r_total"), (int, float))
        and isinstance(item.get("profit_factor"), (int, float))
        and item["net_r_total"] > 0
        and item["profit_factor"] > 1
    ]
    eligible.sort(
        key=lambda item: (
            item.get("average_net_r") if isinstance(item.get("average_net_r"), (int, float)) else float("-inf"),
            item.get("profit_factor") if isinstance(item.get("profit_factor"), (int, float)) else float("-inf"),
            item.get("win_rate_pct") if isinstance(item.get("win_rate_pct"), (int, float)) else float("-inf"),
        ),
        reverse=True,
    )
    common_window = None
    if comparison_mode == "common_window":
        common_window = {
            "start": datetime.fromtimestamp(common_start, timezone.utc).isoformat() if common_start is not None else None,
            "end": datetime.fromtimestamp(common_end, timezone.utc).isoformat() if common_end is not None else None,
            "span_days": round((common_end - common_start) / 86400, 2) if common_start is not None and common_end is not None else 0,
            "note": "All primary timeframe candles are restricted to this overlap. Higher-timeframe candles before the start are retained only for indicator warm-up; bars after the end are excluded. Short overlaps may leave slower timeframes with too few bars to test.",
        }
    return {
        "symbol": symbol,
        "comparison_mode": comparison_mode,
        "requested_history_months": history_months,
        "spread_cost_note": spread_cost_note if history_months else "Available-history mode uses provider-reported current spread as a rough historical proxy; slippage and commission are not modeled.",
        "common_window": common_window,
        "method": "Shared-date comparisons restrict all primary timeframe candles to the common overlap; available-history mode uses each provider's full available sample. Results remain provisional.",
        "ranking_rule": "A provisional candidate must have at least 20 trades, positive net R, and profit factor above 1. Candidates are ordered by average net R, then profit factor, then win rate.",
        "provisional_best_timeframe": eligible[0]["timeframe"] if eligible else None,
        "winner_status": "PROVISIONAL_ONLY" if eligible else "NO_VALIDATED_WINNER",
        "warning": "The highest win rate alone is not enough. Provider history may be short, costs omit slippage and commission, and shared-window tests may be too short for higher timeframes. Validate finalists on longer historical data before using real money.",
        "results": results,
    }



@app.get("/api/v1/quotes/{symbol}")
def independent_live_quote(symbol: str):
    """Independent tick-only feed for the Live Market Watch dashboard."""
    normalized = symbol.upper()
    if normalized not in {"XAUUSD", "BTCUSD", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "NZDUSD", "USDNGN", "EURGBP"}:
        raise HTTPException(status_code=404, detail="Unsupported symbol.")
    # Read from this symbol's isolated background tracker. A provider failure
    # for one symbol does not stop or overwrite the other symbol trackers.
    quote = get_tracked_quote(normalized)
    if quote.get("status") == "OFFLINE":
        return JSONResponse(status_code=503, content=quote)
    return quote


@app.get("/api/v1/mci")
def multi_asset_cycle_index():
    """Return research-only weekly cycle context for every supported non-gold asset."""
    results: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=5) as executor:
        pending = {
            executor.submit(_calculate_mci_asset, symbol): symbol
            for symbol in MCI_SYMBOLS
        }
        for future in as_completed(pending):
            symbol = pending[future]
            try:
                results[symbol] = future.result()
            except Exception:
                import logging
                logging.getLogger(__name__).exception("MCI calculation failed for %s", symbol)
                results[symbol] = {
                    "symbol": symbol,
                    "asset_class": MCI_ASSET_PROFILES[symbol]["asset_class"],
                    "timeframe": "1w", "status": "OFFLINE", "score": None,
                    "source_status": "OFFLINE", "reason": "Weekly history is unavailable.",
                    "research_only": True, "trade_signal": False,
                }
    ready_count = sum(item.get("status") == "READY" for item in results.values())
    available_count = sum(item.get("status") != "OFFLINE" for item in results.values())
    overall_status = (
        "READY" if ready_count == len(MCI_SYMBOLS)
        else "PARTIAL" if available_count > 0
        else "UNAVAILABLE"
    )
    ordered_assets = {symbol: results[symbol] for symbol in MCI_SYMBOLS}
    return {
        "status": overall_status,
        "timeframe": "1w",
        "asset_count": len(MCI_SYMBOLS),
        "ready_count": ready_count,
        "research_only": True,
        "trade_signal": False,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "assets": ordered_assets,
        "note": "MCI uses completed weekly history only. Its normalized score is research context, not a trade signal or probability.",
    }


@app.get("/api/v1/mci/{symbol}")
def multi_asset_cycle_index_for_symbol(symbol: str):
    """Return one instrument's research-only weekly MCI reading."""
    normalized = symbol.upper()
    if normalized not in MCI_ASSET_PROFILES:
        raise HTTPException(
            status_code=404,
            detail="MCI is available for the configured non-gold instruments only.",
        )
    return _calculate_mci_asset(normalized)


@app.get("/api/v1/gci/xauusd")
def xauusd_gold_cycle_index():
    """Return the research-only Gold Cycle Index from completed weekly XAUUSD candles."""
    try:
        weekly = _fetch_cached_context_market("XAUUSD", "1w")
        candles = completed_candles(
            normalize_candles(weekly.get("candles") or []),
            "1w",
        )
        result = calculate_gold_cycle_index(
            candles,
            symbol="XAUUSD",
            provider=weekly.get("provider"),
        )
        result["source_as_of"] = weekly.get("updated_at")
        result["source_status"] = weekly.get("status", "UNKNOWN")
        result["source_diagnostics"] = weekly.get("history_diagnostics", {})
        result["validation"] = validate_gold_cycle_index(
            candles,
            symbol="XAUUSD",
            forward_weeks=13,
            max_evaluations=156,
        )
        return result
    except MarketUnavailable as exc:
        raise HTTPException(
            status_code=503,
            detail=f"XAUUSD weekly cycle data is unavailable: {exc}",
        ) from exc


@app.get("/api/v1/research/gis-gci/xauusd")
def gis_gci_shadow_report():
    """Return a forward-only GIS baseline vs GCI-context shadow comparison."""
    if not database_configured():
        return {
            "status": "UNAVAILABLE",
            "reason": "Persistent research storage is not configured.",
        }
    from app.gis_gci_shadow import get_gis_gci_shadow_summary
    return get_gis_gci_shadow_summary()


def _closed_market_batch(symbol: str, session: dict, quote_snapshot: dict) -> dict:
    """Return historical chart candles without running scans while a market is closed."""
    market_name = symbol
    reason = f"{market_name} market is closed; fresh signals are paused until the next session."
    frame_names = EXECUTION_TIMEFRAMES
    context_names = CONTEXT_TIMEFRAMES
    quote_status = quote_snapshot.get("status", "OFFLINE")
    quote_provider = quote_snapshot.get("provider") or "none"

    # A closed session must stop signal generation, not erase chart history.
    # Fetch the provider's real completed OHLC bars for display only. Context
    # frames reuse their bounded cache; all other frames use the normal provider
    # adapter (including exact 45m aggregation from real 15m source bars).
    fetched: dict[str, dict] = {}
    errors: dict[str, str] = {}
    fetch_timings_ms: dict[str, float] = {}
    batch_fetch_started = perf_counter()
    with ThreadPoolExecutor(max_workers=MARKET_BATCH_FETCH_CONCURRENCY) as executor:
        pending = {}
        fetch_started = {}
        for timeframe in frame_names:
            fetch_started[timeframe] = perf_counter()
            fetcher = (
                _fetch_cached_context_market
                if timeframe in context_names
                else fetch_timeframe_market
            )
            pending[executor.submit(fetcher, symbol, timeframe)] = timeframe
        for future in as_completed(pending):
            timeframe = pending[future]
            try:
                result = future.result()
                candles = result.get("candles") if isinstance(result, dict) else None
                if not isinstance(candles, list):
                    raise MarketUnavailable("Provider returned no historical candle list.")
                normalized = normalize_candles(candles)
                if len(normalized) < 2:
                    raise MarketUnavailable("Provider returned insufficient historical candles.")
                fetched[timeframe] = {**result, "candles": normalized}
            except (MarketUnavailable, TypeError, ValueError, OverflowError) as exc:
                detail = str(exc)[:500]
                errors[timeframe] = detail
                _log_closed_market_history_failure(symbol, timeframe, detail)
            finally:
                fetch_timings_ms[timeframe] = round(
                    (perf_counter() - fetch_started[timeframe]) * 1000, 1
                )

    frames = {}
    context = {}
    trend_by_timeframe: dict[str, str] = {}
    candle_counts: dict[str, int] = {}
    for timeframe in frame_names:
        market_data = fetched.get(timeframe) or {}
        candles = market_data.get("candles") or []
        try:
            completed = completed_candles(candles, timeframe) if candles else []
            trend = calculate_trend(completed, timeframe) if len(completed) >= 40 else "UNKNOWN"
        except (MarketUnavailable, TypeError, ValueError, OverflowError):
            completed = []
            trend = "UNKNOWN"
        trend_by_timeframe[timeframe] = trend
        candle_counts[timeframe] = len(candles)

        last_completed = completed[-1] if completed else None
        age_seconds = None
        if last_completed is not None:
            try:
                age_seconds = max(
                    0.0,
                    datetime.now(timezone.utc).timestamp()
                    - candle_close_timestamp(int(last_completed["time"]), timeframe),
                )
            except (KeyError, TypeError, ValueError, OverflowError):
                age_seconds = None

        signal = {
            "status": "NO SETUP",
            "side": "NO SETUP",
            "entry": None,
            "stop_loss": None,
            "take_profits": [],
            "rr": None,
            "confidence": None,
            "reasons": [reason],
            "invalidation": "No actionable setup is available while the scheduled market session is closed.",
            "signal_time": None,
            "trend": trend,
            "signal_fresh": False,
            "signal_age_seconds": None,
        }
        quote_is_live = str(quote_snapshot.get("status") or "").upper() == "LIVE"

        def quote_or_history(field: str):
            # Retained offline snapshots are useful for diagnostics, but must
            # never override actual historical candle data in a closed-market chart.
            value = quote_snapshot.get(field) if quote_is_live else None
            return value if value is not None else market_data.get(field)

        frame_provider = market_data.get("provider") or quote_provider
        frames[timeframe] = {
            "symbol": symbol,
            "timeframe": timeframe,
            "status": "MARKET_CLOSED",
            "candle_status": "MARKET_CLOSED",
            "market_status": "MARKET_CLOSED",
            "market_phase": session.get("market_phase"),
            "next_open_at": session.get("next_open_at"),
            "schedule_timezone": session.get("schedule_timezone"),
            "schedule_source": session.get("schedule_source"),
            "market_session": dict(session),
            "quote_status": quote_status,
            "provider": frame_provider,
            "price": quote_or_history("price"),
            "bid": quote_or_history("bid"),
            "ask": quote_or_history("ask"),
            "spread": quote_or_history("spread"),
            "digits": (quote_snapshot.get("digits") if quote_is_live else None) or market_data.get("digits", 2),
            "updated_at": (quote_snapshot.get("updated_at") if quote_is_live else None) or market_data.get("updated_at"),
            # These are verified historical provider bars, never synthetic bars.
            "candles": candles,
            "signal": signal,
            "market_intelligence": {
                "state": "MARKET_CLOSED",
                "headline": "Market is closed",
                "message": f"{market_name} trading is paused until the market reopens.",
                "action": "Wait for the next market session.",
                "technical_reason": reason,
            },
        }
        if timeframe in context_names:
            frames[timeframe]["context_status"] = "MARKET_CLOSED"
            frames[timeframe]["context_age_seconds"] = age_seconds
            frames[timeframe]["context_trend"] = trend
            context[timeframe] = {
                "status": "MARKET_CLOSED",
                "trend": trend,
                "age_seconds": age_seconds,
                "candles": len(completed),
                "required_candles": 40,
            }
    
    fetch_elapsed_ms = round((perf_counter() - batch_fetch_started) * 1000, 1)
    liquidity_alignment = {
        timeframe: {
            "trend": trend_by_timeframe.get(timeframe, "UNKNOWN"),
            "status": "MARKET_CLOSED",
            "candles": candle_counts.get(timeframe, 0),
            "required_candles": 40,
        }
        for timeframe in context_names
    }
    available_context = [
        timeframe for timeframe in context_names
        if candle_counts.get(timeframe, 0) >= 40
    ]
    missing_context = [
        timeframe for timeframe in context_names
        if timeframe not in available_context
    ]
    liquidity_delivery = {
        "symbol": symbol,
        "model": "LIQUIDITY_DELIVERY_RESEARCH",
        "label": "Liquidity Delivery",
        "status": "MARKET_CLOSED",
        "side": None,
        "research_only": True,
        "execution_enabled": False,
        "entry": None,
        "stop_loss": None,
        "take_profits": [],
        "rr": [],
        "timeframe_alignment": liquidity_alignment,
        "data_coverage": {
            "minimum_candles_per_timeframe": 40,
            "available_timeframes": list(available_context),
            "usable_timeframes": [],
            "missing_timeframes": missing_context,
            "candle_counts": {
                timeframe: candle_counts.get(timeframe, 0)
                for timeframe in context_names
            },
        },
        "primary_dol": None,
        "secondary_dol": None,
        "additional_dol_pools": [],
        "poi": None,
        "confirmation": {
            "confirmed": False,
            "reason": "Liquidity research refresh is paused during the scheduled market closure.",
        },
        "reasons": [reason],
        "pending_conditions": ["Waiting for the next scheduled market session."],
    }

    return {
        "symbol": symbol,
        "status": "MARKET_CLOSED",
        "candle_feed_status": "MARKET_CLOSED",
        "quote_status": quote_status,
        "live_market_watch_quote": quote_snapshot,
        "feed_relationship": "Historical provider candles remain available for charts and higher-timeframe context while the market is closed; fresh scans and actionable setup generation remain paused.",
        "market_status": "MARKET_CLOSED",
        "market_phase": session.get("market_phase"),
        "next_open_at": session.get("next_open_at"),
        "schedule_timezone": session.get("schedule_timezone"),
        "schedule_source": session.get("schedule_source"),
        "market_session": dict(session),
        "timeframes": frames,
        "context_timeframes": context,
        "selected_trade_timeframe": None,
        "liquidity_delivery": liquidity_delivery,
        "gci_context": None,
        "selected_trade": None,
        "provider_fetches": len(fetched),
        "provider_fetch_timings_ms": fetch_timings_ms,
        "provider_batch_fetch_elapsed_ms": fetch_elapsed_ms,
        "timeframe_analysis_timings_ms": {},
        "market_batch_total_elapsed_ms": fetch_elapsed_ms,
        "provider_errors": errors,
        "quote_error": quote_snapshot.get("detail") if quote_status != "LIVE" else None,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }

def _configured_market_session_provider(symbol: str, quote_snapshot: dict | None = None) -> str | None:
    """Resolve the provider hint used by the instrument session calendar."""
    quote_provider = (quote_snapshot or {}).get("provider")
    return (
        quote_provider
        or os.getenv(f"MARKET_DATA_PROVIDER_{symbol}")
        or (os.getenv("MARKET_DATA_PROVIDER", "exness") if symbol == "XAUUSD" else None)
    )


@app.get("/api/v1/market/{symbol}/session")
def market_session(symbol: str):
    """Return the scheduled session independently of quote/candle availability."""
    symbol = symbol.strip().upper()
    supported = {"XAUUSD", "BTCUSD", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "NZDUSD", "USDNGN", "EURGBP"}
    if symbol not in supported:
        raise HTTPException(status_code=404, detail="Unsupported market symbol.")
    try:
        quote_snapshot = get_tracked_quote(symbol)
    except Exception:
        quote_snapshot = {}
    provider = _configured_market_session_provider(symbol, quote_snapshot)
    return {"symbol": symbol, **instrument_market_status(symbol, provider=provider)}


def _enrich_confirmed_scanner_news_context(
    symbol: str,
    results: dict[str, dict],
    selected_trade_timeframe: str | None,
) -> None:
    """Attach cached news context once, and only after a setup passed all V1 gates."""
    if selected_trade_timeframe not in results:
        return
    selected_market = results.get(selected_trade_timeframe)
    selected_signal = (
        selected_market.get("signal")
        if isinstance(selected_market, dict)
        and isinstance(selected_market.get("signal"), dict)
        else None
    )
    if not isinstance(selected_signal, dict):
        return
    if str(selected_signal.get("status") or selected_signal.get("side") or "").upper() not in {"BUY", "SELL"}:
        return
    selected_signal.update(
        classify_trade_context(symbol, selected_signal, cached_only=True)
    )


def _should_compute_liquidity_delivery(symbol: str, scanner_mode: bool) -> bool:
    """Keep research-only Liquidity Delivery off non-Gold internal scanner passes."""
    return not scanner_mode or symbol.upper() == "XAUUSD"

def market_batch(symbol: str, scanner_mode: bool = False):
    """Return chart candles or a narrower internal scanner snapshot for one symbol."""
    symbol = symbol.upper()
    if symbol not in {"XAUUSD", "BTCUSD", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "NZDUSD", "USDNGN", "EURGBP"}:
        raise HTTPException(status_code=404, detail="Unsupported market symbol.")

    preflight_quote = get_tracked_quote(symbol)
    configured_provider = _configured_market_session_provider(symbol, preflight_quote)
    preflight_session = instrument_market_status(symbol, provider=configured_provider)
    if preflight_session["market_status"] == "MARKET_CLOSED":
        return _closed_market_batch(symbol, preflight_session, preflight_quote)

    # The public path keeps every chart interval. The recorder omits chart-only
    # 2H/45M/30M/1m fetches; its five-frame quality gate and other context remain.
    timeframes = SCANNER_TIMEFRAMES if scanner_mode else EXECUTION_TIMEFRAMES
    context_timeframes = CONTEXT_TIMEFRAMES
    fetched: dict[str, dict] = {}
    errors: dict[str, str] = {}
    fetch_timings_ms: dict[str, float] = {}
    batch_fetch_started = perf_counter()
    batch_route_started = batch_fetch_started
    analysis_timings_ms: dict[str, float] = {}

    fetch_cache_timeframes = FETCH_CACHE_TIMEFRAMES if scanner_mode else CONTEXT_TIMEFRAMES
    with ThreadPoolExecutor(max_workers=MARKET_BATCH_FETCH_CONCURRENCY) as executor:
        pending = {}
        fetch_started = {}
        for tf in timeframes:
            fetch_started[tf] = perf_counter()
            fetcher = _fetch_cached_context_market if tf in fetch_cache_timeframes else fetch_timeframe_market
            pending[executor.submit(fetcher, symbol, tf)] = tf
        for future in as_completed(pending):
            tf = pending[future]
            try:
                fetched[tf] = future.result()
            except MarketUnavailable as exc:
                errors[tf] = str(exc)
            finally:
                fetch_timings_ms[tf] = round((perf_counter() - fetch_started[tf]) * 1000, 1)

    # Capture provider wait separately; per-timeframe signal analysis happens below.
    fetch_elapsed_ms = round((perf_counter() - batch_fetch_started) * 1000, 1)

    # The quote/session preflight is independent of candle freshness.
    session_provider = next((
        (fetched.get(tf) or {}).get("provider")
        for tf in ("5m", "15m", "1h", "4h", "1w")
        if (fetched.get(tf) or {}).get("provider")
    ), configured_provider)
    session = instrument_market_status(symbol, provider=session_provider)
    session_closed = session["market_status"] == "MARKET_CLOSED"

    context_diagnostics = {
        tf: _context_frame_diagnostics(fetched.get(tf), tf)
        for tf in context_timeframes
    }
    trends = {tf: item["trend"] for tf, item in context_diagnostics.items()}
    results: dict[str, dict] = {}
    higher_timeframe_map = {
        "1M": None,
        "1w": "1M",
        "1d": "1w",
        "4h": "1d",
        "2h": "4h",
        "1h": "4h",
        "45m": "1h",
        "30m": "1h",
        "15m": "1h",
        "5m": "15m",
        "1m": "5m",
    }

    for timeframe in timeframes:
        analysis_started = perf_counter()
        market_data = fetched.get(timeframe)
        if market_data is None:
            reason = errors.get(timeframe, "Market data unavailable.")
            market_status = "MARKET_CLOSED" if session_closed else "OFFLINE"
            data = {
                "symbol": symbol,
                "timeframe": timeframe,
                "status": market_status,
                "candle_status": market_status,
                "market_status": session["market_status"],
                "market_phase": session["market_phase"],
                "next_open_at": session["next_open_at"],
                "schedule_timezone": session["schedule_timezone"],
                "schedule_source": session["schedule_source"],
                "market_session": dict(session),
                "provider": preflight_quote.get("provider") or "none",
                "price": preflight_quote.get("price"),
                "bid": preflight_quote.get("bid"),
                "ask": preflight_quote.get("ask"),
                "spread": preflight_quote.get("spread"),
                "updated_at": preflight_quote.get("updated_at"),
                "quote_status": preflight_quote.get("status", "OFFLINE"),
                "candles": [],
                "signal": no_setup(reason if not session_closed else f"{symbol} market is closed; fresh signals are paused."),
            }
            data["signal"]["signal_fresh"] = False
            data["signal"]["signal_age_seconds"] = None
            data["market_intelligence"] = _market_intelligence(data, timeframe)
            results[timeframe] = data
            analysis_timings_ms[timeframe] = round((perf_counter() - analysis_started) * 1000, 1)
            continue

        data = dict(market_data)
        data["timeframe"] = timeframe
        data["candles"] = normalize_candles(data.get("candles", []))
        higher_tf = higher_timeframe_map[timeframe]
        higher_candles = (fetched.get(higher_tf) or {}).get("candles", []) if higher_tf else None
        if higher_tf:
            data["higher_timeframe"] = higher_tf
            data["higher_timeframe_status"] = (fetched.get(higher_tf) or {}).get("status", "UNAVAILABLE")

        signal_candles = completed_candles(data["candles"], timeframe)
        signal_higher_candles = (
            completed_candles(higher_candles, higher_tf)
            if higher_tf and higher_candles else higher_candles
        )
        signal = analyze(
            signal_candles, symbol, timeframe, data.get("spread"),
            signal_higher_candles, include_last_completed=True,
        )
        if higher_tf and not higher_candles:
            signal = no_setup(
                f"Higher-timeframe data unavailable ({higher_tf}); waiting before evaluating an actionable trade."
            )
            signal["higher_timeframe_trend"] = trends.get(higher_tf, "UNKNOWN")
            signal["setup_state"] = "WATCHING"
            signal["pending_conditions"] = [
                f"Waiting for live {higher_tf} candles before confirming direction."
            ]
        signal = _require_live_spread(signal, data)

        if signal_candles:
            completed_bar = signal_candles[-1]
            candle_time = int(completed_bar.get("time", 0))
            close_time = candle_close_timestamp(candle_time, timeframe)
            age = int(datetime.now(timezone.utc).timestamp() - close_time)
            signal["last_completed_candle_time"] = datetime.fromtimestamp(candle_time, timezone.utc).isoformat()
            signal["signal_age_seconds"] = max(0, age)
            freshness_window = _signal_freshness_window_seconds(timeframe)
            signal["signal_fresh"] = -30 <= age <= freshness_window
            if age > freshness_window:
                signal = no_setup("Latest completed candle is stale; waiting for fresh candle data.")
                signal["last_completed_candle_time"] = datetime.fromtimestamp(candle_time, timezone.utc).isoformat()
                signal["signal_age_seconds"] = age
                signal["signal_fresh"] = False
                if higher_tf:
                    signal["higher_timeframe"] = higher_tf
                    signal["higher_timeframe_trend"] = trends.get(higher_tf, "UNKNOWN")
        else:
            signal = no_setup("Not enough candles to verify signal freshness.")
            signal["signal_fresh"] = False
            signal["signal_age_seconds"] = None
            signal["last_completed_candle_time"] = None

        candle_feed_fresh = False
        if signal_candles:
            close_time = candle_close_timestamp(int(signal_candles[-1]["time"]), timeframe)
            candle_age = datetime.now(timezone.utc).timestamp() - close_time
            candle_feed_fresh = -30 <= candle_age <= _signal_freshness_window_seconds(timeframe)

        signal = _apply_batch_timeframe_context(
            signal, timeframe, trends, context_diagnostics=context_diagnostics,
        )
        if signal.get("status") in {"BUY", "SELL"}:
            if scanner_mode:
                # A directional pattern is only a candidate until the symbol-wide
                # five-timeframe, liquidity, structure and score gates have passed.
                signal.update({
                    "trade_type": "NO TRADE",
                    "news_context": None,
                    "news_context_status": "NOT_CHECKED_UNTIL_SETUP_CONFIRMED",
                })
            else:
                # Public chart requests retain their existing news enrichment.
                signal.update(classify_trade_context(symbol, signal))
        else:
            signal["trade_type"] = "NO TRADE"
            signal["news_context"] = None
            signal["news_context_status"] = "NO_ACTIVE_SETUP"

        # Preserve explicit quote health separately from the verified candle feed.
        data["quote_status"] = data.get("quote_status") or data.get("status")
        data["market_status"] = session["market_status"]
        data["market_phase"] = session["market_phase"]
        data["next_open_at"] = session["next_open_at"]
        data["schedule_timezone"] = session["schedule_timezone"]
        data["schedule_source"] = session["schedule_source"]
        data["market_session"] = dict(session)
        if session_closed:
            signal = no_setup(f"{symbol} market is closed; fresh signals are paused.")
            signal["signal_fresh"] = False
            signal["signal_age_seconds"] = None
            data["price"] = data.get("price") if data.get("price") is not None else preflight_quote.get("price")
            data["bid"] = data.get("bid") if data.get("bid") is not None else preflight_quote.get("bid")
            data["ask"] = data.get("ask") if data.get("ask") is not None else preflight_quote.get("ask")
            data["spread"] = data.get("spread") if data.get("spread") is not None else preflight_quote.get("spread")
            data["updated_at"] = data.get("updated_at") or preflight_quote.get("updated_at")
            data["candle_status"] = "MARKET_CLOSED"
            data["status"] = "MARKET_CLOSED"
        else:
            data["candle_status"] = "LIVE" if candle_feed_fresh else "STALE"
            data["status"] = data["candle_status"]
        data["signal"] = signal
        if timeframe in context_timeframes:
            diagnostic = context_diagnostics[timeframe]
            data["context_status"] = diagnostic["status"]
            data["context_age_seconds"] = diagnostic["age_seconds"]
            data["context_trend"] = diagnostic["trend"]
        data["market_intelligence"] = _market_intelligence(data, timeframe)
        results[timeframe] = data
        analysis_timings_ms[timeframe] = round((perf_counter() - analysis_started) * 1000, 1)

    _apply_v1_trade_quality_gates(results, context_diagnostics)

    from app.setup_history import active_setup_count, MAX_ACTIVE_SETUPS_PER_SYMBOL
    active_count = active_setup_count(symbol)
    capacity_blocked = active_count >= MAX_ACTIVE_SETUPS_PER_SYMBOL
    if capacity_blocked:
        # Once three setups for this symbol are unresolved, suppress every fresh
        # directional trigger until one reaches SL or TP3. Other instruments
        # continue scanning independently.
        for frame_data in results.values():
            current_signal = frame_data.get("signal") if isinstance(frame_data.get("signal"), dict) else {}
            current_side = str(current_signal.get("status") or current_signal.get("side") or "").upper()
            if current_side not in {"BUY", "SELL"}:
                continue
            locked_signal = dict(current_signal)
            locked_signal.update({
                "status": "NO SETUP",
                "side": "NO SETUP",
                "setup_state": "CAPACITY_LOCKED",
                "candidate_side": None,
                "entry": None,
                "stop_loss": None,
                "take_profits": [],
                "rr": None,
                "confidence": None,
                "trade_type": "NO TRADE",
                "pending_conditions": [
                    f"{symbol} already has {active_count} unresolved setups. A new setup can appear after one reaches SL or TP3."
                ],
                "reasons": [
                    f"Per-instrument capacity reached: {active_count}/{MAX_ACTIVE_SETUPS_PER_SYMBOL} unresolved setups."
                ],
                "news_context": None,
                "news_context_status": "NO_ACTIVE_SETUP",
            })
            frame_data["signal"] = locked_signal
    setup_capacity = {
        "maximum_per_instrument": MAX_ACTIVE_SETUPS_PER_SYMBOL,
        "active_count": active_count,
        "available_slots": max(0, MAX_ACTIVE_SETUPS_PER_SYMBOL - active_count),
        "blocked": capacity_blocked,
        "scope": "PER_INSTRUMENT",
    }
    selected_trade_timeframe = _select_highest_correlated_trade_timeframe(results)
    if scanner_mode and selected_trade_timeframe is not None:
        _enrich_confirmed_scanner_news_context(
            symbol, results, selected_trade_timeframe,
        )
    timeframe_candidates = []
    for candidate_timeframe in EXECUTION_TIMEFRAMES:
        candidate_market = results.get(candidate_timeframe) or {}
        candidate_signal = candidate_market.get("signal") if isinstance(candidate_market.get("signal"), dict) else {}
        candidate_status = str(
            candidate_signal.get("status") or candidate_signal.get("side") or "NO SETUP"
        ).upper()
        if candidate_status not in {"BUY", "SELL"}:
            candidate_status = "NO SETUP"
        zone_context = (
            candidate_signal.get("supply_demand_context")
            or candidate_signal.get("support_resistance_context")
        )
        timeframe_candidates.append({
            "timeframe": candidate_timeframe,
            "status": candidate_status,
            "setup_state": str(candidate_signal.get("setup_state") or (
                "CONFIRMED" if candidate_status in {"BUY", "SELL"} else "WATCHING"
            )),
            "candidate_side": (
                candidate_status if candidate_status in {"BUY", "SELL"}
                else candidate_signal.get("candidate_side")
            ),
            "supply_demand_context": zone_context,
            "support_resistance_context": candidate_signal.get("support_resistance_context") or zone_context,
            "zone_reaction_evidence": candidate_signal.get("zone_reaction_evidence"),
            "pending_conditions": list(candidate_signal.get("pending_conditions") or []),
            "reasons": list(candidate_signal.get("reasons") or []),
            "signal_time": candidate_signal.get("signal_time"),
            "trend": candidate_signal.get("trend"),
            "higher_timeframe_trend": candidate_signal.get("higher_timeframe_trend"),
            "is_confirmed": candidate_status in {"BUY", "SELL"},
        })
    for candidate_market in results.values():
        if isinstance(candidate_market, dict):
            candidate_market["timeframe_candidates"] = timeframe_candidates
    candle_states = [results[tf].get("candle_status", "OFFLINE") for tf in timeframes]
    candle_status = _batch_candle_feed_status(candle_states, session_closed=session_closed)

    # Liquidity Delivery and Gold Cycle Index are supplemental chart research.
    # Keep them on public chart requests, but exclude them from background scans.
    liquidity_delivery = None
    liquidity_frames: dict[str, list[dict[str, Any]]] = {}
    if not scanner_mode and _should_compute_liquidity_delivery(symbol, scanner_mode):
        liquidity_timeframes = tuple(dict.fromkeys((*context_timeframes, "1h", "15m", "5m")))
        liquidity_frames = {
            tf: completed_candles(
                normalize_candles((fetched.get(tf) or {}).get("candles", [])), tf,
            ) if fetched.get(tf) else []
            for tf in liquidity_timeframes
        }
        liquidity_statuses = {
            tf: (
                str(context_diagnostics[tf]["status"])
                if tf in context_diagnostics
                else str((results.get(tf) or {}).get("candle_status", "OFFLINE"))
            )
            for tf in liquidity_timeframes
        }
        liquidity_delivery = analyze_liquidity_delivery(
            symbol=symbol,
            candles_by_timeframe=liquidity_frames,
            timeframe_statuses=liquidity_statuses,
            quote=preflight_quote,
            now=datetime.now(timezone.utc),
            market_open=not session_closed,
        )
    gci_context = None
    if symbol == "XAUUSD" and not scanner_mode:
        gci_context = calculate_gold_cycle_index(
            liquidity_frames["1w"],
            symbol="XAUUSD",
            provider=(fetched.get("1w") or {}).get("provider"),
            max_history_points=1,
        )

    return {
        "symbol": symbol,
        "status": candle_status,
        "candle_feed_status": candle_status,
        "quote_status": preflight_quote.get("status", "OFFLINE"),
        "live_market_watch_quote": preflight_quote,
        "feed_relationship": "Chart and setup scans use their selected timeframe candles; Trend Alignment and Liquidity Delivery use only 1M, 1W, 1D and 4H.",
        "market_status": session["market_status"],
        "market_phase": session["market_phase"],
        "next_open_at": session["next_open_at"],
        "schedule_timezone": session["schedule_timezone"],
        "schedule_source": session["schedule_source"],
        "market_session": dict(session),
        "timeframes": results,
        "timeframe_candidates": timeframe_candidates,
        "developing_zone_opportunities": _rank_developing_zone_opportunities(timeframe_candidates, limit=3),
        "setup_capacity": setup_capacity,
        "context_timeframes": context_diagnostics,
        "selected_trade_timeframe": selected_trade_timeframe,
        "liquidity_delivery": liquidity_delivery,
        "gci_context": gci_context,
        "selected_trade": (
            {
                "timeframe": selected_trade_timeframe,
                "side": results[selected_trade_timeframe]["signal"]["status"],
                "trade_name": results[selected_trade_timeframe]["signal"].get("trade_name"),
            }
            if selected_trade_timeframe else None
        ),
        "provider_fetches": len(fetched),
        "provider_fetch_timings_ms": fetch_timings_ms,
        "provider_batch_fetch_elapsed_ms": fetch_elapsed_ms,
        "timeframe_analysis_timings_ms": analysis_timings_ms,
        "market_batch_total_elapsed_ms": round((perf_counter() - batch_route_started) * 1000, 1),
        "provider_errors": _batch_provider_errors(errors, preflight_quote),
        "quote_error": (
            preflight_quote.get("detail")
            if preflight_quote.get("status") != "LIVE" else None
        ),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/api/v1/market/{symbol}/history")
def market_history(
    symbol: str,
    timeframe: str = Query("15m", pattern="^(1m|5m|15m|30m|45m|1h|2h|4h|1d|1w|1M)$"),
    start: int | None = Query(None, ge=0),
    end: int | None = Query(None, ge=0),
    limit: int = Query(1000, ge=45, le=1000),
):
    """Return recent provider candles for every V1 chart timeframe.

    Optional start/end parameters remain for older clients. Both the main market
    chart and saved-setup chart request the latest provider window, so timeframe
    selection does not depend on the multi-timeframe signal batch succeeding.
    """
    symbol = symbol.upper()
    supported = {"XAUUSD", "BTCUSD", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "NZDUSD", "USDNGN", "EURGBP"}
    if symbol not in supported:
        raise HTTPException(status_code=404, detail="Unsupported market symbol.")
    now_ts = int(datetime.now(timezone.utc).timestamp())
    seconds = TIMEFRAME_SECONDS[timeframe]
    if start is not None and end is not None and start >= end + seconds:
        raise HTTPException(status_code=400, detail="History start must be before the requested end time.")
    try:
        # Use the same instrument-specific provider routing as live market and signal endpoints.
        market_data = fetch_market(symbol, timeframe, limit=limit)
        provider_candles = normalize_candles(market_data.get("candles", []))
        candles = provider_candles
        if start is not None:
            candles = [bar for bar in candles if int(bar["time"]) >= start - seconds * 3]
        if end is not None:
            candles = [bar for bar in candles if int(bar["time"]) <= min(end + seconds, now_ts)]
        if not candles:
            raise MarketUnavailable("The configured provider returned no candles in the requested chart window.")
    except MarketUnavailable as exc:
        import logging
        logging.getLogger(__name__).warning(
            "Saved-setup candles unavailable: symbol=%s timeframe=%s error_type=%s",
            symbol, timeframe, type(exc).__name__,
        )
        raise HTTPException(
            status_code=503,
            detail="Candles are temporarily unavailable from this instrument's configured market feed. Saved trade levels remain available.",
        ) from exc
    return {
        "symbol": symbol, "timeframe": timeframe,
        "provider": market_data.get("provider", "Configured market provider"),
        "status": "LIVE", "candles": candles, "count": len(candles),
        "signal_time": start, "history_truncated": len(candles) < limit,
        "from": candles[0]["time"], "to": candles[-1]["time"],
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }

def _cached_market_batch(symbol: str) -> dict:
    return _cached_market_scan_batch(symbol)


@app.get("/api/v1/market/{symbol}/batch")
def market_batch_endpoint(symbol: str):
    """Return the complete multi-timeframe analysis and scheduled session state."""
    return _cached_market_batch(symbol)


@app.get("/api/v1/market/{symbol}")
def market(symbol: str, timeframe: str = Query("15m", pattern="^(5m|15m|30m|1h|4h)$"), scan_setups: bool = True):
    """Return one highest confirmed setup from the public symbol-wide chart scan."""
    symbol = symbol.upper()
    return _market_response_from_batch(
        symbol, timeframe, scan_setups, _cached_market_batch(symbol),
    )


def scanner_market(symbol: str, timeframe: str, scan_setups: bool = True):
    """Internal recorder entry point; reuse one scanner batch across scheduled frames."""
    normalized = symbol.upper()
    return _market_response_from_batch(
        normalized, timeframe, scan_setups,
        _cached_scanner_market_batch(normalized),
        background_scanner=True,
    )


def scanner_demo_management_market(symbol: str) -> dict | None:
    """Return cached completed 5m candles for open-position outcome catch-up."""
    batch = _cached_scanner_market_batch(symbol.upper())
    frames = batch.get("timeframes") if isinstance(batch, dict) else None
    frame = frames.get("5m") if isinstance(frames, dict) else None
    if not isinstance(frame, dict):
        return None
    data = dict(frame)
    data["symbol"] = symbol.upper()
    data["timeframe"] = "5m"
    data["signal"] = no_setup("Position management only; no new setup evaluation.")
    return data


def _market_response_from_batch(
    symbol: str,
    timeframe: str,
    scan_setups: bool,
    batch: dict,
    background_scanner: bool = False,
):
    """Build the same V1 signal response from either public or scanner batch data."""
    if not background_scanner and symbol == "XAUUSD" and timeframe == "5m" and scan_setups:
        try:
            from app.gis_gci_shadow import (
                record_gis_gci_candidate,
                refresh_gis_gci_shadow_outcomes,
            )
            research_frames = batch.get("timeframes") or {}
            five_minute_candles = (
                (research_frames.get("5m") or {}).get("candles") or []
            )
            record_gis_gci_candidate(
                batch.get("liquidity_delivery") or {},
                batch.get("gci_context"),
                five_minute_candles,
            )
            refresh_gis_gci_shadow_outcomes(five_minute_candles)
        except Exception as exc:
            logger.warning("GIS/GCI shadow observation failed safely: %s", type(exc).__name__)
    selected_timeframe = batch.get("selected_trade_timeframe")
    chosen_timeframe = selected_timeframe or timeframe
    frames = batch.get("timeframes") or {}
    timeframe_candidates = []
    for candidate_timeframe in EXECUTION_TIMEFRAMES:
        candidate_market = frames.get(candidate_timeframe) or {}
        candidate_signal = candidate_market.get("signal") if isinstance(candidate_market.get("signal"), dict) else {}
        candidate_status = str(
            candidate_signal.get("status") or candidate_signal.get("side") or "NO SETUP"
        ).upper()
        if candidate_status not in {"BUY", "SELL"}:
            candidate_status = "NO SETUP"
        zone_context = (
            candidate_signal.get("supply_demand_context")
            or candidate_signal.get("support_resistance_context")
        )
        timeframe_candidates.append({
            "timeframe": candidate_timeframe,
            "status": candidate_status,
            "setup_state": str(candidate_signal.get("setup_state") or (
                "CONFIRMED" if candidate_status in {"BUY", "SELL"} else "WATCHING"
            )),
            "candidate_side": (
                candidate_status if candidate_status in {"BUY", "SELL"}
                else candidate_signal.get("candidate_side")
            ),
            "supply_demand_context": zone_context,
            "support_resistance_context": candidate_signal.get("support_resistance_context") or zone_context,
            "zone_reaction_evidence": candidate_signal.get("zone_reaction_evidence"),
            "pending_conditions": list(candidate_signal.get("pending_conditions") or []),
            "reasons": list(candidate_signal.get("reasons") or []),
            "signal_time": candidate_signal.get("signal_time"),
            "trend": candidate_signal.get("trend"),
            "higher_timeframe_trend": candidate_signal.get("higher_timeframe_trend"),
            "is_confirmed": candidate_status in {"BUY", "SELL"},
        })

    if selected_timeframe is None and timeframe == "30m":
        # Retain 30M chart compatibility, but keep it outside the approved
        # 1W/4H/1H/15M/5M setup-classification ladder.
        try:
            data = dict(fetch_timeframe_market(symbol, "30m"))
        except MarketUnavailable as exc:
            return JSONResponse(status_code=503, content={
                "symbol": symbol, "timeframe": "30m", "status": "OFFLINE",
                "provider": "none", "price": None, "bid": None, "ask": None,
                "spread": None, "updated_at": None, "candles": [],
                "detail": str(exc),
                "signal": no_setup("30M chart data is unavailable."),
            })
        data["signal"] = no_setup(
            "30M is chart-only. Setup classification uses the 1W, 4H, 1H, 15M and 5M timeframe ladder."
        )
    else:
        data = frames.get(chosen_timeframe) or frames.get(timeframe)
        if not isinstance(data, dict):
            data = {
                "symbol": symbol, "timeframe": chosen_timeframe,
                "status": "OFFLINE", "candle_status": "OFFLINE",
                "provider": "none", "price": None, "bid": None, "ask": None,
                "spread": None, "updated_at": None, "candles": [],
                "signal": no_setup("No market analysis was returned for this timeframe."),
            }
        else:
            data = dict(data)

    data["timeframe"] = chosen_timeframe
    data["requested_timeframe"] = timeframe
    data["selected_trade_timeframe"] = selected_timeframe
    data["timeframe_candidates"] = timeframe_candidates
    data["developing_zone_opportunities"] = _rank_developing_zone_opportunities(timeframe_candidates, limit=3)
    data["setup_capacity"] = batch.get("setup_capacity")
    data["liquidity_delivery"] = batch.get("liquidity_delivery")
    data["gci_context"] = batch.get("gci_context")
    if not scan_setups:
        data["signal"] = no_setup("Setup scan disabled for this request.")
        data["signal"]["signal_fresh"] = False

    # Preserve the v1 display-only FORMING -> CONFIRMED/INVALIDATED lifecycle.
    # It never enters setup history, notifications or demo execution by itself.
    if scan_setups and chosen_timeframe in {"5m", "15m", "1h", "4h"} and data.get("status") == "LIVE":
        higher_tf = {"5m": "15m", "15m": "1h", "1h": "4h"}.get(chosen_timeframe)
        higher_data = frames.get(higher_tf) if higher_tf else None
        higher_candles = higher_data.get("candles", []) if isinstance(higher_data, dict) else None
        signal_higher_candles = (
            completed_candles(higher_candles, higher_tf)
            if higher_tf and higher_candles is not None else higher_candles
        )
        forming_observation = evaluate_forming_candidate(
            data.get("candles") or [], symbol, chosen_timeframe,
            data.get("spread"), signal_higher_candles,
        )
        forming_signal = forming_observation.get("signal")
        if forming_signal:
            forming_signal = _require_live_spread(forming_signal, data)
            if forming_signal.get("candidate_side") not in {"BUY", "SELL"}:
                forming_signal = None

        signal_candles = completed_candles(data.get("candles") or [], chosen_timeframe)
        latest_completed_time = int(signal_candles[-1]["time"]) if signal_candles else None
        confirmed_signal = (
            data.get("signal")
            if isinstance(data.get("signal"), dict)
            and data["signal"].get("status") in {"BUY", "SELL"}
            else None
        )
        lifecycle = update_forming_lifecycle(
            symbol,
            chosen_timeframe,
            forming_observation.get("candle_time"),
            latest_completed_time,
            forming_signal,
            confirmed_signal,
        )
        if confirmed_signal:
            data["signal"]["setup_state"] = "CONFIRMED"
        elif lifecycle and lifecycle.get("status") in {"FORMING", "INVALIDATED"}:
            lifecycle_signal = dict(lifecycle.get("signal") or forming_signal or {})
            lifecycle_signal.update({
                "status": "NO SETUP",
                "side": "NO SETUP",
                "setup_state": lifecycle["status"],
                "candidate_side": lifecycle.get("side"),
                "entry": None,
                "stop_loss": None,
                "take_profits": [],
                "rr": None,
                "confidence": None,
                "trade_type": "NO TRADE",
                "signal_fresh": True,
                "signal_age_seconds": 0,
                "candidate_currently_valid": bool(lifecycle.get("candidate_currently_valid")),
            })
            if lifecycle["status"] == "INVALIDATED":
                lifecycle_signal["reasons"] = [
                    lifecycle.get("reason") or "The forming candidate expired without confirmation."
                ]
                lifecycle_signal["pending_conditions"] = []
                lifecycle_signal["invalidation"] = (
                    lifecycle.get("reason") or "The candle closed without a confirmed setup."
                )
            elif not lifecycle.get("candidate_currently_valid"):
                lifecycle_signal["reasons"] = [
                    lifecycle.get("reason") or "The preliminary pattern is no longer present."
                ]
                lifecycle_signal["pending_conditions"] = [
                    "The live candle is still open. Wait for the existing confirmation rules or candle close."
                ]
            data["signal"] = lifecycle_signal

    # Keep scanner timing and candle-age telemetry with the selected signal so
    # the background recorder can identify slow provider frames and stale bars.
    data["scanner_performance"] = {
        "provider_fetches": batch.get("provider_fetches"),
        "provider_fetch_timings_ms": batch.get("provider_fetch_timings_ms") or {},
        "provider_batch_fetch_elapsed_ms": batch.get("provider_batch_fetch_elapsed_ms"),
        "timeframe_analysis_timings_ms": batch.get("timeframe_analysis_timings_ms") or {},
        "market_batch_total_elapsed_ms": batch.get("market_batch_total_elapsed_ms"),
        "provider_errors": batch.get("provider_errors") or {},
    }
    _attach_completed_candle_diagnostics(data, chosen_timeframe)

    if data.get("status") in {"OFFLINE", "MARKET_CLOSED"} and not data.get("candles"):
        detail = (
            (batch.get("provider_errors") or {}).get(chosen_timeframe)
            or (data.get("signal") or {}).get("reasons", ["Market data unavailable."])[0]
        )
        return JSONResponse(status_code=503, content={
            **data,
            "detail": detail,
            "signal": data.get("signal") or no_setup(str(detail)),
        })
    return data

@app.get("/api/v1/research/{symbol}/history")
def research_historical_market(
    symbol: str,
    timeframe: str = Query("15m", pattern="^(5m|15m|30m|1h|4h)$"),
    start: int = Query(..., ge=0),
    end: int = Query(..., ge=0),
    page_size: int = Query(500, ge=50, le=1000),
):
    """Fetch provider-pure date-range candles for historical research only.

    This endpoint does not feed the live signal engine and never falls back to
    another provider. The response includes provider provenance and coverage.
    """
    from app.historical_market import fetch_historical_candles

    symbol = symbol.upper()
    if end <= start:
        raise HTTPException(status_code=400, detail="Historical start must be before end.")
    try:
        result = fetch_historical_candles(
            symbol, timeframe, start, end, page_size=page_size,
        )
        if not result["candles"]:
            raise HTTPException(
                status_code=422,
                detail="The configured provider returned no valid candles in the requested historical window.",
            )
        return result
    except MarketUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

