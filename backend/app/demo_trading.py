"""Persistent broker-aware paper-trading account; never places broker orders."""
from __future__ import annotations
import json
import logging
import math
import os
import re
import uuid
from contextlib import nullcontext
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from typing import Any
import psycopg
from psycopg.rows import dict_row
from app.setup_history import database_configured, _database_url, same_provider_source

STARTING_BALANCE = 300_000.0
LEGACY_DEVICE_ID = "__legacy__"
V1_CLEAN_HISTORY_MIGRATION_ID = "tradesight-v1-separated-ledgers-clean-start-2026-12-10"
RISK_FRACTION = 0.01
DEFAULT_RISK_PCT = RISK_FRACTION * 100
MIN_RISK_PCT = 0.25
MAX_RISK_PCT = 5.0
MAX_OPEN_TRADES = 3
MIN_OPEN_TRADES = 1
MAX_MARGIN_UTILIZATION = 0.50
MAX_TOTAL_OPEN_RISK_PCT = 10.0
MAX_ENTRY_DRIFT_R = 0.20

# User-selected fixed demo volumes. Every fixed volume still has to pass
# the account risk-budget and 50% margin-utilization checks before entry.
DEMO_FIXED_LOTS = {
    "XAUUSD": 0.01,
    "BTCUSD": 0.03,
    "EURUSD": 0.08,
    "GBPUSD": 0.08,
}
# Other supported Forex pairs are sized dynamically from the account risk setting.
DEMO_DYNAMIC_SYMBOLS = (
    "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "NZDUSD", "EURGBP",
)
DEMO_SUPPORTED_SYMBOLS = frozenset(DEMO_FIXED_LOTS) | frozenset(DEMO_DYNAMIC_SYMBOLS)
DEMO_MIN_DYNAMIC_LOT = 0.01
DEMO_MAX_DYNAMIC_LOT = 1000.0
DEMO_VOLUME_STEP = 0.01

logger = logging.getLogger(__name__)

_DEVICE_ID_PATTERN = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")


def normalize_demo_device_id(value: Any) -> str:
    """Accept only canonical UUID device identifiers supplied by the V1 client."""
    if not isinstance(value, str) or not _DEVICE_ID_PATTERN.fullmatch(value.lower()):
        raise ValueError("A valid TradeSight device identifier is required.")
    return str(uuid.UUID(value))


def _set_device_scope(conn, device_id: str) -> None:
    """Set the transaction-local tenant used by PostgreSQL row-level security."""
    conn.execute("SELECT set_config('tradesight.device_id', %s, true)", (device_id,))


def _register_demo_device(conn, device_id: str) -> None:
    conn.execute(
        """INSERT INTO goldsight_demo_devices (device_id, created_at, last_seen_at)
           VALUES (%s, NOW(), NOW())
           ON CONFLICT (device_id) DO UPDATE SET last_seen_at=EXCLUDED.last_seen_at""",
        (device_id,),
    )


def _claim_legacy_demo_account(conn, device_id: str) -> bool:
    """Move the former singleton V1 ledger to the first upgraded installation only."""
    device_id = normalize_demo_device_id(device_id)
    _set_device_scope(conn, LEGACY_DEVICE_ID)
    legacy = conn.execute(
        "SELECT 1 FROM goldsight_demo_account WHERE id=1 AND device_id=%s FOR UPDATE",
        (LEGACY_DEVICE_ID,),
    ).fetchone()
    if not legacy:
        _set_device_scope(conn, device_id)
        return False
    conn.execute("SELECT set_config('tradesight.claim_target', %s, true)", (device_id,))
    for table in (
        "goldsight_demo_trades",
        "goldsight_demo_pending_orders",
        "goldsight_demo_trade_events",
        "goldsight_demo_account",
    ):
        conn.execute(f"UPDATE {table} SET device_id=%s WHERE device_id=%s", (device_id, LEGACY_DEVICE_ID))
    conn.execute("UPDATE goldsight_demo_devices SET device_id=%s WHERE device_id=%s", (device_id, LEGACY_DEVICE_ID))
    _register_demo_device(conn, device_id)
    conn.execute("SELECT set_config('tradesight.claim_target', '', true)")
    _set_device_scope(conn, device_id)
    return True


def _has_margin_capacity(balance: float, used_margin: float, new_margin: float) -> bool:
    """Keep total used margin at or below half of demo equity."""
    values = (balance, used_margin, new_margin)
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) for value in values):
        return False
    if balance <= 0 or used_margin < 0 or new_margin < 0:
        return False
    margin_limit = balance * MAX_MARGIN_UTILIZATION
    return used_margin + new_margin <= margin_limit + 1e-8


def _signal_matches_latest_bar(signal_time: str | None, bar_time: int) -> bool:
    """Reject stale signals unless they were generated from this exact closed bar."""
    if not isinstance(signal_time, str) or not signal_time.strip():
        return False
    try:
        parsed = datetime.fromisoformat(signal_time.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return int(parsed.timestamp()) == int(bar_time)
    except (TypeError, ValueError, OverflowError):
        return False


def _candle_started_after_trade_open(candle_open_time: int, opened_at: Any) -> bool:
    """Only use bars that began at or after the simulated position was opened."""
    try:
        opened = opened_at
        if isinstance(opened, str):
            opened = datetime.fromisoformat(opened.replace("Z", "+00:00"))
        if not isinstance(opened, datetime):
            return False
        if opened.tzinfo is None:
            opened = opened.replace(tzinfo=timezone.utc)
        return int(candle_open_time) >= int(opened.timestamp())
    except (TypeError, ValueError, OverflowError):
        return False


def _demo_timeframe_can_manage(trade_timeframe: str, candle_timeframe: str) -> bool:
    """A trade may be managed by equal or finer completed candles, never coarser ones."""
    from app.market import TIMEFRAME_SECONDS

    trade_seconds = TIMEFRAME_SECONDS.get(str(trade_timeframe))
    candle_seconds = TIMEFRAME_SECONDS.get(str(candle_timeframe))
    return bool(
        isinstance(trade_seconds, (int, float))
        and isinstance(candle_seconds, (int, float))
        and candle_seconds <= trade_seconds
    )


def _demo_history_target_indices(trade: dict[str, Any]) -> set[int]:
    """Recover 0-based TP indices already recorded by this trade's exact setup."""
    raw = trade.get("setup_targets_hit") or []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError, json.JSONDecodeError):
            raw = []
    indices: set[int] = set()
    if isinstance(raw, (list, tuple, set)):
        for value in raw:
            try:
                index = int(value)
            except (TypeError, ValueError, OverflowError):
                continue
            if index in {0, 1, 2, 3}:
                indices.add(index)
    try:
        reached = int(trade.get("setup_reached_target") or 0)
    except (TypeError, ValueError, OverflowError):
        reached = 0
    if 1 <= reached <= 4:
        indices.update(range(reached))
    status = str(trade.get("setup_status") or "").upper()
    if status in {"TP1_HIT", "TP2_HIT", "TP3_HIT", "TP4_HIT"}:
        indices.update(range(int(status[2])))
    return indices


def _demo_quote_level_crossed(previous: Any, current: Any, level: float, side: str, kind: str) -> bool:
    """Detect TP/SL crossing between successive same-provider quotes."""
    try:
        previous_price, current_price = float(previous), float(current)
    except (TypeError, ValueError, OverflowError):
        return False
    if not all(math.isfinite(value) and value > 0 for value in (previous_price, current_price, level)):
        return False
    if previous_price == current_price:
        return False
    if kind == "TP":
        return previous_price < level <= current_price if side == "BUY" else previous_price > level >= current_price
    if kind == "SL":
        return previous_price > level >= current_price if side == "BUY" else previous_price < level <= current_price
    return False



