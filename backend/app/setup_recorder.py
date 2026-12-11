"""Background sampler that records setups without an open browser tab.

The service must remain running for continuous monitoring. On a sleeping/free
web service, polling pauses while the process is asleep; use an always-on worker
or scheduled worker for dependable 24/7 monitoring.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import logging
import os
from datetime import datetime, timezone
from time import perf_counter
from typing import Any

from app.setup_history import (
    SUPPORTED_SETUP_TIMEFRAMES,
    database_configured,
    normalize_setup_timeframe,
    record_setup,
    refresh_setup_outcomes,
)
from app.market_data_manager import SYMBOLS, _instrument_session_open

logger = logging.getLogger(__name__)
POLL_SECONDS = max(30, int(os.getenv("SETUP_RECORDER_INTERVAL_SECONDS", "30")))
NEWS_POLL_SECONDS = max(60, int(os.getenv("NEWS_MONITOR_INTERVAL_SECONDS", "300")))
try:
    _configured_scan_concurrency = int(os.getenv("SETUP_RECORDER_SCAN_CONCURRENCY", "2"))
except ValueError:
    _configured_scan_concurrency = 2
# Each instrument scan fans out across candle timeframes. Keep at most two
# instruments inside that pipeline on the small production CPU allocation.
# main.py and market.py apply additional per-batch and provider request caps.
SCAN_CONCURRENCY = max(1, min(2, _configured_scan_concurrency))
try:
    _configured_scan_timeout = int(os.getenv("SETUP_RECORDER_SCAN_TIMEOUT_SECONDS", "35"))
except ValueError:
    _configured_scan_timeout = 35
# A slow instrument must not hold the entire recorder cycle indefinitely.
# The executor thread may finish in the background, while other symbols continue.
SCAN_TIMEOUT_SECONDS = max(10, min(90, _configured_scan_timeout))
_SCAN_EXECUTOR = ThreadPoolExecutor(
    max_workers=SCAN_CONCURRENCY,
    thread_name_prefix="tradesight-market-scan",
)
# Signal analysis runs once per newly completed candle, not every quote poll.
_SCAN_TIMEFRAME_SECONDS = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400}
SCAN_CLOSE_GRACE_SECONDS = max(
    0, min(60, int(os.getenv("SETUP_RECORDER_CLOSE_GRACE_SECONDS", "10")))
)
_scan_scheduler_initialized = False
_last_scan_bucket_by_timeframe: dict[str, int] = {}
_last_poll_at: str | None = None
_last_poll_started_at: str | None = None
_last_poll_duration_seconds: float | None = None
_last_poll_cycles_completed = 0
_last_error: str | None = None
_recorded_last_poll = 0
_no_setup_last_poll = 0
_cooldown_skips_last_poll = 0
_signal_reasons_last_poll: dict[str, int] = {}
_demo_entry_statuses_last_poll: dict[str, int] = {}
_demo_entry_reasons_last_poll: dict[str, int] = {}
_scan_diagnostics_last_poll: list[dict[str, Any]] = []
_poll_progress: dict[str, Any] = {"symbol": None, "timeframe": None, "completed_scans": 0, "total_scans": 0, "started_at": None}
_task: asyncio.Task | None = None
_maintenance_task: asyncio.Task | None = None
_demo_batch_duration_seconds: float | None = None
_demo_management_task: asyncio.Task | None = None
_demo_management_duration_seconds: float | None = None
_demo_management_last_at: str | None = None
_demo_management_symbols: list[str] = []
_demo_management_last_error: str | None = None
_history_store_initialized = False
_demo_store_initialized = False
_last_store_init_attempt = 0.0
STORE_INIT_RETRY_SECONDS = 30.0
_news_last_poll_at: str | None = None
_news_last_success_at: str | None = None
_news_last_status: str = "NOT_STARTED"
_news_last_headline_count: int = 0
_news_last_notifications_delivered: int = 0
_news_last_error: str | None = None

# Outcome history is evaluated only when a new completed candle arrives.
# The signal scan still runs every recorder poll; this cache only prevents
# repeating identical PostgreSQL reads/writes for an unchanged closed candle.
_last_outcome_refresh_candle: dict[tuple[str, str], int] = {}
_TIMEFRAME_SECONDS = {"5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "4h": 14400}


def _latest_completed_candle_time(
    market_data: dict[str, Any],
    timeframe: str,
    now_ts: float | None = None,
) -> int | None:
    """Return the newest completed candle epoch, excluding still-forming bars."""
    from app.market import TIMEFRAME_SECONDS, candle_close_timestamp

    if timeframe not in TIMEFRAME_SECONDS:
        return None
    cutoff = datetime.now(timezone.utc).timestamp() if now_ts is None else now_ts
    completed: list[int] = []
    for candle in market_data.get("candles") or []:
        try:
            stamp = int(candle.get("time"))
            if (
                candle.get("closed") is not False
                and candle_close_timestamp(stamp, timeframe) <= cutoff
            ):
                completed.append(stamp)
        except (AttributeError, TypeError, ValueError, OverflowError):
            continue
    return max(completed) if completed else None


def _due_scan_timeframes(now_ts: float | None = None) -> list[str]:
    """Return only timeframes whose completed-candle bucket has advanced."""
    global _scan_scheduler_initialized

    now = datetime.now(timezone.utc).timestamp() if now_ts is None else float(now_ts)
    buckets = {
        timeframe: int(max(0.0, now - SCAN_CLOSE_GRACE_SECONDS) // seconds)
        for timeframe, seconds in _SCAN_TIMEFRAME_SECONDS.items()
    }
    if not _scan_scheduler_initialized:
        _last_scan_bucket_by_timeframe.update(buckets)
        _scan_scheduler_initialized = True
        return ["5m"]

    due: list[str] = []
    for timeframe, bucket in buckets.items():
        previous = _last_scan_bucket_by_timeframe.get(timeframe)
        if previous is None or bucket > previous:
            due.append(timeframe)
            _last_scan_bucket_by_timeframe[timeframe] = bucket
    return due


def recorder_status() -> dict[str, Any]:
    return {
        "enabled": database_configured(),
        "running": _task is not None and not _task.done(),
        "history_store_initialized": _history_store_initialized,
        "demo_store_initialized": _demo_store_initialized,
        "poll_interval_seconds": POLL_SECONDS,
        "scan_concurrency": SCAN_CONCURRENCY,
        "scan_timeout_seconds": SCAN_TIMEOUT_SECONDS,
        "scan_schedule": {
            "5m": "once per newly completed 5m candle",
            "15m": "once per newly completed 15m candle",
            "1h": "once per newly completed 1h candle",
            "4h": "once per newly completed 4h candle",
            "close_grace_seconds": SCAN_CLOSE_GRACE_SECONDS,
        },
        "demo_management": {
            "running": _demo_management_task is not None and not _demo_management_task.done(),
            "poll_interval_seconds": POLL_SECONDS,
            "last_poll_at": _demo_management_last_at,
            "last_duration_seconds": _demo_management_duration_seconds,
            "active_symbols": list(_demo_management_symbols),
            "last_error": _demo_management_last_error,
        },
        "last_poll_at": _last_poll_at,
        "last_poll_started_at": _last_poll_started_at,
        "last_poll_duration_seconds": _last_poll_duration_seconds,
        "demo_batch_duration_seconds": _demo_batch_duration_seconds,
        "poll_cycles_completed": _last_poll_cycles_completed,
        "last_error": _last_error,
        "recorded_last_poll": _recorded_last_poll,
        "no_setup_last_poll": _no_setup_last_poll,
        "cooldown_skips_last_poll": _cooldown_skips_last_poll,
        "signal_reasons_last_poll": dict(_signal_reasons_last_poll),
        "demo_entry_statuses_last_poll": dict(_demo_entry_statuses_last_poll),
        "demo_entry_reasons_last_poll": dict(_demo_entry_reasons_last_poll),
        "scan_diagnostics_last_poll": list(_scan_diagnostics_last_poll),
        "poll_progress": dict(_poll_progress),
        "news_monitor": {
            "enabled": database_configured(),
            "running": _maintenance_task is not None and not _maintenance_task.done(),
            "poll_interval_seconds": NEWS_POLL_SECONDS,
            "last_poll_at": _news_last_poll_at,
            "last_success_at": _news_last_success_at,
            "last_status": _news_last_status,
            "headline_count": _news_last_headline_count,
            "notifications_delivered": _news_last_notifications_delivered,
            "last_error": _news_last_error,
        },
        "note": "Monitoring runs on the server, not in the browser. A sleeping host pauses polling.",
    }


def _start_scan_batch(
    requests: list[tuple[str, str]],
    market_fn,
) -> dict[tuple[str, str], asyncio.Task]:
    """Start bounded market fetches while keeping downstream processing ordered.

    _poll_once awaits and processes each task in the original symbol/timeframe
    order. This allows provider requests to overlap without delaying an early
    result behind all other scans or racing the shared demo trade limit.
    """
    semaphore = asyncio.Semaphore(SCAN_CONCURRENCY)

    async def fetch_one(symbol: str, timeframe: str):
        async with semaphore:
            started = perf_counter()
            try:
                loop = asyncio.get_running_loop()
                future = loop.run_in_executor(
                    _SCAN_EXECUTOR, market_fn, symbol, timeframe, True
                )
                result = await asyncio.wait_for(future, timeout=SCAN_TIMEOUT_SECONDS)
                error = None
            except asyncio.TimeoutError:
                result = None
                error = TimeoutError(
                    f"Market scan timed out after {SCAN_TIMEOUT_SECONDS}s."
                )
                logger.warning(
                    "Scanner market request timed out: %s %s after %ss",
                    symbol, timeframe, SCAN_TIMEOUT_SECONDS,
                )
            except Exception as exc:
                result = None
                error = exc
            duration = round(perf_counter() - started, 2)
            _poll_progress.update({
                "last_fetched_symbol": symbol,
                "last_fetched_timeframe": timeframe,
                "fetched_scans": int(_poll_progress.get("fetched_scans", 0)) + 1,
            })
            return result, duration, error

    return {
        (symbol, timeframe): asyncio.create_task(fetch_one(symbol, timeframe))
        for symbol, timeframe in requests
    }


def _effective_scan_timeframe(result: dict[str, Any], requested_timeframe: str) -> str:
    """Prefer the scanner-selected trade timeframe, including native higher frames."""
    signal = result.get("signal") if isinstance(result.get("signal"), dict) else {}
    side = str(signal.get("status") or signal.get("side") or result.get("side") or "").upper()
    selected = (
        signal.get("trade_timeframe") or result.get("trade_timeframe")
        if side in {"BUY", "SELL"}
        else result.get("timeframe")
    )
    normalized = normalize_setup_timeframe(selected or requested_timeframe)
    if normalized not in SUPPORTED_SETUP_TIMEFRAMES:
        return normalize_setup_timeframe(requested_timeframe)
    return normalized


async def _persist_scan_result(
    symbol: str,
    timeframe: str,
    scan_task: asyncio.Task,
    semaphore: asyncio.Semaphore,
):
    """Persist completed scans concurrently before their ordered demo evaluation."""
    result, scan_duration, scan_error = await scan_task
    if scan_error is not None or not isinstance(result, dict):
        return result, scan_duration, scan_error, False, 0.0

    effective_timeframe = _effective_scan_timeframe(result, timeframe)
    started = perf_counter()
    try:
        async with semaphore:
            inserted = await asyncio.to_thread(record_setup, symbol, effective_timeframe, result)
        persist_error = None
    except Exception as exc:
        inserted = False
        persist_error = exc
        logger.warning(
            "Setup persistence task failed for %s %s: %s",
            symbol, timeframe, type(exc).__name__,
        )
    return result, scan_duration, persist_error, bool(inserted), round(perf_counter() - started, 2)


async def _refresh_outcomes_bounded(
    symbol: str,
    timeframe: str,
    result: dict[str, Any],
    semaphore: asyncio.Semaphore,
) -> tuple[float, bool]:
    """Refresh outcomes once per new completed candle, with bounded DB concurrency."""
    started = perf_counter()
    succeeded = False
    try:
        async with semaphore:
            await asyncio.to_thread(refresh_setup_outcomes, symbol, timeframe, result)
        succeeded = True
    except Exception as exc:
        logger.warning(
            "Setup outcome refresh unavailable for %s %s: %s",
            symbol, timeframe, type(exc).__name__,
        )
    return round(perf_counter() - started, 2), succeeded


async def _poll_once(scan_timeframes: list[str] | None = None) -> None:
    global _last_poll_at, _last_poll_started_at, _last_poll_duration_seconds
    global _last_poll_cycles_completed, _last_error, _recorded_last_poll, _poll_progress
    global _no_setup_last_poll, _cooldown_skips_last_poll, _signal_reasons_last_poll
    global _demo_entry_statuses_last_poll, _demo_entry_reasons_last_poll
    global _scan_diagnostics_last_poll, _demo_batch_duration_seconds
    from app.main import (
        clear_scanner_market_batch_cache,
        scanner_demo_management_market,
        scanner_market,
    )
    from app.demo_trading import (
        get_demo_management_symbols,
        process_demo_market_batch,
    )

    poll_started = datetime.now(timezone.utc)
    _last_poll_started_at = poll_started.isoformat()
    recorded = 0
    no_setup = 0
    cooldown_skips = 0
    signal_reasons: dict[str, int] = {}
    demo_entry_statuses: dict[str, int] = {}
    demo_entry_reasons: dict[str, int] = {}
    scan_diagnostics: list[dict[str, Any]] = []
    errors: list[str] = []
    # Candle scans are run only for timeframes with a newly completed bar.
    # Open-position and pending-entry management has its own 30-second loop.
    requested_timeframes = ["5m"] if scan_timeframes is None else scan_timeframes
    timeframes = [
        timeframe for timeframe in requested_timeframes
        if timeframe in _SCAN_TIMEFRAME_SECONDS
    ]
    if not timeframes:
        return
    symbols = tuple(symbol for symbol in SYMBOLS if _instrument_session_open(symbol))
    _poll_progress = {"phase": "FETCHING", "symbol": None, "timeframe": None, "completed_scans": 0, "fetched_scans": 0, "total_scans": len(symbols) * len(timeframes), "started_at": poll_started.isoformat()}
    scan_requests = [(symbol, timeframe) for symbol in symbols for timeframe in timeframes]
    logger.info(
        "Scanner poll started: symbols=%s timeframes=%s concurrency=%s",
        len(symbols), ",".join(timeframes), SCAN_CONCURRENCY,
    )
    # A poll can request multiple trigger frames, but those frames are all
    # evaluated from one scanner snapshot per instrument. Invalidate only the
    # scanner cache here; public chart requests retain their independent cache.
    clear_scanner_market_batch_cache()
    scan_tasks = _start_scan_batch(scan_requests, scanner_market)
    # Persist each result as soon as its fetch finishes. These writes can overlap
    # while demo entry processing below remains strictly ordered and sequential.
    persistence_semaphore = asyncio.Semaphore(2)
    persist_tasks = {
        key: asyncio.create_task(
            _persist_scan_result(key[0], key[1], task, persistence_semaphore)
        )
        for key, task in scan_tasks.items()
    }
    outcome_semaphore = asyncio.Semaphore(2)
    outcome_tasks: list[tuple[dict[str, Any], asyncio.Task, tuple[str, str], int]] = []
    demo_batch_items: list[tuple[str, str, dict[str, Any], bool]] = []
    demo_diagnostic_pairs: list[tuple[dict[str, Any], dict[str, Any], str, str]] = []
    candle_management_symbols: set[str] = set()
    processed_selected_setups: set[tuple[str, str, str, str]] = set()
    _poll_progress.update({"phase": "SCANNING_AND_PROCESSING", "symbol": None, "timeframe": None})
    for symbol in symbols:
        for timeframe in timeframes:
            _poll_progress.update({"symbol": symbol, "timeframe": timeframe})
            scan_duration = None
            try:
                # Evaluate each scheduled symbol/timeframe scan. Persisted signal-key
                # uniqueness prevents duplicate alerts while allowing new setups
                # across candles and timeframes without a symbol-wide cooldown.
                scan_setups = True
                result, scan_duration, scan_error, was_recorded, persist_duration = await persist_tasks[(symbol, timeframe)]
                if scan_error is not None:
                    raise scan_error
                if isinstance(result, dict):
                    if timeframe == "5m":
                        candle_management_symbols.add(symbol)
                    effective_timeframe = _effective_scan_timeframe(result, timeframe)
                    recorded += int(was_recorded)
                    # Persist the exact scanner signal before demo evaluation.
                    signal_data = result.get("signal") if isinstance(result.get("signal"), dict) else {}
                    signal_status = signal_data.get("status") or signal_data.get("side") or result.get("side")
                    normalized_signal_status = str(signal_status or "").upper()
                    if normalized_signal_status in {"BUY", "SELL"}:
                        signal_candle = str(
                            signal_data.get("signal_time")
                            or signal_data.get("last_completed_candle_time")
                            or result.get("last_completed_candle_time")
                            or ""
                        )
                        selected_key = (symbol, effective_timeframe, normalized_signal_status, signal_candle)
                        if selected_key in processed_selected_setups:
                            continue
                        processed_selected_setups.add(selected_key)
                    if scan_setups and normalized_signal_status not in ("BUY", "SELL"):
                        no_setup += 1
                        reasons = signal_data.get("reasons") or result.get("reasons") or []
                        if not reasons:
                            reasons = [f"NO_SETUP_STATUS:{signal_status or 'UNKNOWN'}"]
                        for reason in reasons:
                            reason_key = str(reason)[:180]
                            signal_reasons[reason_key] = signal_reasons.get(reason_key, 0) + 1
                        logger.info("Scanner NO SETUP: %s %s signal=%s reasons=%s", symbol, effective_timeframe, signal_status, reasons)

                    # Demo execution is collected and processed in one bounded DB
                    # connection after all scan results have been persisted.
                    signal_age = signal_data.get("signal_age_seconds")
                    diagnostic = {
                        "symbol": symbol,
                        "requested_timeframe": timeframe,
                        "timeframe": effective_timeframe,
                        "selected_trade_timeframe": (
                            signal_data.get("trade_timeframe")
                            or result.get("trade_timeframe")
                            or effective_timeframe
                        ),
                        "provider": str(result.get("provider") or "unknown")[:80],
                        "market_status": str(result.get("candle_status") or result.get("status") or "UNKNOWN")[:40],
                        "signal_status": str(signal_status or "UNKNOWN")[:40],
                        "signal_fresh": signal_data.get("signal_fresh"),
                        "signal_age_seconds": signal_age if isinstance(signal_age, (int, float)) else None,
                        "last_completed_candle_time": (
                            signal_data.get("last_completed_candle_time")
                            or result.get("last_completed_candle_time")
                        ),
                        "last_completed_candle_age_seconds": (
                            signal_data.get("last_completed_candle_age_seconds")
                            if signal_data.get("last_completed_candle_age_seconds") is not None
                            else result.get("last_completed_candle_age_seconds")
                        ),
                        "scanner_performance": result.get("scanner_performance") or {},
                        "demo_status": "BATCH_PENDING",
                        "demo_reason": "Waiting for shared demo batch processing.",
                        "scan_duration_seconds": scan_duration,
                        "setup_persist_duration_seconds": persist_duration,
                        "demo_processing_duration_seconds": None,
                        "outcome_refresh_duration_seconds": None,
                    }
                    scan_diagnostics.append(diagnostic)
                    if normalized_signal_status in {"BUY", "SELL"}:
                        demo_batch_items.append((symbol, effective_timeframe, result, scan_setups))
                        demo_diagnostic_pairs.append((result, diagnostic, symbol, effective_timeframe))
                    else:
                        diagnostic.update(
                            demo_status="SKIPPED_NO_CONFIRMED_SETUP",
                            demo_reason="No persisted BUY/SELL setup; open trades are managed by the independent quote loop.",
                        )
                    outcome_candle_time = _latest_completed_candle_time(result, effective_timeframe)
                    outcome_key = (symbol, effective_timeframe)
                    if outcome_candle_time is None:
                        diagnostic["outcome_refresh_status"] = "NO_COMPLETED_CANDLE"
                        diagnostic["outcome_refresh_duration_seconds"] = 0.0
                    elif (
                        not was_recorded
                        and _last_outcome_refresh_candle.get(outcome_key) == outcome_candle_time
                    ):
                        diagnostic["outcome_refresh_status"] = "UNCHANGED_COMPLETED_CANDLE"
                        diagnostic["outcome_refresh_duration_seconds"] = 0.0
                    else:
                        diagnostic["outcome_refresh_status"] = "PENDING"
                        outcome_tasks.append((
                            diagnostic,
                            asyncio.create_task(
                                _refresh_outcomes_bounded(
                                    symbol, effective_timeframe, result, outcome_semaphore
                                )
                            ),
                            outcome_key,
                            outcome_candle_time,
                        ))
                else:
                    # market() returns a JSONResponse for provider failures.
                    # Do not silently omit that instrument from diagnostics.
                    response_code = getattr(result, "status_code", None)
                    response_payload: dict[str, Any] = {}
                    response_body = getattr(result, "body", None)
                    if isinstance(response_body, (bytes, bytearray)):
                        try:
                            decoded = json.loads(response_body.decode("utf-8"))
                            if isinstance(decoded, dict):
                                response_payload = decoded
                        except (UnicodeDecodeError, ValueError, TypeError):
                            pass
                    response_status = str(response_payload.get("status") or "OFFLINE")[:40]
                    response_signal = response_payload.get("signal") if isinstance(response_payload.get("signal"), dict) else {}
                    response_reasons = response_signal.get("reasons") if isinstance(response_signal.get("reasons"), list) else []
                    detail = response_payload.get("detail") or (response_reasons[0] if response_reasons else None)
                    reason = (
                        f"Market endpoint returned HTTP {response_code} ({response_status}): {detail}"
                        if response_code is not None and detail
                        else f"Market endpoint returned HTTP {response_code} ({response_status}) without market data."
                        if response_code is not None
                        else f"Market endpoint returned {type(result).__name__} without market data."
                    )
                    no_setup += 1
                    reason_key = reason[:180]
                    signal_reasons[reason_key] = signal_reasons.get(reason_key, 0) + 1
                    errors.append(f"{symbol} {timeframe}: {reason[:150]}")
                    diagnostic = {
                        "symbol": symbol,
                        "timeframe": timeframe,
                        "provider": str(response_payload.get("provider") or "unknown")[:80],
                        "market_status": response_status,
                        "signal_status": "NO SETUP",
                        "signal_fresh": False,
                        "signal_age_seconds": None,
                        "last_completed_candle_time": None,
                        "demo_status": "BATCH_PENDING",
                        "demo_reason": "Candle scan unavailable; checking open positions with the independent tick tracker.",
                        "scan_duration_seconds": scan_duration,
                        "setup_persist_duration_seconds": persist_duration,
                        "demo_processing_duration_seconds": None,
                        "outcome_refresh_duration_seconds": None,
                    }
                    diagnostic.update(
                        demo_status="SKIPPED_SCAN_UNAVAILABLE",
                        demo_reason="Candle scan failed; independent quote management remains active.",
                    )
                    scan_diagnostics.append(diagnostic)
                    logger.warning("Scanner market response unavailable: %s %s %s", symbol, timeframe, reason)
            except Exception as exc:  # keep one provider failure from stopping all monitoring
                error_text = str(exc)[:180] or type(exc).__name__
                reason = f"Scanner request failed: {error_text}"
                logger.warning(
                    "Setup recorder poll failed for %s %s: %s",
                    symbol, timeframe, error_text,
                )
                errors.append(f"{symbol} {timeframe}: {error_text}")
                no_setup += 1
                reason_key = reason[:180]
                signal_reasons[reason_key] = signal_reasons.get(reason_key, 0) + 1
                diagnostic = {
                    "symbol": symbol,
                    "timeframe": timeframe,
                    "provider": "unknown",
                    "market_status": "OFFLINE",
                    "signal_status": "SCAN ERROR",
                    "signal_fresh": False,
                    "signal_age_seconds": None,
                    "last_completed_candle_time": None,
                    "last_completed_candle_age_seconds": None,
                    "error": error_text,
                    "scan_duration_seconds": scan_duration,
                    "scan_timeout_seconds": SCAN_TIMEOUT_SECONDS,
                    "demo_status": "BATCH_PENDING",
                    "demo_reason": "Candle scan failed; only existing positions may be managed from an independent fresh tick.",
                    "setup_persist_duration_seconds": 0.0,
                    "demo_processing_duration_seconds": None,
                    "outcome_refresh_duration_seconds": 0.0,
                }
                diagnostic.update(
                    demo_status="SKIPPED_SCAN_UNAVAILABLE",
                    demo_reason="Candle scan failed; independent quote management remains active.",
                )
                scan_diagnostics.append(diagnostic)
            finally:
                _poll_progress["completed_scans"] = int(_poll_progress["completed_scans"]) + 1
    # Reuse the completed 5m candles already fetched by this scan for any
    # currently active demo symbols. This preserves TP/SL candle catch-up
    # without running demo/database logic across all eleven instruments.
    if "5m" in timeframes and candle_management_symbols:
        try:
            active_symbols = await asyncio.to_thread(get_demo_management_symbols)
            for active_symbol in active_symbols:
                if active_symbol not in candle_management_symbols:
                    continue
                market_data = scanner_demo_management_market(active_symbol)
                if not isinstance(market_data, dict):
                    continue
                diagnostic = {
                    "symbol": active_symbol,
                    "timeframe": "5m",
                    "provider": str(market_data.get("provider") or "unknown")[:80],
                    "market_status": str(market_data.get("status") or "UNKNOWN")[:40],
                    "signal_status": "POSITION MANAGEMENT",
                    "signal_fresh": None,
                    "signal_age_seconds": None,
                    "demo_status": "BATCH_PENDING",
                    "demo_reason": "Catching up active position outcomes from completed 5m candles.",
                    "scan_duration_seconds": 0.0,
                    "setup_persist_duration_seconds": 0.0,
                    "demo_processing_duration_seconds": None,
                    "outcome_refresh_duration_seconds": 0.0,
                }
                scan_diagnostics.append(diagnostic)
                demo_batch_items.append((active_symbol, "5m", market_data, False))
                demo_diagnostic_pairs.append((market_data, diagnostic, active_symbol, "5m"))
        except Exception as exc:
            errors.append(f"demo active-symbol lookup: {type(exc).__name__}")
            logger.warning("Unable to load active demo symbols for candle outcome catch-up: %s", type(exc).__name__)

    _poll_progress.update({"phase": "DEMO_BATCH", "symbol": None, "timeframe": None})
    if demo_batch_items:
        batch_started = perf_counter()
        try:
            batch_metrics = await asyncio.to_thread(process_demo_market_batch, demo_batch_items)
            _demo_batch_duration_seconds = float(batch_metrics.get("duration_seconds") or (perf_counter() - batch_started))
            item_durations = batch_metrics.get("item_durations_seconds") or []
        except Exception as batch_exc:
            _demo_batch_duration_seconds = round(perf_counter() - batch_started, 3)
            item_durations = []
            errors.append(f"demo batch: {type(batch_exc).__name__}")
            for result, _, _, _ in demo_diagnostic_pairs:
                result["demo_entry_diagnostics"] = {
                    "status": "ERROR",
                    "reason": "Demo storage or execution processing is temporarily unavailable.",
                }

        for index, (result, diagnostic, symbol, timeframe) in enumerate(demo_diagnostic_pairs):
            demo_diagnostics = result.get("demo_entry_diagnostics") or {}
            demo_status = str(demo_diagnostics.get("status") or "NOT_REPORTED")[:80]
            demo_reason = str(demo_diagnostics.get("reason") or "No demo-entry reason reported.")[:180]
            demo_duration = item_durations[index] if index < len(item_durations) else None
            diagnostic.update({
                "demo_status": demo_status,
                "demo_reason": demo_reason,
                "demo_processing_duration_seconds": demo_duration,
            })
            demo_entry_statuses[demo_status] = demo_entry_statuses.get(demo_status, 0) + 1
            demo_entry_reasons[demo_reason] = demo_entry_reasons.get(demo_reason, 0) + 1
            if demo_status == "ERROR":
                errors.append(f"demo {symbol} {timeframe}: processing error")

    if outcome_tasks:
        refresh_results = await asyncio.gather(
            *(task for _, task, _, _ in outcome_tasks),
            return_exceptions=True,
        )
        for (diagnostic, _, outcome_key, candle_time), refresh_result in zip(
            outcome_tasks, refresh_results
        ):
            if (
                isinstance(refresh_result, tuple)
                and len(refresh_result) == 2
                and isinstance(refresh_result[0], (int, float))
            ):
                duration, succeeded = refresh_result
                diagnostic["outcome_refresh_duration_seconds"] = duration
                diagnostic["outcome_refresh_status"] = "REFRESHED" if succeeded else "ERROR"
                if succeeded:
                    _last_outcome_refresh_candle[outcome_key] = candle_time
            else:
                diagnostic["outcome_refresh_duration_seconds"] = None
                diagnostic["outcome_refresh_status"] = "ERROR"

    _poll_progress.update({"phase": "COMPLETE", "symbol": None, "timeframe": None, "fetched_scans": len(scan_tasks)})
    poll_finished = datetime.now(timezone.utc)
    _last_poll_at = poll_finished.isoformat()
    _last_poll_duration_seconds = round((poll_finished - poll_started).total_seconds(), 2)
    _last_poll_cycles_completed += 1
    _recorded_last_poll = recorded
    _no_setup_last_poll = no_setup
    _cooldown_skips_last_poll = cooldown_skips
    _signal_reasons_last_poll = dict(sorted(signal_reasons.items(), key=lambda item: item[1], reverse=True)[:20])
    _demo_entry_statuses_last_poll = dict(sorted(demo_entry_statuses.items(), key=lambda item: item[1], reverse=True))
    _demo_entry_reasons_last_poll = dict(sorted(demo_entry_reasons.items(), key=lambda item: item[1], reverse=True)[:20])
    _scan_diagnostics_last_poll = scan_diagnostics[-60:]
    logger.info("Scanner poll summary: scans=%s no_setup=%s cooldown_skips=%s recorded=%s reason_counts=%s", _poll_progress["total_scans"], no_setup, cooldown_skips, recorded, _signal_reasons_last_poll)
    _last_error = "; ".join(errors[:3]) if errors else None


async def _initialize_stores_if_needed() -> None:
    """Retry transient database initialization without disabling live scanning."""
    global _history_store_initialized, _demo_store_initialized, _last_store_init_attempt
    if not database_configured() or (_history_store_initialized and _demo_store_initialized):
        return
    now = perf_counter()
    if now - _last_store_init_attempt < STORE_INIT_RETRY_SECONDS:
        return
    _last_store_init_attempt = now

    if not _history_store_initialized:
        try:
            from app.setup_history import initialize_history_store
            await asyncio.to_thread(initialize_history_store)
            _history_store_initialized = True
            logger.info("SETUP_HISTORY_STORE_READY")
        except Exception:
            logger.exception("Setup history store initialization failed; live scanning will continue and initialization will retry.")

    if _history_store_initialized and not _demo_store_initialized:
        try:
            from app.demo_trading import initialize_demo_store
            await asyncio.to_thread(initialize_demo_store)
            _demo_store_initialized = True
            logger.info("DEMO_STORE_READY")
        except Exception:
            logger.exception("Demo store initialization failed; setup scanning will continue and demo initialization will retry.")


async def _demo_management_loop() -> None:
    """Manage open demo positions and queued entries from fresh tracked quotes."""
    global _demo_management_duration_seconds, _demo_management_last_at
    global _demo_management_symbols, _demo_management_last_error

    from app.demo_trading import process_demo_quote_management_batch

    while True:
        cycle_started = perf_counter()
        try:
            metrics = await asyncio.to_thread(process_demo_quote_management_batch)
            _demo_management_duration_seconds = float(
                metrics.get("duration_seconds") or (perf_counter() - cycle_started)
            )
            _demo_management_symbols = list(metrics.get("symbols") or [])
            _demo_management_last_error = None
        except Exception as exc:
            _demo_management_duration_seconds = round(perf_counter() - cycle_started, 3)
            _demo_management_last_error = str(exc)[:180] or type(exc).__name__
            logger.exception("Independent demo quote-management cycle failed.")
        _demo_management_last_at = datetime.now(timezone.utc).isoformat()
        remaining = POLL_SECONDS - (perf_counter() - cycle_started)
        await asyncio.sleep(max(0.0, remaining))


async def _run() -> None:
    global _last_error, _maintenance_task, _demo_management_task
    await _initialize_stores_if_needed()
    if _maintenance_task is None or _maintenance_task.done():
        _maintenance_task = asyncio.create_task(
            _maintenance_loop(), name="goldsight-background-maintenance"
        )
    if _demo_management_task is None or _demo_management_task.done():
        _demo_management_task = asyncio.create_task(
            _demo_management_loop(), name="goldsight-demo-quote-management"
        )

    # Wake on the 30-second cadence but analyze candles only when their close
    # bucket advances. Slow scans cannot block the independent quote worker.
    while True:
        cycle_started = perf_counter()
        try:
            await _initialize_stores_if_needed()
            due_timeframes = _due_scan_timeframes()
            if due_timeframes:
                await _poll_once(scan_timeframes=due_timeframes)
        except Exception:
            logger.exception("Unexpected setup recorder loop error")
            _last_error = "Unexpected polling error; check backend logs."
        remaining = POLL_SECONDS - (perf_counter() - cycle_started)
        await asyncio.sleep(max(0.0, remaining))


async def _maintenance_loop() -> None:
    """Run news and notification work away from the time-sensitive market scan."""
    global _news_last_poll_at, _news_last_success_at, _news_last_status
    global _news_last_headline_count, _news_last_notifications_delivered, _news_last_error
    startup_recovery_complete = False

    while True:
        try:
            if _history_store_initialized and not startup_recovery_complete:
                try:
                    from app.push_notifications import (
                        retry_pending_setup_notifications,
                        retry_pending_trade_outcome_notifications,
                    )
                    recovered_setups = await asyncio.to_thread(retry_pending_setup_notifications, 100)
                    recovered_outcomes = await asyncio.to_thread(retry_pending_trade_outcome_notifications, 100)
                    if recovered_setups or recovered_outcomes:
                        logger.info(
                            "Restart recovery delivered pending notifications: setups=%s outcomes=%s",
                            recovered_setups, recovered_outcomes,
                        )
                except Exception:
                    logger.exception("Startup recovery of pending notifications failed.")
                startup_recovery_complete = True

            if _history_store_initialized:
                try:
                    from app.push_notifications import (
                        retry_pending_setup_notifications,
                        retry_pending_trade_outcome_notifications,
                    )
                    retried = await asyncio.to_thread(retry_pending_setup_notifications, 30)
                    outcome_retried = await asyncio.to_thread(retry_pending_trade_outcome_notifications, 50)
                    if retried or outcome_retried:
                        logger.info(
                            "Delivered pending notifications: setups=%s outcomes=%s",
                            retried, outcome_retried,
                        )
                except Exception:
                    logger.exception("Pending notification retry failed.")

            _news_last_poll_at = datetime.now(timezone.utc).isoformat()
            _news_last_notifications_delivered = 0
            try:
                from app.fundamentals import get_fundamental_news
                news = await asyncio.to_thread(get_fundamental_news, 100, True)
                _news_last_status = str(news.get("status") or "UNKNOWN")
                _news_last_headline_count = len(news.get("items") or [])
                if news.get("status") == "LIVE":
                    _news_last_success_at = _news_last_poll_at
                    _news_last_error = None
                    if _history_store_initialized:
                        from app.push_notifications import send_news_notification
                        for item in news.get("items", []):
                            try:
                                delivered = await asyncio.to_thread(send_news_notification, item)
                                _news_last_notifications_delivered += int(delivered or 0)
                            except Exception as exc:
                                logger.exception("News push delivery failed for headline %s", item.get("id"))
                                _news_last_error = str(exc)[:180]
                else:
                    _news_last_error = "News fetch returned no live headlines."
                    logger.warning(
                        "News monitor poll status=%s headline_count=%s",
                        _news_last_status, _news_last_headline_count,
                    )
            except Exception as exc:
                _news_last_status = "ERROR"
                _news_last_error = str(exc)[:180]
                logger.exception("News notification polling failed")
        except Exception:
            logger.exception("Unexpected background maintenance error")
        await asyncio.sleep(NEWS_POLL_SECONDS)


async def start_recorder() -> None:
    """Start scanning immediately; retry storage initialization in the task."""
    global _task
    if _task is None or _task.done():
        _task = asyncio.create_task(_run(), name="goldsight-setup-recorder")
        logger.info(
            "SETUP_RECORDER_TASK_STARTED database_configured=%s",
            database_configured(),
        )


async def stop_recorder() -> None:
    global _task, _maintenance_task, _demo_management_task
    if _task is not None:
        _task.cancel()
        try:
            await _task
        except asyncio.CancelledError:
            pass
        _task = None
    if _maintenance_task is not None:
        _maintenance_task.cancel()
        try:
            await _maintenance_task
        except asyncio.CancelledError:
            pass
        _maintenance_task = None
    if _demo_management_task is not None:
        _demo_management_task.cancel()
        try:
            await _demo_management_task
        except asyncio.CancelledError:
            pass
        _demo_management_task = None