def _demo_signal_key(symbol: str, timeframe: str, side: str, signal_time: str) -> str:
    """Build the same canonical UTC key used by Setup History."""
    parsed = datetime.fromisoformat(str(signal_time).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    normalized = parsed.astimezone(timezone.utc).isoformat()
    return f"{symbol}:{timeframe}:{str(side).upper()}:{normalized}"


def _saved_setup_matches(conn, key: str, symbol: str, timeframe: str, side: str,
                         entry: Any, stop_loss: Any, take_profit: Any) -> bool:
    """Only permit demo entries whose exact levels are already persisted in Setup History."""
    row = conn.execute(
        """SELECT entry, stop_loss, take_profits
           FROM goldsight_setup_history
           WHERE signal_key=%s AND symbol=%s AND timeframe=%s AND side=%s""",
        (key, symbol, timeframe, side),
    ).fetchone()
    if not row:
        return False
    try:
        saved_targets = row["take_profits"]
        if isinstance(saved_targets, str):
            saved_targets = json.loads(saved_targets)
        return (
            math.isclose(float(row["entry"]), float(entry), rel_tol=1e-9, abs_tol=1e-8)
            and math.isclose(float(row["stop_loss"]), float(stop_loss), rel_tol=1e-9, abs_tol=1e-8)
            and isinstance(saved_targets, list) and bool(saved_targets)
            and math.isclose(float(saved_targets[0]), float(take_profit), rel_tol=1e-9, abs_tol=1e-8)
        )
    except (TypeError, ValueError, KeyError, json.JSONDecodeError):
        return False


def classify_demo_order_type(side: str, entry: Any, executable_quote: Any) -> str:
    side = str(side or '').upper()
    try:
        entry, quote = float(entry), float(executable_quote)
    except (TypeError, ValueError):
        raise ValueError('A valid live executable quote is required.')
    if side not in {'BUY', 'SELL'} or not all(math.isfinite(v) and v > 0 for v in (entry, quote)):
        raise ValueError('Invalid side, entry or executable quote.')
    if side == 'BUY':
        return 'BUY LIMIT' if entry < quote else 'BUY STOP' if entry > quote else 'BUY MARKET'
    return 'SELL LIMIT' if entry > quote else 'SELL STOP' if entry < quote else 'SELL MARKET'

def pending_order_triggered(order_type: str, entry: Any, bid: Any, ask: Any) -> bool:
    try:
        entry, bid, ask = float(entry), float(bid), float(ask)
    except (TypeError, ValueError):
        return False
    if not all(math.isfinite(v) and v > 0 for v in (entry, bid, ask)) or ask < bid:
        return False
    return ((order_type == 'BUY LIMIT' and ask <= entry) or (order_type == 'BUY STOP' and ask >= entry)
            or (order_type == 'SELL LIMIT' and bid >= entry) or (order_type == 'SELL STOP' and bid <= entry))

def _valid_trade_levels(side: str, entry: Any, stop: Any, target: Any) -> bool:
    """Validate finite, correctly ordered entry, stop and first target prices."""
    try:
        entry, stop, target = float(entry), float(stop), float(target)
    except (TypeError, ValueError):
        return False
    if not all(math.isfinite(value) and value > 0 for value in (entry, stop, target)):
        return False
    side = str(side).upper()
    return (side == "BUY" and stop < entry < target) or (side == "SELL" and target < entry < stop)


def _valid_four_targets(side: str, entry: Any, stop: Any, targets: Any) -> bool:
    """New demo entries must have four finite, strictly ordered TP levels."""
    if not isinstance(targets, (list, tuple)) or len(targets) < 4:
        return False
    try:
        entry_value = float(entry)
        levels = [float(value) for value in targets[:4]]
        if not all(math.isfinite(value) and value > 0 for value in [entry_value, *levels]):
            return False
    except (TypeError, ValueError):
        return False
    side = str(side).upper()
    if not _valid_trade_levels(side, entry_value, stop, levels[0]):
        return False
    if side == "BUY":
        return all(left < right for left, right in zip([entry_value, *levels], levels))
    if side == "SELL":
        return all(left > right for left, right in zip([entry_value, *levels], levels))
    return False


def _tp_scaleout_percentages(trade: dict[str, Any]) -> tuple[float, float, float]:
    """Read each trade's persisted TP scale-out plan.

    Legacy positions default to the former 50/25/12.5% plan. New entries
    persist 0/0/50%, leaving the remaining 50% for TP4.
    """
    defaults = (50.0, 25.0, 12.5)
    raw = (
        trade.get("tp1_close_pct", defaults[0]),
        trade.get("tp2_close_pct", defaults[1]),
        trade.get("tp3_close_pct", defaults[2]),
    )
    try:
        values = tuple(float(value if value is not None else default) for value, default in zip(raw, defaults))
    except (TypeError, ValueError):
        return defaults
    if (
        not all(math.isfinite(value) and 0 <= value <= 100 for value in values)
        or sum(values) >= 100
    ):
        return defaults
    return values


def _remaining_trade_fraction(trade: dict[str, Any]) -> float:
    """Return the original position fraction still open after completed targets."""
    tp1_pct, tp2_pct, tp3_pct = _tp_scaleout_percentages(trade)
    realized_pct = (
        (tp1_pct if trade.get("tp1_done") else 0.0)
        + (tp2_pct if trade.get("tp2_done") else 0.0)
        + (tp3_pct if trade.get("tp3_done") else 0.0)
    )
    return max(0.0, (100.0 - realized_pct) / 100.0)


def _open_demo_risk_exposure(conn) -> float:
    """Estimate the remaining planned stop-loss exposure across open demo positions."""
    rows = conn.execute(
        """SELECT risk_amount, staged_management, tp1_close_pct, tp2_close_pct,
                  tp3_close_pct, tp1_done, tp2_done, tp3_done
           FROM goldsight_demo_trades
           WHERE status='OPEN'"""
    ).fetchall()
    total = 0.0
    for row in rows:
        try:
            risk_amount = float(row.get("risk_amount") or 0.0)
            if not math.isfinite(risk_amount) or risk_amount <= 0:
                continue
            remaining = (
                _remaining_trade_fraction(row)
                if bool(row.get("staged_management"))
                else 1.0
            )
            total += risk_amount * remaining
        except (TypeError, ValueError, OverflowError, AttributeError):
            # Unknown position risk is treated conservatively as the full saved amount.
            try:
                total += max(0.0, float(row.get("risk_amount") or 0.0))
            except (TypeError, ValueError, OverflowError, AttributeError):
                continue
    return total


def _effective_demo_risk_pct(account: dict[str, Any], open_risk_ngn: float) -> float:
    """Fit a new position inside the account-wide open stop-loss risk ceiling."""
    try:
        balance = float(account.get("balance") or 0.0)
        configured = validate_demo_risk_pct(
            account.get("risk_per_trade_pct") or DEFAULT_RISK_PCT
        )
        existing = float(open_risk_ngn)
    except (TypeError, ValueError, OverflowError, AttributeError):
        return 0.0
    if not all(math.isfinite(value) for value in (balance, existing)) or balance <= 0 or existing < 0:
        return 0.0
    remaining_budget = balance * MAX_TOTAL_OPEN_RISK_PCT / 100.0 - existing
    minimum_budget = balance * MIN_RISK_PCT / 100.0
    if remaining_budget + 1e-8 < minimum_budget:
        return 0.0
    return min(configured, remaining_budget / balance * 100.0)


def _validate_demo_entry_quote(
    *,
    symbol: str,
    side: str,
    planned_entry: float,
    stop_loss: float,
    take_profits: list[float],
    setup_provider: str | None,
    signal_time: datetime | None,
    quote: dict[str, Any] | None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Require a fresh same-provider executable quote close to the saved signal entry."""
    result = {"status": "WAIT", "entry": None, "reason": "Waiting for a fresh executable quote from the setup's original provider."}
    if not isinstance(quote, dict) or str(quote.get("status") or "").upper() != "LIVE":
        return result
    if str(quote.get("symbol") or "").upper() != str(symbol).upper():
        return result
    if not setup_provider or not same_provider_source(setup_provider, quote.get("provider")):
        return result
    quote_type = str(quote.get("quote_type") or "").lower()
    # Demo CFD execution must not use spot/reference or historical snapshots as broker fills.
    if quote_type != "broker_quote":
        return result

    try:
        stamp_raw = quote.get("updated_at")
        stamp = datetime.fromisoformat(str(stamp_raw).replace("Z", "+00:00"))
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            return result
        stamp = stamp.astimezone(timezone.utc)
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        age = (current.astimezone(timezone.utc) - stamp).total_seconds()
        if not math.isfinite(age) or age < -5 or age > 60:
            return result
        if signal_time is not None:
            signal_stamp = signal_time
            if signal_stamp.tzinfo is None:
                signal_stamp = signal_stamp.replace(tzinfo=timezone.utc)
            if stamp <= signal_stamp.astimezone(timezone.utc):
                return result

        bid_raw, ask_raw = quote.get("bid"), quote.get("ask")
        if (
            isinstance(bid_raw, bool) or isinstance(ask_raw, bool)
            or not isinstance(bid_raw, (int, float))
            or not isinstance(ask_raw, (int, float))
        ):
            return result
        bid, ask = float(bid_raw), float(ask_raw)
        spread_raw = quote.get("spread")
        if isinstance(spread_raw, bool) or not isinstance(spread_raw, (int, float)):
            return result
        spread = float(spread_raw)
        if (
            not all(math.isfinite(value) and value > 0 for value in (bid, ask))
            or not math.isfinite(spread) or spread < 0
            or ask < bid
            or abs((ask - bid) - spread) > max(1e-8, abs(spread) * 1e-6)
        ):
            return result

        entry = float(planned_entry)
        stop = float(stop_loss)
        targets = [float(value) for value in take_profits]
        risk = abs(entry - stop)
        if (
            not math.isfinite(risk) or risk <= 0 or len(targets) < 4
            or not all(math.isfinite(value) and value > 0 for value in targets[:4])
        ):
            return {"status": "EXPIRED", "entry": None, "reason": "Saved trade levels are invalid."}

        execution_entry = ask if str(side).upper() == "BUY" else bid
        drift_r = abs(execution_entry - entry) / risk
        if not math.isfinite(execution_entry) or drift_r > MAX_ENTRY_DRIFT_R:
            return {
                "status": "EXPIRED", "entry": None,
                "reason": f"Executable price moved more than {MAX_ENTRY_DRIFT_R:.2f}R from the planned entry; the setup was not chased.",
            }

        if not _valid_four_targets(str(side).upper(), execution_entry, stop, targets):
            return {
                "status": "EXPIRED", "entry": None,
                "reason": "The live executable price has already invalidated the original stop/target layout.",
            }

        actual_risk = abs(execution_entry - stop)
        first_reward = (
            targets[0] - execution_entry if str(side).upper() == "BUY"
            else execution_entry - targets[0]
        )
        if actual_risk <= 0 or first_reward <= 0 or first_reward / actual_risk < 0.75:
            return {
                "status": "EXPIRED", "entry": None,
                "reason": "The live executable price leaves less than 0.75R to TP1; the setup was skipped.",
            }
        if actual_risk < spread * 2:
            return {
                "status": "EXPIRED", "entry": None,
                "reason": "The current spread is too large relative to the remaining stop distance.",
            }
        return {
            "status": "READY", "entry": execution_entry,
            "reason": "Fresh same-provider executable entry validated.",
            "quote_age_seconds": age, "entry_drift_r": drift_r,
        }
    except (TypeError, ValueError, OverflowError, KeyError, AttributeError):
        return result


def _demo_slice_pnl(
    trade: dict[str, Any],
    lot: float,
    exit_price: float,
    original_lot: float,
) -> float:
    """Calculate signed realised P/L; a stop at entry is zero, not a full loss."""
    if lot <= 0:
        return 0.0
    try:
        entry = float(trade["entry"])
        exit_value = float(exit_price)
        direction = 1.0 if str(trade["side"]).upper() == "BUY" else -1.0
        signed_move = (exit_value - entry) * direction
        if not math.isfinite(signed_move):
            return 0.0
        if trade.get("lot_size") and trade.get("contract_size") and trade.get("quote_to_account_rate"):
            return signed_move * lot * float(trade["contract_size"]) * float(trade["quote_to_account_rate"])
        # A zero-distance stop can occur on legacy positions; close that
        # remaining slice at zero P/L while preserving previously realised TP slices.
        if abs(signed_move) <= 1e-12:
            return 0.0
        risk_distance = abs(entry - float(trade["stop_loss"]))
        if not math.isfinite(risk_distance) or risk_distance <= 0:
            return 0.0
        fraction = lot / original_lot if original_lot > 0 else 0.0
        return float(trade["risk_amount"]) * fraction * signed_move / risk_distance
    except (KeyError, TypeError, ValueError, OverflowError):
        return 0.0


def _demo_result_reason(exit_reason: str, total_pnl: float) -> str:
    """Report the overall net result, including any previously realised TP slices."""
    reason = str(exit_reason or "CLOSED").upper()
    try:
        net = float(total_pnl)
    except (TypeError, ValueError, OverflowError):
        return reason
    if reason == "SL" and math.isfinite(net) and net >= 0:
        return "PROFIT"
    return reason


def _quote_to_ngn_demo_rate(symbol: str) -> tuple[float | None, str]:
    """Return NGN per unit of an instrument's quote currency.

    EXNESS_USD_NGN_RATE is a broker-configured USD/NGN conversion and applies
    directly only when the instrument quote currency is USD. Other quote
    currencies are converted using a labelled public reference cross rate.
    """
    quote_currency = {
        "XAUUSD": "USD", "BTCUSD": "USD", "EURUSD": "USD", "GBPUSD": "USD",
        "AUDUSD": "USD", "NZDUSD": "USD", "EURGBP": "GBP", "USDJPY": "JPY", "USDCAD": "CAD",
        "USDCHF": "CHF",
    }.get(symbol.upper())
    if not quote_currency:
        return None, "UNAVAILABLE"
    try:
        usd_ngn_configured = float(os.getenv("EXNESS_USD_NGN_RATE", "").strip())
        if math.isfinite(usd_ngn_configured) and usd_ngn_configured > 0 and quote_currency == "USD":
            return usd_ngn_configured, "BROKER_CONFIGURED"
    except (TypeError, ValueError):
        pass
    try:
        from app.currency_rates import get_currency_rates
        payload = get_currency_rates("USD")
        rates = payload.get("rates", {})
        usd_ngn = float(rates.get("NGN"))
        usd_quote = 1.0 if quote_currency == "USD" else float(rates.get(quote_currency))
        rate = usd_ngn / usd_quote
        if math.isfinite(rate) and rate > 0 and payload.get("status") == "LIVE":
            source = "BROKER_CONFIGURED" if quote_currency == "USD" and os.getenv("EXNESS_USD_NGN_RATE") else "PUBLIC_REFERENCE_ESTIMATE"
            return rate, source
    except (RuntimeError, TypeError, ValueError, KeyError, ZeroDivisionError):
        logger.warning("Unable to obtain %s/NGN reference rate for demo sizing.", quote_currency)
    return None, "UNAVAILABLE"


def validate_demo_risk_pct(value: Any) -> float:
    """Validate the account-wide demo risk setting."""
    if isinstance(value, bool):
        raise ValueError("Demo risk per trade must be between 0.25% and 5%.")
    try:
        risk_pct = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Demo risk per trade must be numeric.") from exc
    if not math.isfinite(risk_pct) or not MIN_RISK_PCT <= risk_pct <= MAX_RISK_PCT:
        raise ValueError(f"Demo risk per trade must be between {MIN_RISK_PCT:g}% and {MAX_RISK_PCT:g}%.")
    return risk_pct


def validate_demo_max_open_trades(value: Any) -> int:
    """Validate the account-wide maximum number of simultaneous demo positions."""
    if isinstance(value, bool):
        raise ValueError("Maximum open demo trades must be a whole number from 1 to 3.")
    try:
        limit = int(value)
        numeric = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Maximum open demo trades must be a whole number from 1 to 3.") from exc
    if not math.isfinite(numeric) or numeric != limit or not MIN_OPEN_TRADES <= limit <= MAX_OPEN_TRADES:
        raise ValueError(f"Maximum open demo trades must be between {MIN_OPEN_TRADES} and {MAX_OPEN_TRADES}.")
    return limit


def _demo_open_trade_limit(account: dict[str, Any]) -> int:
    """Read the persisted account limit, safely falling back for legacy rows."""
    try:
        return validate_demo_max_open_trades(account.get("max_open_trades", MAX_OPEN_TRADES))
    except ValueError:
        return MAX_OPEN_TRADES


def demo_sizing_preview(
    *, symbol: str, side: str, entry: float, stop_loss: float,
    balance: float, used_margin: float = 0.0,
    risk_pct: float = DEFAULT_RISK_PCT,
) -> dict[str, Any]:
    """Preview selected fixed lots or risk-sized Forex volume under demo risk and margin limits."""
    symbol = str(symbol).upper().strip()
    side = str(side).upper().strip()
    if symbol not in DEMO_SUPPORTED_SYMBOLS:
        raise ValueError("Unsupported demo symbol.")
    risk_pct = validate_demo_risk_pct(risk_pct)
    if side not in {"BUY", "SELL"}:
        raise ValueError("Side must be BUY or SELL.")
    try:
        entry, stop_loss, balance, used_margin = map(float, (entry, stop_loss, balance, used_margin))
    except (TypeError, ValueError):
        raise ValueError("Entry, stop-loss, balance and used margin must be numeric.")
    if not all(math.isfinite(value) and value > 0 for value in (entry, stop_loss, balance)) or not math.isfinite(used_margin) or used_margin < 0:
        raise ValueError("Entry, stop-loss and balance must be finite and positive; used margin must be finite and non-negative.")
    if (side == "BUY" and stop_loss >= entry) or (side == "SELL" and stop_loss <= entry):
        raise ValueError("Stop-loss must be below entry for BUY and above entry for SELL.")

    fixed_lot = DEMO_FIXED_LOTS.get(symbol)
    volume_mode = "FIXED" if fixed_lot is not None else "RISK_BASED"
    if fixed_lot is not None:
        min_volume = max_volume = fixed_lot
    else:
        min_volume, max_volume = DEMO_MIN_DYNAMIC_LOT, DEMO_MAX_DYNAMIC_LOT

    quote_rate, rate_source = _quote_to_ngn_demo_rate(symbol)
    if quote_rate is None:
        return {
            "status": "REJECTED", "symbol": symbol, "side": side,
            "configured_lot": fixed_lot, "lot_sizing_mode": volume_mode,
            "risk_per_trade_pct": risk_pct, "quote_to_ngn_rate": None,
            "quote_to_ngn_rate_source": rate_source, "estimated_loss_ngn": None,
            "risk_budget_ngn": round(balance * risk_pct / 100.0, 2),
            "estimated_margin_ngn": None, "used_margin_ngn": round(used_margin, 2),
            "margin_limit_ngn": round(balance * MAX_MARGIN_UTILIZATION, 2),
            "margin_capacity_ok": False, "risk_budget_ok": False,
            "reason": "Quote-currency-to-NGN conversion rate unavailable.",
        }

    contract_size = 100.0 if symbol == "XAUUSD" else 1.0 if symbol == "BTCUSD" else 100_000.0
    leverage = float(os.getenv("DEMO_LEVERAGE", "200"))
    margin_per_lot_quote = None
    if symbol == "BTCUSD":
        margin_rate = float(os.getenv("DEMO_BTCUSD_MARGIN_RATE", "0.005"))
        if not math.isfinite(margin_rate) or not 0 < margin_rate <= 0.05:
            raise ValueError("DEMO_BTCUSD_MARGIN_RATE must be between 0 and 0.05.")
        margin_per_lot_quote = entry * contract_size * margin_rate

    from app.risk_calculator import calculate_position_size
    sizing = calculate_position_size(
        symbol=symbol, side=side, balance=balance, risk_pct=risk_pct,
        entry=entry, stop_loss=stop_loss, leverage=leverage,
        contract_size=contract_size, quote_to_account_rate=quote_rate,
        volume_step=DEMO_VOLUME_STEP, min_volume=min_volume,
        max_volume=max_volume, margin_per_lot_quote=margin_per_lot_quote,
    )
    risk_ok = sizing.get("status") == "OK" and float(sizing.get("estimated_loss", math.inf)) <= float(sizing.get("risk_budget", 0))
    margin_ok = sizing.get("status") == "OK" and _has_margin_capacity(balance, used_margin, float(sizing.get("estimated_margin", math.inf)))
    reasons = []
    if not risk_ok:
        if volume_mode == "FIXED":
            risk_detail = f"Fixed {fixed_lot:.2f} lot volume exceeds the {risk_pct:g}% demo risk budget."
        else:
            risk_detail = f"Risk-based Forex sizing cannot fit the {risk_pct:g}% budget at the minimum {DEMO_MIN_DYNAMIC_LOT:.2f} lot."
        reasons.append(
            f"{risk_detail} Estimated loss {sizing.get('estimated_loss', sizing.get('estimated_loss_at_minimum_lot'))} NGN; "
            f"budget {sizing.get('risk_budget')} NGN; sizing status {sizing.get('status')}."
        )
    if not margin_ok and sizing.get("estimated_margin") is not None:
        reasons.append("Estimated margin exceeds the 50% utilization cap.")
    return {
        "status": "PASS" if risk_ok and margin_ok else "REJECTED",
        "symbol": symbol, "side": side, "configured_lot": fixed_lot,
        "lot_sizing_mode": volume_mode, "risk_per_trade_pct": risk_pct,
        "recommended_lot": sizing.get("recommended_lot", 0.0),
        "quote_to_ngn_rate": quote_rate, "quote_to_ngn_rate_source": rate_source,
        "estimated_loss_ngn": sizing.get("estimated_loss", sizing.get("estimated_loss_at_minimum_lot")),
        "risk_budget_ngn": sizing.get("risk_budget", round(balance * risk_pct / 100.0, 2)),
        "estimated_margin_ngn": sizing.get("estimated_margin"),
        "used_margin_ngn": round(used_margin, 2),
        "margin_limit_ngn": round(balance * MAX_MARGIN_UTILIZATION, 2),
        "margin_capacity_ok": margin_ok, "risk_budget_ok": risk_ok,
        "reason": "Risk and margin checks passed." if not reasons else " ".join(reasons),
    }

def initialize_demo_store() -> None:
    if not database_configured():
        return
    with psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) as conn:
        _set_device_scope(conn, LEGACY_DEVICE_ID)
        conn.execute("""
          CREATE TABLE IF NOT EXISTS goldsight_demo_devices (
            device_id TEXT PRIMARY KEY,
            created_at TIMESTAMPTZ NOT NULL,
            last_seen_at TIMESTAMPTZ NOT NULL
          )
        """)
        conn.execute("""
          CREATE TABLE IF NOT EXISTS goldsight_demo_account (
            id INTEGER PRIMARY KEY CHECK (id=1),
            balance DOUBLE PRECISION NOT NULL,
            starting_balance DOUBLE PRECISION NOT NULL,
            auto_trade BOOLEAN NOT NULL DEFAULT FALSE,
            risk_per_trade_pct DOUBLE PRECISION NOT NULL DEFAULT 1.0,
            created_at TIMESTAMPTZ NOT NULL,
            updated_at TIMESTAMPTZ NOT NULL
          )
        """)
        conn.execute("""
          CREATE TABLE IF NOT EXISTS goldsight_demo_trades (
            id BIGSERIAL PRIMARY KEY,
            signal_key TEXT NOT NULL UNIQUE,
            symbol TEXT NOT NULL,
            timeframe TEXT NOT NULL,
            side TEXT NOT NULL CHECK (side IN ('BUY','SELL')),
            entry DOUBLE PRECISION NOT NULL,
            stop_loss DOUBLE PRECISION NOT NULL,
            take_profit DOUBLE PRECISION NOT NULL,
            risk_amount DOUBLE PRECISION NOT NULL,
            status TEXT NOT NULL DEFAULT 'OPEN',
            opened_at TIMESTAMPTZ NOT NULL,
            closed_at TIMESTAMPTZ,
            exit_price DOUBLE PRECISION,
            pnl DOUBLE PRECISION,
            close_reason TEXT,
            signal_candle_time BIGINT NOT NULL DEFAULT 0,
            target_levels TEXT NOT NULL DEFAULT '[]'
          )
        """)
        conn.execute("ALTER TABLE goldsight_demo_account ADD COLUMN IF NOT EXISTS risk_per_trade_pct DOUBLE PRECISION NOT NULL DEFAULT 1.0")
        conn.execute("ALTER TABLE goldsight_demo_account ADD COLUMN IF NOT EXISTS max_open_trades INTEGER NOT NULL DEFAULT 3")
        conn.execute("ALTER TABLE goldsight_demo_trades ADD COLUMN IF NOT EXISTS signal_candle_time BIGINT NOT NULL DEFAULT 0")
        conn.execute("ALTER TABLE goldsight_demo_trades ADD COLUMN IF NOT EXISTS target_levels TEXT NOT NULL DEFAULT '[]'")
        conn.execute("ALTER TABLE goldsight_demo_trades ADD COLUMN IF NOT EXISTS tp1_done BOOLEAN NOT NULL DEFAULT FALSE")
        conn.execute("ALTER TABLE goldsight_demo_trades ADD COLUMN IF NOT EXISTS tp2_done BOOLEAN NOT NULL DEFAULT FALSE")
        conn.execute("ALTER TABLE goldsight_demo_trades ADD COLUMN IF NOT EXISTS tp3_done BOOLEAN NOT NULL DEFAULT FALSE")
        # Existing open trades keep their original scale-out plan; new trades
        # explicitly save the requested 15/25/30% distribution.
        conn.execute("ALTER TABLE goldsight_demo_trades ADD COLUMN IF NOT EXISTS tp1_close_pct DOUBLE PRECISION NOT NULL DEFAULT 50.0")
        conn.execute("ALTER TABLE goldsight_demo_trades ADD COLUMN IF NOT EXISTS tp2_close_pct DOUBLE PRECISION NOT NULL DEFAULT 25.0")
        conn.execute("ALTER TABLE goldsight_demo_trades ADD COLUMN IF NOT EXISTS tp3_close_pct DOUBLE PRECISION NOT NULL DEFAULT 12.5")
        conn.execute("ALTER TABLE goldsight_demo_trades ADD COLUMN IF NOT EXISTS partial_pnl DOUBLE PRECISION NOT NULL DEFAULT 0")
        conn.execute("ALTER TABLE goldsight_demo_trades ADD COLUMN IF NOT EXISTS confidence DOUBLE PRECISION")
        conn.execute("ALTER TABLE goldsight_demo_trades ADD COLUMN IF NOT EXISTS staged_management BOOLEAN NOT NULL DEFAULT FALSE")
        # Nullable for historical trades; new trades reference their exact setup row.
        conn.execute("ALTER TABLE goldsight_demo_trades ADD COLUMN IF NOT EXISTS setup_id BIGINT")
        conn.execute("CREATE INDEX IF NOT EXISTS goldsight_demo_trades_setup_id_idx ON goldsight_demo_trades (setup_id)")
        conn.execute("ALTER TABLE goldsight_demo_trades ADD COLUMN IF NOT EXISTS lot_size DOUBLE PRECISION")
        conn.execute("ALTER TABLE goldsight_demo_trades ADD COLUMN IF NOT EXISTS estimated_margin DOUBLE PRECISION")
        conn.execute("ALTER TABLE goldsight_demo_trades ADD COLUMN IF NOT EXISTS quote_to_account_rate DOUBLE PRECISION")
        conn.execute("ALTER TABLE goldsight_demo_trades ADD COLUMN IF NOT EXISTS contract_size DOUBLE PRECISION")
        conn.execute("ALTER TABLE goldsight_demo_trades ADD COLUMN IF NOT EXISTS last_mark_price DOUBLE PRECISION")
        conn.execute("ALTER TABLE goldsight_demo_trades ADD COLUMN IF NOT EXISTS last_mark_at TIMESTAMPTZ")
        conn.execute("""
          CREATE TABLE IF NOT EXISTS goldsight_demo_trade_events (
            id BIGSERIAL PRIMARY KEY,
            trade_id BIGINT NOT NULL REFERENCES goldsight_demo_trades(id) ON DELETE CASCADE,
            event_type TEXT NOT NULL,
            price DOUBLE PRECISION,
            volume_closed DOUBLE PRECISION,
            pnl DOUBLE PRECISION NOT NULL DEFAULT 0,
            occurred_at TIMESTAMPTZ NOT NULL
          )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS goldsight_demo_trade_events_time_idx ON goldsight_demo_trade_events(occurred_at DESC)")
        conn.execute("CREATE INDEX IF NOT EXISTS goldsight_demo_trade_events_trade_idx ON goldsight_demo_trade_events(trade_id, occurred_at)")
        # Overall result reflects total net realised P/L, not just the mechanical
        # stop trigger. A breakeven stop after profitable scale-outs is PROFIT.
        # Keep the original stop trigger in the separate trade-event ledger.
        conn.execute("""
          UPDATE goldsight_demo_trades
          SET close_reason='PROFIT'
          WHERE status='CLOSED' AND UPPER(COALESCE(close_reason,''))='SL'
            AND pnl IS NOT NULL AND pnl >= 0
        """)
        # Preserve today's/all-time reporting for trades closed before event logging shipped.
        conn.execute("""
          INSERT INTO goldsight_demo_trade_events (trade_id,event_type,price,pnl,occurred_at)
          SELECT t.id, 'HISTORICAL_CLOSE', t.exit_price,
                 COALESCE(t.pnl,0), t.closed_at
          FROM goldsight_demo_trades t
          WHERE t.status='CLOSED' AND t.closed_at IS NOT NULL
            AND NOT EXISTS (
              SELECT 1 FROM goldsight_demo_trade_events e WHERE e.trade_id=t.id
            )
        """)
        conn.execute("""CREATE TABLE IF NOT EXISTS goldsight_demo_pending_orders (id BIGSERIAL PRIMARY KEY, signal_key TEXT NOT NULL UNIQUE, setup_id BIGINT NOT NULL, symbol TEXT NOT NULL, timeframe TEXT NOT NULL, side TEXT NOT NULL, order_type TEXT NOT NULL, entry DOUBLE PRECISION NOT NULL, created_at TIMESTAMPTZ NOT NULL, status TEXT NOT NULL DEFAULT 'PENDING', triggered_at TIMESTAMPTZ, reason TEXT)""")
        for table in (
            "goldsight_demo_account", "goldsight_demo_trades",
            "goldsight_demo_pending_orders", "goldsight_demo_trade_events",
        ):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS device_id TEXT")
        conn.execute("UPDATE goldsight_demo_account SET device_id=%s WHERE device_id IS NULL", (LEGACY_DEVICE_ID,))
        conn.execute("UPDATE goldsight_demo_trades SET device_id=%s WHERE device_id IS NULL", (LEGACY_DEVICE_ID,))
        conn.execute("UPDATE goldsight_demo_pending_orders SET device_id=%s WHERE device_id IS NULL", (LEGACY_DEVICE_ID,))
        conn.execute("""UPDATE goldsight_demo_trade_events e SET device_id=d.device_id
                        FROM goldsight_demo_trades d WHERE e.trade_id=d.id AND e.device_id IS NULL""")
        conn.execute("UPDATE goldsight_demo_trade_events SET device_id=%s WHERE device_id IS NULL", (LEGACY_DEVICE_ID,))
        conn.execute("""
          DO $
          DECLARE pk_name TEXT;
          DECLARE pk_cols TEXT[];
          BEGIN
            SELECT c.conname, array_agg(a.attname::text ORDER BY k.ordinality)
              INTO pk_name, pk_cols
            FROM pg_constraint c
            JOIN unnest(c.conkey) WITH ORDINALITY AS k(attnum, ordinality) ON TRUE
            JOIN pg_attribute a ON a.attrelid=c.conrelid AND a.attnum=k.attnum
            WHERE c.conrelid='goldsight_demo_account'::regclass AND c.contype='p'
            GROUP BY c.conname;
            IF pk_cols IS DISTINCT FROM ARRAY['device_id','id'] THEN
              IF pk_name IS NOT NULL THEN
                EXECUTE format('ALTER TABLE goldsight_demo_account DROP CONSTRAINT %I', pk_name);
              END IF;
              ALTER TABLE goldsight_demo_account ADD CONSTRAINT goldsight_demo_account_pkey PRIMARY KEY (device_id,id);
            END IF;
          END $;
        """)
        conn.execute("ALTER TABLE goldsight_demo_trades DROP CONSTRAINT IF EXISTS goldsight_demo_trades_signal_key_key")
        conn.execute("""DO $ BEGIN
          IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='goldsight_demo_trades'::regclass AND conname='goldsight_demo_trades_device_signal_key') THEN
            ALTER TABLE goldsight_demo_trades ADD CONSTRAINT goldsight_demo_trades_device_signal_key UNIQUE (device_id,signal_key);
          END IF;
        END $;""")
        conn.execute("ALTER TABLE goldsight_demo_pending_orders DROP CONSTRAINT IF EXISTS goldsight_demo_pending_orders_signal_key_key")
        conn.execute("""DO $ BEGIN
          IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='goldsight_demo_pending_orders'::regclass AND conname='goldsight_demo_pending_device_signal_key') THEN
            ALTER TABLE goldsight_demo_pending_orders ADD CONSTRAINT goldsight_demo_pending_device_signal_key UNIQUE (device_id,signal_key);
          END IF;
        END $;""")
        for table in (
            "goldsight_demo_account", "goldsight_demo_trades",
            "goldsight_demo_pending_orders", "goldsight_demo_trade_events",
        ):
            conn.execute(f"ALTER TABLE {table} ALTER COLUMN device_id SET DEFAULT current_setting('tradesight.device_id', true)")
            conn.execute(f"ALTER TABLE {table} ALTER COLUMN device_id SET NOT NULL")
            conn.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
            conn.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
            policy = f"{table}_device_isolation"
            conn.execute(f"DROP POLICY IF EXISTS {policy} ON {table}")
            conn.execute(f"""CREATE POLICY {policy} ON {table}
              USING (device_id=current_setting('tradesight.device_id', true))
              WITH CHECK (device_id=current_setting('tradesight.device_id', true)
                OR device_id=current_setting('tradesight.claim_target', true))""")
        if conn.execute("SELECT 1 FROM goldsight_demo_account WHERE id=1 AND device_id=%s", (LEGACY_DEVICE_ID,)).fetchone():
            _register_demo_device(conn, LEGACY_DEVICE_ID)

        conn.execute("CREATE INDEX IF NOT EXISTS goldsight_demo_pending_status_idx ON goldsight_demo_pending_orders (status,symbol,timeframe)")
        now = datetime.now(timezone.utc)
        # Do not seed new installations with a fixed amount. Existing singleton records
        # remain under the reserved legacy tenant for one-time claiming.
        # Upgrade a legacy ₦100,000 account when it has no active or
        # settled trades. RESET rows are retained as audit history and must
        # not prevent the one-time starting-balance migration.
        conn.execute("""UPDATE goldsight_demo_account
          SET balance=%s, starting_balance=%s, updated_at=%s
          WHERE id=1 AND starting_balance=100000
            AND NOT EXISTS (
              SELECT 1 FROM goldsight_demo_trades
              WHERE status IN ('OPEN','CLOSED')
            )
        """, (STARTING_BALANCE, STARTING_BALANCE, now))
        conn.commit()

def create_demo_account(device_id: str, starting_balance: Any) -> dict[str, Any]:
    """Create the current device's independent NGN paper-trading account."""
    device_id = normalize_demo_device_id(device_id)
    if isinstance(starting_balance, bool):
        raise ValueError("Enter a positive starting balance.")
    try:
        amount = float(starting_balance)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Enter a positive starting balance.") from exc
    if not math.isfinite(amount) or amount <= 0:
        raise ValueError("Enter a positive starting balance.")
    if amount > 1_000_000_000_000_000:
        raise ValueError("The starting balance is above the supported account limit.")
    if not database_configured():
        raise RuntimeError("Demo trading requires DATABASE_URL.")
    initialize_demo_store()
    with psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) as conn:
        _set_device_scope(conn, device_id)
        if conn.execute("SELECT 1 FROM goldsight_demo_account WHERE id=1").fetchone():
            raise ValueError("A demo account already exists on this device.")
        now = datetime.now(timezone.utc)
        _register_demo_device(conn, device_id)
        conn.execute(
            """INSERT INTO goldsight_demo_account
               (device_id,id,balance,starting_balance,auto_trade,risk_per_trade_pct,
                max_open_trades,created_at,updated_at)
               VALUES (%s,1,%s,%s,FALSE,1.0,3,%s,%s)""",
            (device_id, amount, amount, now, now),
        )
        conn.commit()
    return get_demo_account(device_id)


def _account(conn, for_update: bool = False):
    # Lock the singleton account row for the full market-processing transaction.
    # Concurrent symbol/timeframe workers then re-check open count and margin
    # against committed state before any new entry can be inserted.
    query = "SELECT * FROM goldsight_demo_account WHERE id=1"
    if for_update:
        query += " FOR UPDATE"
    row = conn.execute(query).fetchone()
    if not row:
        raise RuntimeError("Demo account has not been initialized.")
    return row

def _manage_demo_market(symbol: str, timeframe: str, market_data: dict[str, Any], allow_new_entries: bool = False, connection=None) -> bool:
    """Manage existing demo exits from completed candles only. New entries use the queue below."""
    diagnostics = {"status": "NOT_EVALUATED", "reason": "Demo trading requires configured database and LIVE market data."}
    market_data["demo_entry_diagnostics"] = diagnostics
    if not database_configured():
        return False
    # A position must continue to receive live P/L marks from the independent
    # tick tracker even when its candle/batch endpoint is unavailable or closed.
    # Candles remain an additional source for target/SL replay and OHLC fallback.
    candles = market_data.get("candles") or []
    bars = []
    bar = None
    if market_data.get("status") == "LIVE" and candles:
        from app.market import completed_candles
        bars = completed_candles(candles, timeframe)
        if bars:
            bar = bars[-1]
    now = datetime.now(timezone.utc)
    tracked_quote: dict[str, Any] = {}
    try:
        from app.market_data_manager import get_tracked_quote
        tracked_quote = get_tracked_quote(symbol) or {}
    except Exception:
        tracked_quote = {}
    quote_fresh = False
    quote_stamp = None
    try:
        raw_quote_stamp = tracked_quote.get("updated_at")
        if raw_quote_stamp:
            quote_stamp = datetime.fromisoformat(str(raw_quote_stamp).replace("Z", "+00:00"))
            if quote_stamp.tzinfo is None:
                quote_stamp = quote_stamp.replace(tzinfo=timezone.utc)
            quote_age = (now - quote_stamp.astimezone(timezone.utc)).total_seconds()
            quote_fresh = (
                tracked_quote.get("status") == "LIVE"
                and -5 <= quote_age <= 60
            )
    except (TypeError, ValueError, OverflowError):
        quote_fresh = False
    trade_state_changed = False
    connection_context = psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) if connection is None else nullcontext(connection)
    with connection_context as conn:
        # The normal recorder path already holds the account lock in
        # process_demo_market. Keep the legacy lock only for direct entry mode.
        if allow_new_entries:
            account = _account(conn, for_update=True)
        open_trades = conn.execute(
            """SELECT d.*, h.provider AS setup_provider,
                      h.status AS setup_status,
                      h.reached_target AS setup_reached_target,
                      h.targets_hit AS setup_targets_hit
               FROM goldsight_demo_trades d
               LEFT JOIN goldsight_setup_history h
                 ON h.id=d.setup_id OR (
                    d.setup_id IS NULL AND h.symbol=d.symbol AND h.timeframe=d.timeframe
                    AND h.side=d.side AND EXTRACT(EPOCH FROM h.signal_time)::BIGINT=d.signal_candle_time
                 )
               WHERE d.status='OPEN' AND d.symbol=%s
               ORDER BY d.opened_at""",
            (symbol.upper(),),
        ).fetchall()
        for trade in open_trades:
            if trade["symbol"] != symbol:
                continue
            try:
                stored_targets = json.loads(trade.get("target_levels") or "[]")
                targets = [float(value) for value in stored_targets if math.isfinite(float(value)) and float(value) > 0]
            except (TypeError, ValueError, json.JSONDecodeError):
                targets = []
            # Legacy positions have only TP1 saved.
            if not targets:
                targets = [float(trade["take_profit"])]

            setup_status = str(trade.get("setup_status") or "").upper()
            history_hit_indices = _demo_history_target_indices(trade)
            history_sl_hit = setup_status == "SL_HIT"
            history_tp4_hit = (
                setup_status == "TP4_HIT"
                or (len(targets) >= 4 and 3 in history_hit_indices)
            )
            # Setup History is the durable record of targets already reached.
            # This repairs demo positions that missed a candle/quote poll and
            # prevents a later price retrace from erasing a genuine TP4 event.
            hit_targets = [
                (index + 1, targets[index])
                for index in sorted(history_hit_indices)
                if index < len(targets) and index < 4
            ]
            if history_tp4_hit and len(targets) >= 4:
                hit_targets = [(index + 1, targets[index]) for index in range(4)]
            hit_sl = history_sl_hit
            mark_price = None

            quote_matches_setup = (
                quote_fresh
                and quote_stamp is not None
                and quote_stamp > trade["opened_at"]
                and same_provider_source(trade.get("setup_provider"), tracked_quote.get("provider"))
            )
            candle_matches_setup = same_provider_source(
                trade.get("setup_provider"), market_data.get("provider")
            )
            candle_is_usable = (
                bar is not None
                and candle_matches_setup
                and _demo_timeframe_can_manage(str(trade["timeframe"]), str(timeframe))
                and int(bar["time"]) > int(trade.get("signal_candle_time") or 0)
                and _candle_started_after_trade_open(int(bar["time"]), trade.get("opened_at"))
            )
            replay_hit_indices: set[int] = set()
            replay_sl_hit = False
            if candle_is_usable:
                # Catch up all completed same-provider candles since the position
                # opened. A target remains reached even if price later retraces.
                for completed_bar in bars:
                    completed_time = int(completed_bar["time"])
                    if (
                        completed_time <= int(trade.get("signal_candle_time") or 0)
                        or not _candle_started_after_trade_open(completed_time, trade.get("opened_at"))
                    ):
                        continue
                    candle_high, candle_low = float(completed_bar["high"]), float(completed_bar["low"])
                    touched_indices = {
                        index for index, target in enumerate(targets[:4])
                        if (candle_high >= target if trade["side"] == "BUY" else candle_low <= target)
                    }
                    replay_hit_indices.update(touched_indices)
                    candle_stop = (
                        candle_low <= trade["stop_loss"] if trade["side"] == "BUY"
                        else candle_high >= trade["stop_loss"]
                    )
                    if candle_stop:
                        replay_sl_hit = True
                        break
                    if 3 in replay_hit_indices:
                        break

            if quote_matches_setup:
                current_quote_price = tracked_quote.get("bid") if trade["side"] == "BUY" else tracked_quote.get("ask")
                previous_quote_price = trade.get("last_mark_price")
                mark_price = float(current_quote_price)
                if previous_quote_price is not None:
                    for index, target in enumerate(targets[:4], start=1):
                        if _demo_quote_level_crossed(
                            previous_quote_price, mark_price, target, trade["side"], "TP"
                        ):
                            hit_targets.append((index, target))
                    hit_sl = hit_sl or _demo_quote_level_crossed(
                        previous_quote_price, mark_price, float(trade["stop_loss"]), trade["side"], "SL"
                    )
            elif candle_is_usable:
                # Fallback to same-provider candles at the trade timeframe or finer.
                # A 5M candle can manage a 4H position; a 1H candle cannot manage 5M.
                high, low = float(bar["high"]), float(bar["low"])
                hit_sl = hit_sl or (
                    low <= trade["stop_loss"] if trade["side"] == "BUY"
                    else high >= trade["stop_loss"]
                )
                mark_price = float(bar["close"])
                for index, target in enumerate(targets[:4], start=1):
                    reached = high >= target if trade["side"] == "BUY" else low <= target
                    if reached:
                        hit_targets.append((index, target))
            elif not hit_targets and not hit_sl:
                diagnostics.update(
                    status="WAITING_FOR_SOURCE_MATCH",
                    reason="Waiting for a fresh quote or equal/finer candle from this setup's original provider.",
                )
                continue

            # Same-provider candle replay fills gaps if the market tick crossed
            # a target between scanner polls and then returned through it.
            for index in sorted(replay_hit_indices):
                if index < len(targets):
                    hit_targets.append((index + 1, targets[index]))
            hit_sl = hit_sl or replay_sl_hit

            # Keep each TP index once and in ascending order.
            hit_by_index = {index: price for index, price in hit_targets}
            hit_targets = sorted(hit_by_index.items())
            if history_tp4_hit:
                # Once the linked setup has recorded TP4, the demo trade must
                # settle at TP4 even if price has since retraced or touched SL.
                hit_sl = False
            if not hit_sl and not hit_targets:
                if mark_price is not None and math.isfinite(mark_price) and mark_price > 0:
                    conn.execute(
                        "UPDATE goldsight_demo_trades SET last_mark_price=%s,last_mark_at=%s WHERE id=%s",
                        (mark_price, quote_stamp if quote_matches_setup and quote_stamp else now, trade["id"]),
                    )
                continue

            current_lot = float(trade.get("lot_size") or 1.0)  # Remaining volume on this open row.
            tp1_done, tp2_done, tp3_done = bool(trade.get("tp1_done")), bool(trade.get("tp2_done")), bool(trade.get("tp3_done"))
            tp1_close_pct, tp2_close_pct, tp3_close_pct = _tp_scaleout_percentages(trade)
            remaining_fraction = _remaining_trade_fraction(trade)
            # Recover original size from this trade's saved scale-out plan.
            original_lot = current_lot / remaining_fraction if remaining_fraction > 0 else current_lot
            staged = bool(trade.get("staged_management")) and len(targets) >= 3
            partial_pnl = float(trade.get("partial_pnl") or 0)

            # Match Setup History's target-first outcome policy. For a staged
            # trade, TP1/TP2 are recorded as milestones/scale-outs first and
            # the original SL can still close the remaining volume. A final
            # TP (TP3 on a 3-target legacy setup, TP4 on the current plan)
            # completes the trade if it is touched in the same candle.
            reached_final_target = (
                (len(targets) == 3 and any(index >= 3 for index, _ in hit_targets))
                or (len(targets) >= 4 and any(index >= 4 for index, _ in hit_targets))
            )
            if hit_sl and hit_targets and (not staged or reached_final_target):
                hit_sl = False

            exit_price = float(trade["stop_loss"]) if hit_sl else float(hit_targets[-1][1])
            won = not hit_sl
            reason = "SL" if hit_sl else f"TP{hit_targets[-1][0]}"
            remaining_lot = current_lot
            newly_realized = 0.0
            realized_events: list[tuple[str, float, float, float]] = []

            def _slice_pnl(lot, price, is_win):
                # is_win is retained at the call sites for clarity, but P/L is
                # always derived from signed movement relative to entry.
                return _demo_slice_pnl(trade, lot, price, original_lot)

            if staged:
                # Apply every reached TP milestone before settling any SL.
                if not tp1_done and any(index >= 1 for index, _ in hit_targets):
                    qty = min(remaining_lot, original_lot * (tp1_close_pct / 100.0))
                    slice_pnl = _slice_pnl(qty, targets[0], True)
                    newly_realized += slice_pnl
                    realized_events.append(("TP1", targets[0], qty, slice_pnl))
                    remaining_lot -= qty
                    tp1_done = True
                if tp1_done and not tp2_done and len(targets) >= 2 and any(index >= 2 for index, _ in hit_targets):
                    qty = min(remaining_lot, original_lot * (tp2_close_pct / 100.0))
                    slice_pnl = _slice_pnl(qty, targets[1], True)
                    newly_realized += slice_pnl
                    realized_events.append(("TP2", targets[1], qty, slice_pnl))
                    remaining_lot -= qty
                    tp2_done = True
                if tp1_done and tp2_done and len(targets) >= 4 and not tp3_done and any(index >= 3 for index, _ in hit_targets):
                    qty = min(remaining_lot, original_lot * (tp3_close_pct / 100.0))
                    slice_pnl = _slice_pnl(qty, targets[2], True)
                    newly_realized += slice_pnl
                    realized_events.append(("TP3", targets[2], qty, slice_pnl))
                    remaining_lot -= qty
                    tp3_done = True
            else:
                # A non-staged trade has a single all-volume exit, but its
                # progress badges must still match the linked setup history.
                tp1_done = tp1_done or any(index >= 1 for index, _ in hit_targets)
                tp2_done = tp2_done or any(index >= 2 for index, _ in hit_targets)
                tp3_done = tp3_done or any(index >= 3 for index, _ in hit_targets)

            if hit_sl:
                # Targets already reached are retained in the TP ledger. The
                # SL closes only the volume left after any staged TP slices.
                final_lot = max(0.0, remaining_lot)
                final_pnl = _slice_pnl(final_lot, exit_price, False)
                partial_after_targets = partial_pnl + newly_realized
                total_pnl = partial_after_targets + final_pnl
                result_reason = _demo_result_reason("SL", total_pnl)
                conn.execute(
                    """UPDATE goldsight_demo_trades
                       SET status='CLOSED',closed_at=%s,exit_price=%s,pnl=%s,
                           partial_pnl=%s,close_reason=%s,lot_size=0,
                           tp1_done=%s,tp2_done=%s,tp3_done=%s
                       WHERE id=%s""",
                    (now, exit_price, total_pnl, partial_after_targets,
                     result_reason, tp1_done, tp2_done, tp3_done, trade["id"]),
                )
                for event_type, event_price, volume_closed, event_pnl in realized_events:
                    conn.execute(
                        """INSERT INTO goldsight_demo_trade_events
                           (trade_id,event_type,price,volume_closed,pnl,occurred_at)
                           VALUES (%s,%s,%s,%s,%s,%s)""",
                        (trade["id"], event_type, event_price, volume_closed, event_pnl, now),
                    )
                conn.execute(
                    """INSERT INTO goldsight_demo_trade_events
                       (trade_id,event_type,price,volume_closed,pnl,occurred_at)
                       VALUES (%s,'SL',%s,%s,%s,%s)""",
                    (trade["id"], exit_price, final_lot, final_pnl, now),
                )
                balance_delta = newly_realized + final_pnl
                if balance_delta:
                    conn.execute(
                        "UPDATE goldsight_demo_account SET balance=balance+%s,updated_at=%s WHERE id=1",
                        (balance_delta, now),
                    )
                trade_state_changed = True
                continue

            if not staged:
                # Keep the existing single-target behaviour for legacy trades.
                final_lot = current_lot
                final_pnl = _slice_pnl(final_lot, exit_price, True)
                total_pnl = partial_pnl + final_pnl
                conn.execute(
                    """UPDATE goldsight_demo_trades
                       SET status='CLOSED',closed_at=%s,exit_price=%s,pnl=%s,
                           close_reason=%s,lot_size=0,tp1_done=%s,tp2_done=%s,tp3_done=%s
                       WHERE id=%s""",
                    (now, exit_price, total_pnl, reason, tp1_done, tp2_done, tp3_done, trade["id"]),
                )
                conn.execute(
                    """INSERT INTO goldsight_demo_trade_events
                       (trade_id,event_type,price,volume_closed,pnl,occurred_at)
                       VALUES (%s,%s,%s,%s,%s,%s)""",
                    (trade["id"], reason, exit_price, final_lot, final_pnl, now),
                )
                if final_pnl:
                    conn.execute(
                        "UPDATE goldsight_demo_account SET balance=balance+%s,updated_at=%s WHERE id=1",
                        (final_pnl, now),
                    )
                trade_state_changed = True
                continue

            # TP4 closes the final 50%; a legacy three-target plan closes at TP3.
            if tp1_done and tp2_done and tp3_done and len(targets) >= 4 and any(index >= 4 for index, _ in hit_targets):
                final_pnl = _slice_pnl(remaining_lot, targets[3], True)
                newly_realized += final_pnl
                realized_events.append(("TP4", targets[3], remaining_lot, final_pnl))
                total_pnl = partial_pnl + newly_realized
                conn.execute(
                    """UPDATE goldsight_demo_trades
                       SET status='CLOSED',closed_at=%s,exit_price=%s,pnl=%s,
                           partial_pnl=%s,close_reason='TP4',lot_size=0,
                           tp1_done=TRUE,tp2_done=TRUE,tp3_done=TRUE
                       WHERE id=%s""",
                    (now, targets[3], total_pnl, total_pnl, trade["id"]),
                )
            elif tp1_done and tp2_done and len(targets) == 3 and any(index >= 3 for index, _ in hit_targets):
                final_pnl = _slice_pnl(remaining_lot, targets[2], True)
                newly_realized += final_pnl
                realized_events.append(("TP3", targets[2], remaining_lot, final_pnl))
                total_pnl = partial_pnl + newly_realized
                conn.execute(
                    """UPDATE goldsight_demo_trades
                       SET status='CLOSED',closed_at=%s,exit_price=%s,pnl=%s,
                           partial_pnl=%s,close_reason='TP3',lot_size=0,
                           tp1_done=TRUE,tp2_done=TRUE
                       WHERE id=%s""",
                    (now, targets[2], total_pnl, total_pnl, trade["id"]),
                )
            elif realized_events:
                partial_pnl += newly_realized
                # Keep the original stop-loss unchanged after TP1/TP2.
                # V1 has no break-even stop-management stage.
                conn.execute(
                    """UPDATE goldsight_demo_trades
                       SET lot_size=%s,tp1_done=%s,tp2_done=%s,tp3_done=%s,
                           partial_pnl=%s,pnl=%s,close_reason=%s,
                           last_mark_price=%s,last_mark_at=%s
                       WHERE id=%s""",
                    (remaining_lot, tp1_done, tp2_done, tp3_done, partial_pnl, partial_pnl,
                     reason, float(mark_price if mark_price is not None else bar["close"]),
                     quote_stamp if quote_matches_setup and quote_stamp else now, trade["id"]),
                )

            for event_type, event_price, volume_closed, event_pnl in realized_events:
                conn.execute(
                    """INSERT INTO goldsight_demo_trade_events
                       (trade_id,event_type,price,volume_closed,pnl,occurred_at)
                       VALUES (%s,%s,%s,%s,%s,%s)""",
                    (trade["id"], event_type, event_price, volume_closed, event_pnl, now),
                )
            if realized_events:
                trade_state_changed = True
            if newly_realized:
                conn.execute(
                    "UPDATE goldsight_demo_account SET balance=balance+%s,updated_at=%s WHERE id=1",
                    (newly_realized, now),
                )

        # Recorder-driven automatic demo execution takes its saved-setup queue
        # path below. Avoid the legacy quote/risk/capacity path entirely when
        # allow_new_entries is false; it only repeated account/count queries.
        if not allow_new_entries:
            return trade_state_changed

        # Refresh account and capacity after closes.
        account = _account(conn)
        count = conn.execute("SELECT count(*) AS n FROM goldsight_demo_trades WHERE status='OPEN'").fetchone()["n"]
        # Select the candidate directly from Setup History. It must belong to
        # this exact completed candle and must not already have a demo execution.
        eligible_symbol = symbol in DEMO_SUPPORTED_SYMBOLS
        saved_setup = None
        if eligible_symbol and allow_new_entries:
            saved_setup = conn.execute(
                """SELECT h.id, h.signal_key, h.symbol, h.timeframe, h.side,
                          h.signal_time, h.entry, h.stop_loss, h.take_profits,
                          h.confidence, h.trend, h.reasons, h.invalidation
                   FROM goldsight_setup_history h
                   WHERE h.symbol=%s AND h.timeframe=%s
                     AND h.status='DETECTED'
                     AND EXTRACT(EPOCH FROM h.signal_time)::BIGINT=%s
                     AND NOT EXISTS (
                       SELECT 1 FROM goldsight_demo_trades d
                       WHERE d.signal_key=h.signal_key
                     )
                     AND NOT EXISTS (SELECT 1 FROM goldsight_demo_pending_orders p WHERE p.signal_key=h.signal_key AND p.status='PENDING')
                   ORDER BY h.detected_at DESC
                   LIMIT 1
                   FOR UPDATE OF h""",
                (symbol, timeframe, int(bar["time"])),
            ).fetchone()
        signal = {}
        if saved_setup:
            signal = {
                "status": saved_setup["side"],
                "signal_time": saved_setup["signal_time"].isoformat(),
                "signal_fresh": True,
                "entry": saved_setup["entry"],
                "stop_loss": saved_setup["stop_loss"],
                "take_profits": saved_setup["take_profits"],
                "confidence": saved_setup.get("confidence"),
                "trend": saved_setup.get("trend"),
                "reasons": saved_setup.get("reasons") or [],
                "invalidation": saved_setup.get("invalidation"),
            }
        # Quote polling is not part of automatic paper-entry execution.
        quote = {}
        if allow_new_entries:
            try:
                from app.market_data_manager import get_tracked_quote
                quote = get_tracked_quote(symbol)
            except Exception:
                quote = {}
        quote_live = quote.get('status') == 'LIVE'
        bid, ask = quote.get('bid'), quote.get('ask')
        pending_triggered = False
        queued_pending = False
        pending = conn.execute("""SELECT p.*, h.signal_time, h.entry AS setup_entry, h.stop_loss,
            h.take_profits, h.confidence, h.trend, h.reasons, h.invalidation
            FROM goldsight_demo_pending_orders p JOIN goldsight_setup_history h ON h.id=p.setup_id
            WHERE p.symbol=%s AND p.timeframe=%s AND p.status='PENDING'
            ORDER BY p.created_at LIMIT 1 FOR UPDATE OF p""", (symbol, timeframe)).fetchone() if allow_new_entries else None
        if pending:
            candle_seconds = {'5m':300,'15m':900,'30m':1800,'1h':3600,'4h':14400}.get(timeframe,300)
            pending_age = int(bar['time']) - int(pending['signal_time'].timestamp())
            if pending_age > candle_seconds * 2:
                conn.execute("UPDATE goldsight_demo_pending_orders SET status='EXPIRED',reason='Signal expired before entry was reached.' WHERE id=%s", (pending['id'],))
                pending = None
        if pending:
            order_type = pending['order_type']
            if account['auto_trade'] and count < _demo_open_trade_limit(account) and quote_live and pending_order_triggered(order_type, pending['entry'], bid, ask):
                conn.execute("UPDATE goldsight_demo_pending_orders SET status='TRIGGERED',triggered_at=%s,reason='Live entry quote reached.' WHERE id=%s", (now, pending['id']))
                if order_type == 'BUY LIMIT':
                    fill_price = min(float(pending['entry']), float(ask))
                elif order_type == 'BUY STOP':
                    fill_price = float(ask)
                elif order_type == 'SELL LIMIT':
                    fill_price = max(float(pending['entry']), float(bid))
                else:
                    fill_price = float(bid)
                saved_setup = {'id':pending['setup_id'],'signal_key':pending['signal_key'],'symbol':pending['symbol'],
                    'timeframe':pending['timeframe'],'side':pending['side'],'signal_time':pending['signal_time'],
                    'entry':fill_price,'stop_loss':pending['stop_loss'],'take_profits':pending['take_profits'],
                    'confidence':pending['confidence'],'trend':pending['trend'],'reasons':pending['reasons'],'invalidation':pending['invalidation']}
                pending_triggered = True
                signal = {'status':saved_setup['side'],'signal_time':saved_setup['signal_time'].isoformat(), 'signal_fresh':True,
                    'entry':saved_setup['entry'],'stop_loss':saved_setup['stop_loss'],'take_profits':saved_setup['take_profits'],
                    'confidence':saved_setup.get('confidence'),'trend':saved_setup.get('trend'),'reasons':saved_setup.get('reasons') or [],
                    'invalidation':saved_setup.get('invalidation')}
                diagnostics.update(status='PENDING_TRIGGERED', reason=order_type + ' reached its entry on a live quote.')
            else:
                diagnostics.update(status='PENDING', reason=order_type + ' is waiting for its entry price.', order_type=order_type, entry=float(pending['entry']))
                saved_setup = None
        candidate = saved_setup is not None
        if not pending and candidate and account['auto_trade'] and eligible_symbol:
            executable_quote = ask if saved_setup['side'] == 'BUY' else bid
            if not quote_live or executable_quote is None:
                diagnostics.update(status='SKIPPED', reason='A fresh live bid/ask quote is required before demo execution.')
                saved_setup = None
                candidate = False
            else:
                order_type = classify_demo_order_type(saved_setup['side'], saved_setup['entry'], executable_quote)
                market_type = saved_setup['side'] + ' MARKET'
                if order_type != market_type:
                    conn.execute("""INSERT INTO goldsight_demo_pending_orders
                      (signal_key,setup_id,symbol,timeframe,side,order_type,entry,created_at,status)
                      VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'PENDING') ON CONFLICT (device_id, signal_key) DO NOTHING""",
                      (saved_setup['signal_key'],saved_setup['id'],symbol,timeframe,saved_setup['side'],order_type,float(saved_setup['entry']),now))
                    queued_pending = True
                    diagnostics.update(status='PENDING', reason=order_type + ' placed; waiting for live price to reach entry.', order_type=order_type, entry=float(saved_setup['entry']))
                    saved_setup = None
                    candidate = False
                else:
                    saved_setup['entry'] = float(executable_quote)
                    signal['entry'] = float(executable_quote)
                    diagnostics.update(order_type=order_type)
        if not eligible_symbol:
            diagnostics.update(status="REJECTED", reason=f"{symbol} is not enabled for demo trading.")
        elif not candidate and not pending and not queued_pending:
            diagnostics.update(status="NO_SETUP", reason="No unexecuted Setup History record matches the latest completed candle.")
        if candidate and eligible_symbol:
            blockers = []
            if not allow_new_entries and not pending_triggered:
                blockers.append("new entries disabled for this market evaluation")
            max_open_trades = _demo_open_trade_limit(account)
            if count >= max_open_trades:
                blockers.append(f"open-trade limit reached ({count}/{max_open_trades})")
            if not account["auto_trade"]:
                blockers.append("demo auto-trading is disabled")
            if signal.get("signal_fresh") is not True:
                blockers.append("signal is not marked fresh")
            if symbol == "BTCUSD" and "exness" not in str(market_data.get("provider", "")).lower():
                blockers.append("BTCUSD requires an Exness-labelled CFD feed")
            if blockers:
                diagnostics.update(status="SKIPPED", reason="; ".join(blockers), signal_status=signal.get("status"))
                logger.info("Demo entry skipped for %s %s %s: %s", symbol, timeframe, signal.get("status"), "; ".join(blockers))
        if (allow_new_entries or pending_triggered) and count < _demo_open_trade_limit(account) and account["auto_trade"] and eligible_symbol and candidate and signal.get("signal_fresh") is True:
            entry, stop, targets = signal.get("entry"), signal.get("stop_loss"), signal.get("take_profits") or []
            signal_time = signal.get("signal_time")
            # Levels and identity come directly from the locked Setup History row.
            key = str(saved_setup["signal_key"])
            if not targets:
                diagnostics.update(status="REJECTED", reason="Saved Setup History record has no take-profit levels.")
                logger.info("Demo entry rejected for %s %s: saved setup has no take-profit levels.", symbol, timeframe)
                conn.commit()
                return
            if not _signal_matches_latest_bar(signal_time, int(bar["time"])):
                diagnostics.update(status="REJECTED", reason="Signal candle timestamp does not match the latest completed candle.")
                logger.info("Demo entry rejected for %s %s: signal candle does not match latest completed bar (signal_time=%s bar_time=%s).", symbol, timeframe, signal_time, int(bar["time"]))
                conn.commit()
                return
            if not _valid_four_targets(signal.get("status"), entry, stop, targets):
                diagnostics.update(status="REJECTED", reason="A new demo trade requires four valid, correctly ordered take-profit levels (TP1–TP4).")
                logger.info("Demo entry rejected for %s %s: four validated TP levels are required.", symbol, timeframe)
                conn.commit()
                return
            fx_rate, fx_rate_source = _quote_to_ngn_demo_rate(symbol)
            if fx_rate is None:
                diagnostics.update(status="REJECTED", reason="Quote-currency-to-NGN conversion rate unavailable for demo position sizing.")
                logger.info("Demo entry rejected for %s %s: quote-currency-to-NGN conversion rate unavailable.", symbol, timeframe)
            if fx_rate is not None:
                try:
                    contract_size = 100.0 if symbol == "XAUUSD" else 1.0 if symbol == "BTCUSD" else 100_000.0
                    leverage = float(os.getenv("DEMO_LEVERAGE", "200"))
                    margin_per_lot_quote = None
                    if symbol == "BTCUSD":
                        # Crypto CFD margin is not determined by account leverage.
                        # Use a conservative 0.5% estimate unless explicitly configured.
                        margin_rate = float(os.getenv("DEMO_BTCUSD_MARGIN_RATE", "0.005"))
                        if not math.isfinite(margin_rate) or not 0 < margin_rate <= 0.05:
                            raise ValueError("DEMO_BTCUSD_MARGIN_RATE must be between 0 and 0.05.")
                        margin_per_lot_quote = float(entry) * contract_size * margin_rate
                    from app.risk_calculator import calculate_position_size
                    sizing = calculate_position_size(
                        symbol=symbol, side=signal["status"],
                        balance=float(account["balance"]), risk_pct=float(account.get("risk_per_trade_pct") or DEFAULT_RISK_PCT),
                        entry=float(entry), stop_loss=float(stop), leverage=leverage,
                        contract_size=contract_size, quote_to_account_rate=fx_rate,
                        volume_step=0.01,
                        min_volume=(DEMO_FIXED_LOTS[symbol] if symbol in DEMO_FIXED_LOTS else DEMO_MIN_DYNAMIC_LOT),
                        max_volume=(DEMO_FIXED_LOTS[symbol] if symbol in DEMO_FIXED_LOTS else DEMO_MAX_DYNAMIC_LOT),
                        margin_per_lot_quote=margin_per_lot_quote,
                    )
                    used_margin = conn.execute(
                        "SELECT COALESCE(SUM(estimated_margin),0) AS total FROM goldsight_demo_trades WHERE status='OPEN'"
                    ).fetchone()["total"]
                    # Preserve a 50% free-margin buffer; do not consume the
                    # entire demo balance with estimated margin requirements.
                    # Selected fixed volumes are used only when they stay within the selected
                    # account risk budget; remaining supported Forex pairs use risk-sized volume.
                    risk_ok = sizing["status"] == "OK" and float(sizing["estimated_loss"]) <= float(sizing["risk_budget"])
                    margin_ok = _has_margin_capacity(
                        float(account["balance"]), float(used_margin or 0),
                        float(sizing.get("estimated_margin", math.inf)),
                    )
                    if not risk_ok:
                        diagnostics.update(status="REJECTED", reason=f"Position sizing/risk budget failed at {float(account.get('risk_per_trade_pct') or DEFAULT_RISK_PCT):g}% risk (estimated loss {sizing.get('estimated_loss')} versus risk budget {sizing.get('risk_budget')}).")
                        logger.info("Demo entry rejected for %s %s: position sizing/risk budget failed (status=%s estimated_loss=%s risk_budget=%s).", symbol, timeframe, sizing.get("status"), sizing.get("estimated_loss"), sizing.get("risk_budget"))
                    elif not margin_ok:
                        diagnostics.update(status="REJECTED", reason="Estimated margin exceeds the 50% utilization cap.")
                        logger.info("Demo entry rejected for %s %s: estimated margin exceeds 50%% utilization cap (used=%s new=%s equity=%s).", symbol, timeframe, used_margin, sizing.get("estimated_margin"), account["balance"])
                    if risk_ok and margin_ok:
                        diagnostics.update(status="OPENED", reason="Demo trade opened; risk and margin checks passed.", signal_status=signal.get("status"))
                        side = signal["status"]
                        signal_dt = datetime.fromisoformat(str(signal_time).replace("Z", "+00:00"))
                        signal_candle_time = int(signal_dt.timestamp())
                        conn.execute("""INSERT INTO goldsight_demo_trades
                          (setup_id,signal_key,symbol,timeframe,side,entry,stop_loss,take_profit,risk_amount,status,opened_at,signal_candle_time,lot_size,estimated_margin,quote_to_account_rate,contract_size,target_levels,confidence,staged_management,last_mark_price,tp1_close_pct,tp2_close_pct,tp3_close_pct)
                          VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'OPEN',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (device_id, signal_key) DO NOTHING""",
                          (saved_setup["id"], key, symbol, timeframe, side, float(entry), float(stop), float(targets[0]),
                           float(sizing["estimated_loss"]), now, signal_candle_time,
                           float(sizing["recommended_lot"]), float(sizing["estimated_margin"]), fx_rate, contract_size,
                           json.dumps([float(value) for value in targets[:4]]), float(saved_setup.get("confidence") or 0), True, float(entry), 0.0, 0.0, 50.0))
                except (TypeError, ValueError, KeyError) as sizing_exc:
                    diagnostics.update(status="REJECTED", reason=f"Demo position sizing error: {sizing_exc}")
                    logger.warning("Demo sizing rejected %s %s: %s", symbol, timeframe, sizing_exc)
        conn.commit()
    return trade_state_changed


def _demo_pending_result(
    trade_row: dict[str, Any] | None,
    pending_row: dict[str, Any] | None,
    open_count: int,
    same_symbol_open: bool,
    max_open_trades: int = MAX_OPEN_TRADES,
) -> tuple[str, str] | None:
    """Describe this signal's own queue state; never infer it from unrelated queue items."""
    if trade_row:
        if pending_row and "Automatically opened in the demo account" in str(pending_row.get("reason") or ""):
            return "OPENED", "Demo trade opened automatically after risk and margin checks passed."
        return "ALREADY_EXECUTED", "This setup already has a demo trade; duplicate execution was prevented."
    if not pending_row:
        return None

    status = str(pending_row.get("status") or "").upper()
    reason = str(pending_row.get("reason") or "").strip()
    if status == "REJECTED":
        return "REJECTED", reason or "The queued setup failed demo validation."
    if status == "EXPIRED":
        return "EXPIRED", reason or "The setup expired before it could be opened."
    if status == "PENDING":
        if open_count >= max_open_trades:
            return "WAITING_FOR_CAPACITY", f"All {max_open_trades} demo trade slots are occupied."
        if same_symbol_open:
            return "WAITING_FOR_SYMBOL", "A demo position for this instrument is already open."
        return "QUEUED", reason or "Setup is waiting for the next demo queue pass."
    if status == "TRIGGERED":
        return "TRIGGERED", reason or "The pending order was triggered."
    return status or "PENDING", reason or "The demo queue has not reported a final result."


def _demo_lot_size(symbol: str) -> float:
    """Return a simulation lot size without making it an entry condition."""
    return DEMO_FIXED_LOTS.get(str(symbol).upper(), 0.01)


def _drain_demo_setup_queue(conn, account, now: datetime) -> tuple[int, int]:
    """Open queued setups only after a fresh executable quote and combined-risk checks."""
    open_count = int(conn.execute(
        "SELECT count(*) AS n FROM goldsight_demo_trades WHERE status='OPEN'"
    ).fetchone()["n"])
    opened = 0
    max_open_trades = _demo_open_trade_limit(account)
    timeframe_seconds = {"5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "4h": 14400, "1w": 604800}

    while open_count < max_open_trades:
        queued = conn.execute(
            """SELECT p.id AS pending_id, p.signal_key, h.id AS setup_id,
                      h.symbol, h.timeframe, h.side, h.signal_time, h.entry,
                      h.stop_loss, h.take_profits, h.confidence,
                      h.provider AS setup_provider, h.status AS setup_status
               FROM goldsight_demo_pending_orders p
               JOIN goldsight_setup_history h ON h.id=p.setup_id
               WHERE p.status='PENDING'
               ORDER BY p.created_at ASC, p.id ASC
               LIMIT 1
               FOR UPDATE OF p""",
        ).fetchone()
        if not queued:
            break

        targets = queued.get("take_profits") or []
        if isinstance(targets, str):
            try:
                targets = json.loads(targets)
            except json.JSONDecodeError:
                targets = []
        symbol = str(queued.get("symbol") or "").upper()
        side = str(queued.get("side") or "").upper()
        timeframe = str(queued.get("timeframe") or "").lower()
        if (
            symbol not in DEMO_SUPPORTED_SYMBOLS
            or side not in {"BUY", "SELL"}
            or not _valid_four_targets(side, queued.get("entry"), queued.get("stop_loss"), targets)
        ):
            conn.execute(
                "UPDATE goldsight_demo_pending_orders SET status='REJECTED', reason=%s WHERE id=%s",
                ("Saved setup must contain four valid, correctly ordered take-profit levels.", queued["pending_id"]),
            )
            continue

        signal_time = queued["signal_time"]
        if signal_time.tzinfo is None:
            signal_time = signal_time.replace(tzinfo=timezone.utc)
        age_seconds = (now - signal_time).total_seconds()
        max_age = timeframe_seconds.get(timeframe)
        if max_age is None or age_seconds > max_age * 2 or age_seconds < 0:
            conn.execute(
                "UPDATE goldsight_demo_pending_orders SET status='EXPIRED', reason='Setup expired before automatic demo entry.' WHERE id=%s",
                (queued["pending_id"],),
            )
            continue

        setup_status = str(queued.get("setup_status") or "").upper()
        if setup_status not in {"DETECTED", "ACTIVE"}:
            conn.execute(
                "UPDATE goldsight_demo_pending_orders SET status='EXPIRED', reason=%s WHERE id=%s",
                ("Setup History has already invalidated or completed this setup.", queued["pending_id"]),
            )
            continue

        try:
            from app.market_data_manager import get_tracked_quote
            execution_quote = get_tracked_quote(symbol) or {}
        except Exception:
            execution_quote = {}
        entry_check = _validate_demo_entry_quote(
            symbol=symbol,
            side=side,
            planned_entry=float(queued["entry"]),
            stop_loss=float(queued["stop_loss"]),
            take_profits=targets,
            setup_provider=queued.get("setup_provider"),
            signal_time=signal_time,
            quote=execution_quote,
            now=now,
        )
        if entry_check["status"] == "WAIT":
            # Keep FIFO order. A temporary provider outage must not create a stale fill.
            break
        if entry_check["status"] != "READY":
            conn.execute(
                "UPDATE goldsight_demo_pending_orders SET status='EXPIRED', reason=%s WHERE id=%s",
                (str(entry_check.get("reason") or "Executable entry validation failed.")[:500], queued["pending_id"]),
            )
            continue

        execution_entry = float(entry_check["entry"])
        stop = float(queued["stop_loss"])
        if not _valid_four_targets(side, execution_entry, stop, targets):
            conn.execute(
                "UPDATE goldsight_demo_pending_orders SET status='EXPIRED', reason='Live executable price invalidated the saved target layout.' WHERE id=%s",
                (queued["pending_id"],),
            )
            continue

        same_symbol_open = conn.execute(
            "SELECT 1 FROM goldsight_demo_trades WHERE symbol=%s AND status='OPEN' LIMIT 1",
            (symbol,),
        ).fetchone()
        if same_symbol_open:
            # Keep FIFO ordering; retry this setup after the existing position closes.
            break

        used_margin = float(conn.execute(
            "SELECT COALESCE(SUM(estimated_margin),0) AS total FROM goldsight_demo_trades WHERE status='OPEN'"
        ).fetchone()["total"] or 0)
        open_risk_ngn = _open_demo_risk_exposure(conn)
        effective_risk_pct = _effective_demo_risk_pct(account, open_risk_ngn)
        if effective_risk_pct < MIN_RISK_PCT:
            # Wait for another position to close or scale out; do not exceed the account-wide risk ceiling.
            break

        sizing = demo_sizing_preview(
            symbol=symbol, side=side, entry=execution_entry, stop_loss=stop,
            balance=float(account["balance"]), used_margin=used_margin,
            risk_pct=effective_risk_pct,
        )
        if sizing.get("status") != "PASS":
            # The setup can be retried while it remains fresh if risk or margin capacity improves.
            break

        risk_amount = float(sizing["estimated_loss_ngn"])
        lot_size = float(sizing.get("recommended_lot") or DEMO_FIXED_LOTS.get(symbol) or 0.0)
        contract_size = 100.0 if symbol == "XAUUSD" else 1.0 if symbol == "BTCUSD" else 100_000.0
        quote_rate = float(sizing["quote_to_ngn_rate"])
        inserted = conn.execute(
            """INSERT INTO goldsight_demo_trades
               (setup_id,signal_key,symbol,timeframe,side,entry,stop_loss,take_profit,
                risk_amount,status,opened_at,signal_candle_time,lot_size,
                estimated_margin,quote_to_account_rate,contract_size,target_levels,
                confidence,staged_management,last_mark_price,tp1_close_pct,tp2_close_pct,tp3_close_pct)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'OPEN',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (device_id, signal_key) DO NOTHING
               RETURNING id""",
            (
                queued["setup_id"], queued["signal_key"], symbol, timeframe, side,
                execution_entry, stop, float(targets[0]), risk_amount, now,
                int(signal_time.timestamp()), lot_size, float(sizing["estimated_margin_ngn"]),
                quote_rate, contract_size, json.dumps([float(value) for value in targets[:4]]),
                float(queued.get("confidence") or 0), True, execution_entry, 0.0, 0.0, 50.0,
            ),
        ).fetchone()
        conn.execute(
            """UPDATE goldsight_demo_pending_orders
               SET status='TRIGGERED', triggered_at=%s, reason=%s
               WHERE id=%s""",
            (
                now,
                "Automatically opened at a fresh same-provider executable quote after risk and margin checks passed."
                if inserted else "This setup already has a demo trade; duplicate execution prevented.",
                queued["pending_id"],
            ),
        )
        if inserted:
            opened += 1
            open_count += 1

    remaining = int(conn.execute(
        "SELECT count(*) AS n FROM goldsight_demo_pending_orders WHERE status='PENDING'"
    ).fetchone()["n"])
    return opened, remaining



def process_demo_market(
    symbol: str,
    timeframe: str,
    market_data: dict[str, Any],
    allow_new_entries: bool = True,
    _connection=None,
    _queue_state: dict[str, Any] | None = None,
    device_id: str = LEGACY_DEVICE_ID,
) -> None:
    """Manage existing simulated positions and queue eligible automatic entries.

    Existing positions are managed only from completed market candles. New
    entries are considered only when the account's Auto Trade setting is ON.
    Pending setups are revalidated for expiry, supported symbol, trade levels,
    fixed-volume risk and margin before opening. Auto Trade OFF leaves new
    setups for explicit manual approval through the Take This Trade endpoint.
    This function never submits broker orders.
    """
    diagnostics = {"status": "NOT_EVALUATED", "reason": "No persisted BUY/SELL setup was supplied."}
    market_data["demo_entry_diagnostics"] = diagnostics
    if not database_configured():
        diagnostics.update(status="DISABLED", reason="Persistent demo database is not configured.")
        return

    # Existing positions are managed from completed candles only. The batch
    # runner supplies one shared connection for every instrument in this poll.
    signal = market_data.get("signal") if isinstance(market_data.get("signal"), dict) else {}
    side = str(signal.get("status") or signal.get("side") or "").upper()
    signal_time = signal.get("signal_time")
    queued_this_signal = False
    opened = 0
    remaining = 0
    now = datetime.now(timezone.utc)

    connection_context = psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) if _connection is None else nullcontext(_connection)
    with connection_context as conn:
        _set_device_scope(conn, device_id)
        # Hold this device's account lock across position management and queue
        # processing, then refresh its balance only when an exit changed it.
        account = _account(conn, for_update=True)
        managed_changed = False
        # Always let the tick tracker update open-position marks. The manager
        # independently validates quote freshness and source identity; it only
        # uses candles when a live, completed, same-provider bar is available.
        managed_changed = _manage_demo_market(
            symbol, timeframe, market_data, allow_new_entries=False, connection=conn
        )
        if managed_changed:
            account = _account(conn)

        # Every generated signal is looked up in Setup History whether or not
        # Auto Trade is enabled, so its execution decision is auditable.
        signal_key = None
        matched_setup = False
        setup = None
        if side in {"BUY", "SELL"}:
            if not signal_time:
                diagnostics.update(
                    status="SKIPPED",
                    reason="The BUY/SELL signal has no candle timestamp, so it cannot be matched safely to Setup History.",
                )
            else:
                try:
                    signal_key = _demo_signal_key(symbol, timeframe, str(side), str(signal_time))
                except (TypeError, ValueError):
                    diagnostics.update(status="SKIPPED", reason="The BUY/SELL signal timestamp is invalid.")
                if signal_key:
                    setup = conn.execute(
                        """SELECT id, signal_key, symbol, timeframe, side, entry, status AS setup_status
                           FROM goldsight_setup_history
                           WHERE signal_key=%s AND UPPER(symbol)=UPPER(%s)
                             AND LOWER(timeframe)=LOWER(%s) AND UPPER(side)=UPPER(%s)""",
                        (signal_key, symbol, timeframe, side),
                    ).fetchone()
                    matched_setup = setup is not None
                    if not setup:
                        diagnostics.update(
                            status="SETUP_NOT_PERSISTED",
                            reason=(
                                "The generated BUY/SELL signal could not be found in Setup History "
                                f"({symbol} {timeframe} at {signal_time})."
                            ),
                        )
                    elif str(setup.get("setup_status") or "").upper() == "CAPACITY_BLOCKED":
                        diagnostics.update(
                            status="SKIPPED",
                            reason="The signal was retained in Setup History but blocked by the per-instrument setup capacity.",
                        )
                    elif not account.get("auto_trade"):
                        diagnostics.update(
                            status="MANUAL_APPROVAL_REQUIRED",
                            reason="Auto Trade is OFF. The setup remains in Setup History and waits for manual approval.",
                        )
                    else:
                        result = conn.execute(
                            """INSERT INTO goldsight_demo_pending_orders
                               (signal_key,setup_id,symbol,timeframe,side,order_type,entry,created_at,status)
                               VALUES (%s,%s,%s,%s,%s,'AUTO',%s,%s,'PENDING')
                               ON CONFLICT (device_id, signal_key) DO NOTHING
                               RETURNING id""",
                            (
                                setup["signal_key"], setup["id"], setup["symbol"],
                                setup["timeframe"], setup["side"], float(setup["entry"]), now,
                            ),
                        ).fetchone()
                        queued_this_signal = result is not None
                        if result:
                            diagnostics.update(status="QUEUED", reason="Setup accepted for automatic demo execution.")
                        else:
                            diagnostics.update(status="ALREADY_QUEUED", reason="This setup already has a demo execution request; duplicate queueing was prevented.")

        should_drain_queue = (
            _queue_state is None
            or not bool(_queue_state.get("drained"))
            or managed_changed
            or queued_this_signal
        )
        if should_drain_queue and account.get("auto_trade"):
            opened, remaining = _drain_demo_setup_queue(conn, account, now)
            if _queue_state is not None:
                _queue_state["drained"] = True
                _queue_state["remaining"] = remaining
        else:
            opened = 0
            remaining = int(_queue_state.get("remaining") or 0)
        if signal_key and matched_setup and account.get("auto_trade"):
            trade_row = conn.execute(
                "SELECT id, status FROM goldsight_demo_trades WHERE signal_key=%s",
                (signal_key,),
            ).fetchone()
            pending_row = conn.execute(
                "SELECT status, reason FROM goldsight_demo_pending_orders WHERE signal_key=%s",
                (signal_key,),
            ).fetchone()
            open_count = int(conn.execute(
                "SELECT count(*) AS n FROM goldsight_demo_trades WHERE status='OPEN'"
            ).fetchone()["n"])
            same_symbol_open = bool(conn.execute(
                "SELECT 1 FROM goldsight_demo_trades WHERE symbol=%s AND status='OPEN' LIMIT 1",
                (symbol,),
            ).fetchone())
            resolved = _demo_pending_result(trade_row, pending_row, open_count, same_symbol_open, _demo_open_trade_limit(account))
            if resolved:
                diagnostics.update(status=resolved[0], reason=resolved[1])

        if signal_key and matched_setup:
            conn.execute(
                """UPDATE goldsight_setup_history
                   SET demo_execution_status=%s, demo_execution_reason=%s,
                       demo_execution_updated_at=%s
                   WHERE signal_key=%s
                     AND COALESCE(demo_execution_status, '') <> 'OPENED'""",
                (
                    str(diagnostics.get("status") or "NOT_EVALUATED")[:40],
                    str(diagnostics.get("reason") or "")[:500] or None,
                    now, signal_key,
                ),
            )
        elif side not in {"BUY", "SELL"} and diagnostics["status"] == "NOT_EVALUATED":
            diagnostics.update(status="NO_NEW_SETUP", reason="No BUY/SELL setup was supplied by this market scan.")

        conn.commit()

    market_data["demo_entry_diagnostics"] = diagnostics




def process_demo_market_batch(
    items: list[tuple[str, str, dict[str, Any], bool]],
    _connection=None,
) -> dict[str, Any]:
    """Process the market scan independently for every registered device account."""
    from time import perf_counter

    started = perf_counter()
    durations: list[float] = []
    if not items:
        return {"duration_seconds": 0.0, "item_durations_seconds": []}
    if not database_configured():
        for _, _, market_data, _ in items:
            market_data["demo_entry_diagnostics"] = {"status": "DISABLED", "reason": "Persistent demo database is not configured."}
        return {"duration_seconds": 0.0, "item_durations_seconds": [0.0 for _ in items]}

    context = psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) if _connection is None else nullcontext(_connection)
    with context as conn:
        devices = conn.execute("SELECT device_id FROM goldsight_demo_devices ORDER BY created_at,device_id").fetchall()
        for device in devices:
            device_id = str(device["device_id"])
            queue_state: dict[str, Any] = {"drained": False, "remaining": 0}
            for symbol, timeframe, market_data, allow_new_entries in items:
                item_started = perf_counter()
                try:
                    process_demo_market(
                        symbol, timeframe, market_data, allow_new_entries,
                        _connection=conn, _queue_state=queue_state, device_id=device_id,
                    )
                except Exception as exc:
                    try:
                        conn.rollback()
                    except Exception:
                        logger.exception("Demo batch rollback failed for %s %s.", symbol, timeframe)
                    logger.warning("Device demo batch failed for %s %s (%s): %s", symbol, timeframe, device_id[:8], type(exc).__name__)
                    market_data["demo_entry_diagnostics"] = {
                        "status": "ERROR",
                        "reason": "Demo storage or execution processing is temporarily unavailable.",
                    }
                durations.append(round(perf_counter() - item_started, 3))
    return {"duration_seconds": round(perf_counter() - started, 3), "item_durations_seconds": durations}



def get_demo_management_symbols(_connection=None, device_id: str | None = None) -> list[str]:
    """Return instruments with open positions or pending entries.

    With no device_id, aggregate the registered installations. A device_id
    limits the result to one installation, which is useful for diagnostics.
    """
    if not database_configured():
        return []
    context = (
        psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row)
        if _connection is None else nullcontext(_connection)
    )
    with context as conn:
        if device_id:
            _set_device_scope(conn, normalize_demo_device_id(device_id))
            rows = conn.execute(
                """SELECT symbol FROM goldsight_demo_trades WHERE status='OPEN'
                   UNION
                   SELECT symbol FROM goldsight_demo_pending_orders WHERE status='PENDING'
                   ORDER BY symbol"""
            ).fetchall()
            return sorted({
                str(row.get("symbol") or "").upper()
                for row in rows
                if str(row.get("symbol") or "").upper() in DEMO_SUPPORTED_SYMBOLS
            })

        rows_by_symbol: set[str] = set()
        devices = conn.execute(
            "SELECT device_id FROM goldsight_demo_devices ORDER BY created_at,device_id"
        ).fetchall()
        for device in devices:
            _set_device_scope(conn, str(device["device_id"]))
            rows = conn.execute(
                """SELECT symbol FROM goldsight_demo_trades WHERE status='OPEN'
                   UNION
                   SELECT symbol FROM goldsight_demo_pending_orders WHERE status='PENDING'
                   ORDER BY symbol"""
            ).fetchall()
            rows_by_symbol.update(
                str(row.get("symbol") or "").upper()
                for row in rows
                if str(row.get("symbol") or "").upper() in DEMO_SUPPORTED_SYMBOLS
            )
        return sorted(rows_by_symbol)


def process_demo_quote_management_batch() -> dict[str, Any]:
    """Manage every device's open simulated positions from fresh tracked quotes."""
    from time import perf_counter

    started = perf_counter()
    if not database_configured():
        return {"duration_seconds": 0.0, "item_durations_seconds": [], "symbols": [], "status": "DISABLED"}
    with psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) as conn:
        devices = conn.execute("SELECT device_id FROM goldsight_demo_devices ORDER BY created_at,device_id").fetchall()
        symbols: set[str] = set()
        for device in devices:
            _set_device_scope(conn, str(device["device_id"]))
            symbols.update(get_demo_management_symbols(_connection=conn))
        ordered = sorted(symbols)
        if not ordered:
            return {"duration_seconds": round(perf_counter() - started, 3), "item_durations_seconds": [], "symbols": [], "status": "IDLE"}
        items = [
            (symbol, "5m", {"symbol": symbol, "timeframe": "5m", "status": "OFFLINE", "candles": [], "signal": {"status": "NO SETUP"}}, False)
            for symbol in ordered
        ]
        metrics = process_demo_market_batch(items, _connection=conn)
        return {**metrics, "symbols": ordered, "status": "MANAGED"}



def take_demo_setup(setup_id: int, device_id: str) -> dict[str, Any]:
    """Open one persisted setup after live-entry, account-risk and margin validation."""
    if not database_configured():
        raise RuntimeError("Demo trading requires DATABASE_URL.")
    initialize_demo_store()
    now = datetime.now(timezone.utc)
    with psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) as conn:
        _set_device_scope(conn, normalize_demo_device_id(device_id))
        _register_demo_device(conn, device_id)
        account = _account(conn, for_update=True)
        setup = conn.execute(
            "SELECT * FROM goldsight_setup_history WHERE id=%s FOR SHARE", (setup_id,)
        ).fetchone()
        if not setup:
            raise ValueError("This setup is no longer available in Setup History.")

        side = str(setup.get("side") or "").upper()
        symbol = str(setup.get("symbol") or "").upper()
        timeframe = str(setup.get("timeframe") or "15m").lower()
        planned_entry = float(setup.get("entry") or 0)
        stop = float(setup.get("stop_loss") or 0)
        targets = setup.get("take_profits") or []
        if isinstance(targets, str):
            targets = json.loads(targets)
        if (
            symbol not in DEMO_SUPPORTED_SYMBOLS or side not in {"BUY", "SELL"}
            or not _valid_four_targets(side, planned_entry, stop, targets)
        ):
            raise ValueError("This setup requires four valid, correctly ordered take-profit levels (TP1–TP4).")

        key = str(setup.get("signal_key") or "")
        if not key:
            raise ValueError("This setup has no valid unique identifier.")
        if conn.execute("SELECT 1 FROM goldsight_demo_trades WHERE signal_key=%s", (key,)).fetchone():
            raise ValueError("This setup has already been taken.")

        opened = int(conn.execute(
            "SELECT count(*) AS n FROM goldsight_demo_trades WHERE status='OPEN'"
        ).fetchone()["n"])
        max_open_trades = _demo_open_trade_limit(account)
        if opened >= max_open_trades:
            raise ValueError(f"The demo account already has {max_open_trades} open trades.")
        if conn.execute(
            "SELECT 1 FROM goldsight_demo_trades WHERE symbol=%s AND status='OPEN'", (symbol,)
        ).fetchone():
            raise ValueError("A demo trade is already open for this instrument.")

        signal_time = setup.get("signal_time")
        if not isinstance(signal_time, datetime):
            raise ValueError("This setup has no valid signal timestamp and cannot be taken.")
        if signal_time.tzinfo is None:
            signal_time = signal_time.replace(tzinfo=timezone.utc)
        max_age_seconds = {
            "5m": 300, "15m": 900, "30m": 1800,
            "1h": 3600, "4h": 14400, "1w": 604800,
        }.get(timeframe)
        age_seconds = (now - signal_time).total_seconds()
        if max_age_seconds is None or age_seconds < 0 or age_seconds > max_age_seconds * 2:
            raise ValueError("This setup has expired. Take a current validated setup instead.")
        setup_status = str(setup.get("status") or "ACTIVE").upper()
        if setup_status not in {"ACTIVE", "DETECTED"}:
            raise ValueError("This setup is no longer active and cannot be taken.")

        try:
            from app.market_data_manager import get_tracked_quote
            quote = get_tracked_quote(symbol) or {}
        except Exception:
            quote = {}
        entry_check = _validate_demo_entry_quote(
            symbol=symbol,
            side=side,
            planned_entry=planned_entry,
            stop_loss=stop,
            take_profits=targets,
            setup_provider=setup.get("provider"),
            signal_time=signal_time,
            quote=quote,
            now=now,
        )
        if entry_check["status"] != "READY":
            raise ValueError(str(entry_check.get("reason") or "A fresh same-provider executable quote is required."))
        execution_entry = float(entry_check["entry"])
        if not _valid_four_targets(side, execution_entry, stop, targets):
            raise ValueError("The live executable price invalidated the saved TP/SL levels.")

        open_risk_ngn = _open_demo_risk_exposure(conn)
        effective_risk_pct = _effective_demo_risk_pct(account, open_risk_ngn)
        if effective_risk_pct < MIN_RISK_PCT:
            raise ValueError(
                f"The account-wide {MAX_TOTAL_OPEN_RISK_PCT:g}% open-risk limit has been reached."
            )
        used_margin = float(conn.execute(
            "SELECT COALESCE(SUM(estimated_margin),0) AS total FROM goldsight_demo_trades WHERE status='OPEN'"
        ).fetchone()["total"] or 0)
        sizing = demo_sizing_preview(
            symbol=symbol, side=side, entry=execution_entry, stop_loss=stop,
            balance=float(account["balance"]), used_margin=used_margin,
            risk_pct=effective_risk_pct,
        )
        if sizing.get("status") != "PASS":
            raise ValueError(str(sizing.get("reason") or "Demo risk or margin checks failed."))

        candle_time = int(signal_time.timestamp())
        lot_size = float(sizing.get("recommended_lot") or DEMO_FIXED_LOTS.get(symbol) or 0.0)
        contract_size = 100.0 if symbol == "XAUUSD" else 1.0 if symbol == "BTCUSD" else 100_000.0
        conn.execute(
            """INSERT INTO goldsight_demo_trades
               (setup_id,signal_key,symbol,timeframe,side,entry,stop_loss,take_profit,risk_amount,
                status,opened_at,signal_candle_time,lot_size,estimated_margin,quote_to_account_rate,
                contract_size,target_levels,confidence,staged_management,last_mark_price,tp1_close_pct,tp2_close_pct,tp3_close_pct)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'OPEN',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (
                setup["id"], key, symbol, timeframe, side, execution_entry, stop, float(targets[0]),
                float(sizing["estimated_loss_ngn"]), now, candle_time, lot_size,
                float(sizing["estimated_margin_ngn"]), float(sizing["quote_to_ngn_rate"]),
                contract_size, json.dumps([float(value) for value in targets[:4]]),
                float(setup.get("confidence") or 0), True, execution_entry, 0.0, 0.0, 50.0,
            ),
        )
        conn.execute(
            """UPDATE goldsight_setup_history
               SET demo_execution_status='OPENED',
                   demo_execution_reason='Demo trade opened manually after live quote, risk and margin validation.',
                   demo_execution_updated_at=%s WHERE id=%s""",
            (now, setup["id"]),
        )
        conn.commit()
    return get_demo_account(device_id)



def close_demo_trade(trade_id: int, device_id: str) -> dict[str, Any]:
    """Manually close an open paper position at the latest available demo mark."""
    if not database_configured():
        raise RuntimeError("Demo trading requires DATABASE_URL.")
    initialize_demo_store()
    now = datetime.now(timezone.utc)
    with psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) as conn:
        _set_device_scope(conn, normalize_demo_device_id(device_id))
        _register_demo_device(conn, device_id)
        account = _account(conn, for_update=True)
        trade = conn.execute("SELECT * FROM goldsight_demo_trades WHERE id=%s FOR UPDATE", (trade_id,)).fetchone()
        if not trade or trade.get("status") != "OPEN":
            raise ValueError("This demo trade is no longer open.")

        # Prefer a fresh tracked executable side; fall back to the latest completed-candle mark.
        exit_price = None
        try:
            from app.market_data_manager import get_tracked_quote
            quote = get_tracked_quote(str(trade["symbol"]).upper())
            if quote.get("status") == "LIVE":
                exit_price = quote.get("bid") if trade["side"] == "BUY" else quote.get("ask")
        except Exception:
            exit_price = None
        if exit_price is None or not math.isfinite(float(exit_price)) or float(exit_price) <= 0:
            exit_price = trade.get("last_mark_price") or trade["entry"]
        exit_price = float(exit_price)

        distance = abs(float(trade["entry"]) - float(trade["stop_loss"]))
        direction = 1 if trade["side"] == "BUY" else -1
        tp1_done = bool(trade.get("tp1_done"))
        tp2_done = bool(trade.get("tp2_done"))
        remaining_fraction = _remaining_trade_fraction(trade)
        partial_pnl = float(trade.get("partial_pnl") or 0)
        remaining_lot = float(trade.get("lot_size") or 0)
        if remaining_lot > 0 and trade.get("contract_size") and trade.get("quote_to_account_rate"):
            remaining_pnl = (
                (exit_price - float(trade["entry"])) * direction * remaining_lot
                * float(trade["contract_size"]) * float(trade["quote_to_account_rate"])
            )
        else:
            remaining_pnl = float(trade["risk_amount"]) * remaining_fraction * (
                ((exit_price - float(trade["entry"])) * direction / distance) if distance else 0
            )
        pnl = partial_pnl + remaining_pnl
        conn.execute(
            """UPDATE goldsight_demo_trades
               SET status='CLOSED',closed_at=%s,exit_price=%s,pnl=%s,close_reason='MANUAL',last_mark_price=%s
               WHERE id=%s""",
            (now, exit_price, pnl, exit_price, trade_id),
        )
        conn.execute(
            "UPDATE goldsight_demo_account SET balance=balance+%s,updated_at=%s WHERE id=1",
            (remaining_pnl, now),
        )
        conn.execute(
            """INSERT INTO goldsight_demo_trade_events
               (trade_id,event_type,price,volume_closed,pnl,occurred_at)
               VALUES (%s,'MANUAL',%s,%s,%s,%s)""",
            (trade_id, exit_price, remaining_lot, remaining_pnl, now),
        )
        conn.commit()
    return get_demo_account(device_id)


def set_demo_risk(risk_pct: Any, device_id: str) -> dict[str, Any]:
    """Persist the account-wide demo risk setting used by every automatic/manual entry."""
    validated = validate_demo_risk_pct(risk_pct)
    if not database_configured():
        raise RuntimeError("Demo trading requires DATABASE_URL.")
    initialize_demo_store()
    now = datetime.now(timezone.utc)
    with psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) as conn:
        _set_device_scope(conn, normalize_demo_device_id(device_id))
        _register_demo_device(conn, device_id)
        _account(conn, for_update=True)
        conn.execute(
            "UPDATE goldsight_demo_account SET risk_per_trade_pct=%s, updated_at=%s WHERE id=1",
            (validated, now),
        )
        conn.commit()
    return get_demo_account(device_id)


def set_demo_max_open_trades(max_open_trades: Any, device_id: str) -> dict[str, Any]:
    """Persist the account-wide concurrent demo position limit (1-3)."""
    validated = validate_demo_max_open_trades(max_open_trades)
    if not database_configured():
        raise RuntimeError("Demo trading requires DATABASE_URL.")
    initialize_demo_store()
    now = datetime.now(timezone.utc)
    with psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) as conn:
        _set_device_scope(conn, normalize_demo_device_id(device_id))
        _register_demo_device(conn, device_id)
        _account(conn, for_update=True)
        conn.execute(
            "UPDATE goldsight_demo_account SET max_open_trades=%s, updated_at=%s WHERE id=1",
            (validated, now),
        )
        conn.commit()
    return get_demo_account(device_id)


def set_demo_automation(enabled: bool, device_id: str) -> dict[str, Any]:
    """Persist the user automatic demo execution preference."""
    if not database_configured():
        raise RuntimeError("Demo trading requires DATABASE_URL.")
    initialize_demo_store()
    with psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) as conn:
        _set_device_scope(conn, normalize_demo_device_id(device_id))
        _register_demo_device(conn, device_id)
        updated = conn.execute(
            "UPDATE goldsight_demo_account SET auto_trade=%s, updated_at=%s WHERE id=1",
            (bool(enabled), datetime.now(timezone.utc)),
        ).rowcount
        if not updated:
            raise RuntimeError("Demo account is not initialized.")
        conn.commit()
    return get_demo_account(device_id)

def _recover_legacy_break_even_demo_trades(conn) -> int:
    """Reconcile legacy break-even exits against the exact linked setup history.

    Target progress is authoritative. If the original saved SL was later hit,
    book reached TP slices and close the remainder at that original SL. If it
    was not hit, reopen the position at the saved SL for normal live marking.
    """
    rows = conn.execute("""
      SELECT d.*,
             h.id AS linked_setup_id,
             h.stop_loss AS setup_original_stop_loss,
             h.take_profits AS setup_take_profits,
             h.status AS setup_status,
             h.reached_target AS setup_reached_target,
             h.targets_hit AS setup_targets_hit,
             e.id AS legacy_exit_event_id,
             e.volume_closed AS legacy_exit_volume,
             (
               SELECT n.created_at
               FROM goldsight_notifications n
               WHERE n.event_key='trade-outcome:' || h.id::text || ':SL'
               ORDER BY n.created_at DESC
               LIMIT 1
             ) AS setup_original_sl_at
      FROM goldsight_demo_trades d
      JOIN LATERAL (
        SELECT h.*
        FROM goldsight_setup_history h
        WHERE (
          d.setup_id IS NOT NULL AND h.id=d.setup_id
        ) OR (
          d.setup_id IS NULL AND h.symbol=d.symbol AND h.timeframe=d.timeframe
          AND h.side=d.side
          AND EXTRACT(EPOCH FROM h.signal_time)::BIGINT=d.signal_candle_time
        )
        ORDER BY CASE WHEN h.id=d.setup_id THEN 0 ELSE 1 END
        LIMIT 1
      ) h ON TRUE
      JOIN LATERAL (
        SELECT e.*
        FROM goldsight_demo_trade_events e
        WHERE e.trade_id=d.id
        ORDER BY e.occurred_at DESC,e.id DESC
        LIMIT 1
      ) e ON e.event_type='SL'
         AND e.price IS NOT NULL
         AND ABS(e.price-d.entry) <= GREATEST(ABS(d.entry)*1e-8,1e-8)
      WHERE d.status='CLOSED'
        AND d.closed_at IS NOT NULL
        AND d.exit_price IS NOT NULL
        AND ABS(d.exit_price-d.entry) <= GREATEST(ABS(d.entry)*1e-8,1e-8)
        AND d.stop_loss IS NOT NULL
        AND ABS(d.stop_loss-d.entry) <= GREATEST(ABS(d.entry)*1e-8,1e-8)
        AND (
          h.status IN ('TP1_HIT','TP2_HIT','TP3_HIT')
          OR COALESCE(h.reached_target,0) > 0
          OR jsonb_array_length(COALESCE(h.targets_hit,'[]'::jsonb)) > 0
        )
        AND e.volume_closed IS NOT NULL AND e.volume_closed > 0
      ORDER BY d.closed_at,d.id
      FOR UPDATE OF d
    """).fetchall()

    recovered = 0
    now = datetime.now(timezone.utc)
    for row in rows:
        trade = dict(row)
        original_stop = trade.get("setup_original_stop_loss")
        entry = float(trade["entry"])
        side = str(trade["side"]).upper()
        if not _valid_trade_levels(side, entry, original_stop, float(trade["take_profit"])):
            continue

        try:
            raw_targets = trade.get("target_levels") or trade.get("setup_take_profits") or []
            targets = json.loads(raw_targets) if isinstance(raw_targets, str) else list(raw_targets)
            targets = [float(value) for value in targets if math.isfinite(float(value)) and float(value) > 0]
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        if len(targets) < 2:
            continue
        trade["setup_status"] = str(trade.get("setup_status") or "").upper()
        hit_indices = _demo_history_target_indices(trade)
        hit_indices = {index for index in hit_indices if 0 <= index < min(len(targets), 3)}
        if not hit_indices:
            continue

        flags = [
            bool(trade.get("tp1_done")),
            bool(trade.get("tp2_done")),
            bool(trade.get("tp3_done")),
        ]
        remaining_fraction = _remaining_trade_fraction(trade)
        closed_volume = float(trade.get("legacy_exit_volume") or 0)
        if remaining_fraction <= 0 or closed_volume <= 0:
            continue
        original_lot = closed_volume / remaining_fraction
        remaining_lot = closed_volume
        trade["stop_loss"] = float(original_stop)
        trade["lot_size"] = original_lot
        tp_percentages = _tp_scaleout_percentages(trade)
        partial_pnl = float(trade.get("partial_pnl") or 0)
        newly_realized = 0.0
        target_events: list[tuple[str, float, float, float]] = []

        for index in sorted(hit_indices):
            if flags[index]:
                continue
            close_pct = tp_percentages[index] if index < 3 else 0.0
            qty = min(remaining_lot, original_lot * close_pct / 100.0)
            event_pnl = _demo_slice_pnl(trade, qty, targets[index], original_lot)
            newly_realized += event_pnl
            target_events.append((f"TP{index + 1}", targets[index], qty, event_pnl))
            remaining_lot = max(0.0, remaining_lot - qty)
            flags[index] = True

        if remaining_lot <= 0:
            continue
        partial_after_targets = partial_pnl + newly_realized
        event_at = trade.get("setup_original_sl_at")
        event_at = event_at or trade.get("closed_at") or now

        for event_type, event_price, volume_closed, event_pnl in target_events:
            conn.execute(
                """INSERT INTO goldsight_demo_trade_events
                   (trade_id,event_type,price,volume_closed,pnl,occurred_at)
                   VALUES (%s,%s,%s,%s,%s,%s)
                   ON CONFLICT DO NOTHING""",
                (trade["id"], event_type, event_price, volume_closed, event_pnl, event_at),
            )

        # Preserve the old entry-level exit as an audit event, not as the
        # trade's actual final stop-loss result.
        conn.execute(
            """UPDATE goldsight_demo_trade_events
               SET event_type='LEGACY_BE_RECOVERED'
               WHERE id=%s AND event_type='SL'""",
            (trade["legacy_exit_event_id"],),
        )

        if trade.get("setup_original_sl_at"):
            # The setup tracker confirms that price later reached the original
            # SL. Close the remaining volume there, retaining every TP milestone
            # reached first. This prevents reopening a position past its real SL.
            final_lot = remaining_lot
            final_pnl = _demo_slice_pnl(trade, final_lot, float(original_stop), original_lot)
            total_pnl = partial_after_targets + final_pnl
            result_reason = _demo_result_reason("SL", total_pnl)
            conn.execute(
                """UPDATE goldsight_demo_trades
                   SET status='CLOSED',closed_at=%s,exit_price=%s,pnl=%s,
                       partial_pnl=%s,close_reason=%s,stop_loss=%s,lot_size=0,
                       tp1_done=%s,tp2_done=%s,tp3_done=%s
                   WHERE id=%s AND status='CLOSED'""",
                (
                    event_at, float(original_stop), total_pnl, partial_after_targets,
                    result_reason, float(original_stop), flags[0], flags[1], flags[2], trade["id"],
                ),
            )
            conn.execute(
                """INSERT INTO goldsight_demo_trade_events
                   (trade_id,event_type,price,volume_closed,pnl,occurred_at)
                   VALUES (%s,'SL',%s,%s,%s,%s)""",
                (trade["id"], float(original_stop), final_lot, final_pnl, event_at),
            )
            balance_delta = newly_realized + final_pnl
            if balance_delta:
                conn.execute(
                    "UPDATE goldsight_demo_account SET balance=balance+%s,updated_at=%s WHERE id=1",
                    (balance_delta, now),
                )
        else:
            # No hit at the original SL: continue the position with its saved
            # stop and target milestones; the frontend will mark it from quotes.
            conn.execute(
                """UPDATE goldsight_demo_trades
                   SET status='OPEN',closed_at=NULL,exit_price=NULL,pnl=%s,
                       close_reason=NULL,stop_loss=%s,lot_size=%s,
                       tp1_done=%s,tp2_done=%s,tp3_done=%s,partial_pnl=%s
                   WHERE id=%s AND status='CLOSED'""",
                (
                    partial_after_targets, float(original_stop), remaining_lot,
                    flags[0], flags[1], flags[2], partial_after_targets, trade["id"],
                ),
            )
            if newly_realized:
                conn.execute(
                    "UPDATE goldsight_demo_account SET balance=balance+%s,updated_at=%s WHERE id=1",
                    (newly_realized, now),
                )
        recovered += 1
    return recovered



def get_demo_account(device_id: str) -> dict[str, Any]:
    if not database_configured():
        raise RuntimeError("Demo trading requires DATABASE_URL.")
    device_id = normalize_demo_device_id(device_id)
    initialize_demo_store()
    with psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) as conn:
        _claim_legacy_demo_account(conn, device_id)
        _set_device_scope(conn, device_id)
        account = conn.execute("SELECT * FROM goldsight_demo_account WHERE id=1").fetchone()
        if not account:
            return {"status": "not_created", "currency": "NGN", "trades": [], "pending_orders": [], "open_count": 0,
                    "message": "Create a demo account by choosing a starting balance in NGN."}
        _register_demo_device(conn, device_id)
        # One-time recovery for positions affected by the retired break-even
        # rule. Restore only OPEN trades from their exact saved setup; never
        # rewrite completed trade history or infer an outcome from current price.
        conn.execute("""
          UPDATE goldsight_demo_trades AS d
          SET stop_loss = h.stop_loss
          FROM goldsight_setup_history AS h
          WHERE d.status = 'OPEN'
            AND d.stop_loss = d.entry
            AND d.symbol = h.symbol
            AND d.timeframe = h.timeframe
            AND d.side = h.side
            AND (
              d.setup_id = h.id
              OR (
                d.setup_id IS NULL AND d.signal_candle_time > 0
                AND EXTRACT(EPOCH FROM h.signal_time)::BIGINT = d.signal_candle_time
              )
            )
            AND h.stop_loss > 0
            AND h.stop_loss <> d.entry
            AND (
              (d.side = 'BUY' AND h.stop_loss < d.entry)
              OR (d.side = 'SELL' AND h.stop_loss > d.entry)
            )
        """)
        _recover_legacy_break_even_demo_trades(conn)
        account = _account(conn)
        # Keep the history payload bounded, but calculate account-wide metrics
        # independently so the 100-row display limit cannot distort totals.
        trades = conn.execute(
            """SELECT d.*, h.provider AS setup_provider
               FROM goldsight_demo_trades d
               LEFT JOIN goldsight_setup_history h
                 ON h.id=d.setup_id OR (
                    d.setup_id IS NULL AND h.symbol=d.symbol AND h.timeframe=d.timeframe
                    AND h.side=d.side AND EXTRACT(EPOCH FROM h.signal_time)::BIGINT=d.signal_candle_time
                 )
               ORDER BY d.opened_at DESC LIMIT 200"""
        ).fetchall()
        pending_orders = conn.execute("SELECT * FROM goldsight_demo_pending_orders WHERE status='PENDING' ORDER BY created_at DESC LIMIT 100").fetchall()
        local_now = datetime.now(ZoneInfo("Africa/Lagos"))
        local_day_start_utc = local_now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
        today_realized_row = conn.execute(
            "SELECT COALESCE(SUM(pnl),0) AS pnl FROM goldsight_demo_trade_events WHERE occurred_at >= %s",
            (local_day_start_utc,),
        ).fetchone()
        trade_ids = [int(trade["id"]) for trade in trades]
        trade_events = conn.execute(
            """SELECT trade_id,event_type,price,volume_closed,pnl,occurred_at
               FROM goldsight_demo_trade_events
               WHERE trade_id = ANY(%s) AND event_type <> 'HISTORICAL_CLOSE'
               ORDER BY occurred_at,id""",
            (trade_ids,),
        ).fetchall() if trade_ids else []
        events_by_trade: dict[int, list[dict[str, Any]]] = {}
        for event in trade_events:
            events_by_trade.setdefault(int(event["trade_id"]), []).append({
                "event_type": event["event_type"],
                "price": float(event["price"]) if event["price"] is not None else None,
                "volume_closed": float(event["volume_closed"]) if event["volume_closed"] is not None else None,
                "pnl": round(float(event["pnl"] or 0), 2),
                "occurred_at": event["occurred_at"].isoformat(),
            })
        for trade in trades:
            trade["tp_events"] = events_by_trade.get(int(trade["id"]), [])
        totals = conn.execute("""
          SELECT COUNT(*) FILTER (WHERE status='OPEN') AS open_count,
                 COALESCE(SUM(pnl) FILTER (WHERE status='CLOSED'), 0)
                 + COALESCE(SUM(partial_pnl) FILTER (WHERE status='OPEN'), 0) AS realized_pnl
          FROM goldsight_demo_trades
        """).fetchone()
        realized = float(totals["realized_pnl"] or 0)
        open_risk_ngn = _open_demo_risk_exposure(conn)
        return {
          "status":"ok","currency":"NGN","balance":round(float(account["balance"]),2),
          "starting_balance":float(account["starting_balance"]),
          "realized_pnl":round(realized,2),
          "today_realized_pnl":round(float(today_realized_row["pnl"] or 0),2),
          "open_count":int(totals["open_count"] or 0),
          "max_open_trades":_demo_open_trade_limit(account),"risk_per_trade_pct":float(account.get("risk_per_trade_pct") or DEFAULT_RISK_PCT),
          "max_total_open_risk_pct":MAX_TOTAL_OPEN_RISK_PCT,"open_risk_ngn":round(open_risk_ngn,2),
          "max_margin_utilization_pct":MAX_MARGIN_UTILIZATION*100,
          "auto_trade":bool(account.get("auto_trade", False)),
          "management":"New demo trades require four validated targets and scale out 0% at TP1, 0% at TP2, 50% at TP3 and the final 50% at TP4. Each trade stores its own scale-out percentages, so existing positions keep the plan they were opened with. The original stop-loss remains unchanged after TP1 and TP2; there is no break-even stage. SL closes remaining volume. When a completed candle touches both SL and a target, SL is prioritized because candle data cannot prove intrabar order.",
          "sizing_note":f"Demo account started with the user's selected NGN balance of ₦{float(account['starting_balance']):,.2f}. When Auto Trade is ON, eligible persisted BUY/SELL setups may open automatically subject to this device's position cap. When OFF, new setups require explicit manual approval. Simulated P/L is not a broker statement. Live completed candles manage TP/SL outcomes.",
          "risk_engine":"SIGNAL_DRIVEN_PAPER_EXECUTION",
          "fx_rate_configured":_quote_to_ngn_demo_rate("XAUUSD")[0] is not None,
          "fx_rate_source":_quote_to_ngn_demo_rate("XAUUSD")[1],
          "supported_demo_symbols":list(DEMO_FIXED_LOTS) + list(DEMO_DYNAMIC_SYMBOLS),
          "pending_orders":[{**p,"created_at":p["created_at"].isoformat()} for p in pending_orders],
          "pending_order_count":len(pending_orders),
          "trades":[{**t,"opened_at":t["opened_at"].isoformat(),"closed_at":t["closed_at"].isoformat() if t["closed_at"] else None,"last_mark_at":t["last_mark_at"].isoformat() if t.get("last_mark_at") else None} for t in trades]
        }



def list_demo_trade_history(limit: int = 200, offset: int = 0, device_id: str = LEGACY_DEVICE_ID) -> dict[str, Any]:
    """Return the complete executed-demo ledger in stable, paginated order."""
    if not database_configured():
        raise RuntimeError("Demo trade history requires DATABASE_URL.")
    initialize_demo_store()
    with psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) as conn:
        _set_device_scope(conn, device_id)
        total = int(conn.execute(
            "SELECT COUNT(*) AS total FROM goldsight_demo_trades"
        ).fetchone()["total"] or 0)
        trades = conn.execute(
            """SELECT d.*, h.provider AS setup_provider
               FROM goldsight_demo_trades d
               LEFT JOIN goldsight_setup_history h
                 ON h.id=d.setup_id OR (
                    d.setup_id IS NULL AND h.symbol=d.symbol AND h.timeframe=d.timeframe
                    AND h.side=d.side AND EXTRACT(EPOCH FROM h.signal_time)::BIGINT=d.signal_candle_time
                 )
               ORDER BY d.opened_at DESC, d.id DESC
               LIMIT %s OFFSET %s""",
            (limit, offset),
        ).fetchall()
        trade_ids = [int(trade["id"]) for trade in trades]
        events = conn.execute(
            """SELECT trade_id,event_type,price,volume_closed,pnl,occurred_at
               FROM goldsight_demo_trade_events
               WHERE trade_id = ANY(%s) AND event_type <> 'HISTORICAL_CLOSE'
               ORDER BY occurred_at,id""",
            (trade_ids,),
        ).fetchall() if trade_ids else []
        events_by_trade: dict[int, list[dict[str, Any]]] = {}
        for event in events:
            events_by_trade.setdefault(int(event["trade_id"]), []).append({
                "event_type": event["event_type"],
                "price": float(event["price"]) if event["price"] is not None else None,
                "volume_closed": float(event["volume_closed"]) if event["volume_closed"] is not None else None,
                "pnl": round(float(event["pnl"] or 0), 2),
                "occurred_at": event["occurred_at"].isoformat(),
            })
        items = []
        for trade in trades:
            item = dict(trade)
            item["tp_events"] = events_by_trade.get(int(trade["id"]), [])
            for field in ("opened_at", "closed_at", "last_mark_at"):
                if item.get(field) is not None:
                    item[field] = item[field].isoformat()
            items.append(item)
        return {"status": "ok", "count": total, "items": items, "limit": limit, "offset": offset}


def initialize_clean_v1_demo_history() -> dict[str, Any]:
    """Archive prior V1 trading records, then start with empty setup/trade ledgers.

    Market configuration and credentials remain intact. Risk preferences are
    preserved, while Auto Trade is disabled until the clean release is verified.
    """
    if not database_configured():
        raise RuntimeError("V1 clean-history initialization requires DATABASE_URL.")

    initialize_demo_store()
    from app.setup_history import initialize_history_store
    initialize_history_store()

    now = datetime.now(timezone.utc)
    initialized = False
    with psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) as conn:
        _set_device_scope(conn, LEGACY_DEVICE_ID)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS goldsight_app_migrations (
                migration_id TEXT PRIMARY KEY,
                applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        # Multiple API workers may start together. The advisory transaction
        # lock guarantees that this release migration can apply only once.
        conn.execute("SELECT pg_advisory_xact_lock(20261210, 1)")
        applied = conn.execute(
            "SELECT migration_id FROM goldsight_app_migrations WHERE migration_id=%s",
            (V1_CLEAN_HISTORY_MIGRATION_ID,),
        ).fetchone()

        if not applied:
            # Match the normal demo-processing lock order to avoid deadlocks.
            conn.execute("SELECT id FROM goldsight_demo_account WHERE id=1 FOR UPDATE")
            conn.execute("LOCK TABLE goldsight_setup_history IN ACCESS EXCLUSIVE MODE")

            # Preserve an immutable snapshot before the new V1 ledger starts.
            # Archive tables are not read by the live app and remain available
            # for root-cause comparison after the clean start.
            archive_sources = (
                ("tradesight_v1_archive_20261210_setup_history", "goldsight_setup_history"),
                ("tradesight_v1_archive_20261210_demo_trades", "goldsight_demo_trades"),
                ("tradesight_v1_archive_20261210_demo_trade_events", "goldsight_demo_trade_events"),
                ("tradesight_v1_archive_20261210_pending_orders", "goldsight_demo_pending_orders"),
                ("tradesight_v1_archive_20261210_trading_notifications", "goldsight_notifications"),
            )
            for archive_table, source_table in archive_sources:
                conn.execute(
                    f"CREATE TABLE IF NOT EXISTS {archive_table} AS SELECT * FROM {source_table} WHERE FALSE"
                )
                if source_table == "goldsight_notifications":
                    conn.execute(
                        f"""INSERT INTO {archive_table}
                            SELECT * FROM {source_table}
                            WHERE payload ? 'order_type'
                               OR COALESCE(payload->>'type', '') = 'TRADE_OUTCOME'"""
                    )
                else:
                    conn.execute(f"INSERT INTO {archive_table} SELECT * FROM {source_table}")

            conn.execute("""
                CREATE TABLE IF NOT EXISTS tradesight_v1_archive_20261210_demo_account
                AS SELECT * FROM goldsight_demo_account WHERE FALSE
            """)
            conn.execute(
                """INSERT INTO tradesight_v1_archive_20261210_demo_account
                   SELECT * FROM goldsight_demo_account"""
            )

            # Clear only setup and demo records. Keep market data configuration,
            # provider credentials, push subscriptions and non-trading alerts.
            conn.execute("""
                DELETE FROM goldsight_notifications
                WHERE payload ? 'order_type'
                   OR COALESCE(payload->>'type', '') = 'TRADE_OUTCOME'
            """)
            conn.execute("DELETE FROM goldsight_demo_pending_orders")
            conn.execute("DELETE FROM goldsight_demo_trades")
            conn.execute("DELETE FROM goldsight_setup_history")

            # Start with Auto Trade OFF so no positions open before the fresh
            # release has been checked. Keep risk and max-position preferences.
            conn.execute(
                """UPDATE goldsight_demo_account
                   SET balance=%s, starting_balance=%s, auto_trade=FALSE, updated_at=%s
                   WHERE id=1""",
                (STARTING_BALANCE, STARTING_BALANCE, now),
            )
            conn.execute(
                "INSERT INTO goldsight_app_migrations (migration_id, applied_at) VALUES (%s, %s)",
                (V1_CLEAN_HISTORY_MIGRATION_ID, now),
            )
            initialized = True

        conn.commit()

    return {
        "status": "ok",
        "migration_id": V1_CLEAN_HISTORY_MIGRATION_ID,
        "initialized": initialized,
        "starting_balance": STARTING_BALANCE,
        "archived": True,
    }


def reset_demo_account(device_id: str) -> dict[str, Any]:
    """Reset only the requesting device's simulated account and trade ledger."""
    if not database_configured():
        raise RuntimeError("Demo trading requires DATABASE_URL.")
    device_id = normalize_demo_device_id(device_id)
    initialize_demo_store()
    now = datetime.now(timezone.utc)
    with psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) as conn:
        _set_device_scope(conn, device_id)
        account = _account(conn, for_update=True)
        starting_balance = float(account["starting_balance"])
        conn.execute("DELETE FROM goldsight_demo_pending_orders")
        conn.execute("DELETE FROM goldsight_demo_trade_events")
        conn.execute("DELETE FROM goldsight_demo_trades")
        conn.execute(
            """UPDATE goldsight_demo_account SET balance=%s, auto_trade=FALSE, updated_at=%s WHERE id=1""",
            (starting_balance, now),
        )
        conn.commit()
    return get_demo_account(device_id)
