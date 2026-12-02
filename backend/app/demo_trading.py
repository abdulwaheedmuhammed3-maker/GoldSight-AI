"""Persistent broker-aware paper-trading account; never places broker orders."""
from __future__ import annotations
import json
import logging
import math
import os
from contextlib import nullcontext
from datetime import datetime, timezone
from typing import Any
import psycopg
from psycopg.rows import dict_row
from app.setup_history import database_configured, _database_url

STARTING_BALANCE = 300_000.0
RISK_FRACTION = 0.01
MAX_OPEN_TRADES = 3
MAX_MARGIN_UTILIZATION = 0.50

# User-selected fixed volumes for the demo account.
DEMO_FIXED_LOTS = {
    "XAUUSD": 0.01, "BTCUSD": 0.03,
    "EURUSD": 0.08, "GBPUSD": 0.08, "USDJPY": 0.08,
    "AUDUSD": 0.08, "USDCAD": 0.08, "USDCHF": 0.08, "NZDUSD": 0.08, "EURGBP": 0.08,
}

logger = logging.getLogger(__name__)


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


def demo_sizing_preview(
    *, symbol: str, side: str, entry: float, stop_loss: float,
    balance: float, used_margin: float = 0.0,
) -> dict[str, Any]:
    """Preview the same fixed-volume risk and margin checks used by demo entries."""
    symbol = str(symbol).upper().strip()
    side = str(side).upper().strip()
    if symbol not in DEMO_FIXED_LOTS:
        raise ValueError("Unsupported demo symbol.")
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

    quote_rate, rate_source = _quote_to_ngn_demo_rate(symbol)
    if quote_rate is None:
        return {
            "status": "REJECTED", "symbol": symbol, "side": side,
            "configured_lot": DEMO_FIXED_LOTS[symbol], "quote_to_ngn_rate": None,
            "quote_to_ngn_rate_source": rate_source, "estimated_loss_ngn": None,
            "risk_budget_ngn": round(balance * RISK_FRACTION, 2),
            "estimated_margin_ngn": None, "used_margin_ngn": round(used_margin, 2),
            "margin_limit_ngn": round(balance * MAX_MARGIN_UTILIZATION, 2),
            "margin_capacity_ok": False, "reason": "Quote-currency-to-NGN conversion rate unavailable.",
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
        symbol=symbol, side=side, balance=balance, risk_pct=RISK_FRACTION * 100,
        entry=entry, stop_loss=stop_loss, leverage=leverage,
        contract_size=contract_size, quote_to_account_rate=quote_rate,
        volume_step=0.01, min_volume=DEMO_FIXED_LOTS[symbol],
        max_volume=DEMO_FIXED_LOTS[symbol], margin_per_lot_quote=margin_per_lot_quote,
    )
    risk_ok = sizing.get("status") == "OK" and float(sizing.get("estimated_loss", math.inf)) <= float(sizing.get("risk_budget", 0))
    margin_ok = sizing.get("status") == "OK" and _has_margin_capacity(balance, used_margin, float(sizing.get("estimated_margin", math.inf)))
    reasons = []
    if not risk_ok:
        reasons.append(
            f"Fixed lot risk exceeds the 1% budget or sizing failed (estimated loss {sizing.get('estimated_loss', sizing.get('estimated_loss_at_minimum_lot'))} NGN; budget {sizing.get('risk_budget')} NGN; sizing status {sizing.get('status')})."
        )
    if not margin_ok and sizing.get("estimated_margin") is not None:
        reasons.append("Estimated margin exceeds the 50% utilization cap.")
    return {
        "status": "PASS" if risk_ok and margin_ok else "REJECTED",
        "symbol": symbol, "side": side, "configured_lot": DEMO_FIXED_LOTS[symbol],
        "recommended_lot": sizing.get("recommended_lot", 0.0),
        "quote_to_ngn_rate": quote_rate, "quote_to_ngn_rate_source": rate_source,
        "estimated_loss_ngn": sizing.get("estimated_loss", sizing.get("estimated_loss_at_minimum_lot")),
        "risk_budget_ngn": sizing.get("risk_budget", round(balance * RISK_FRACTION, 2)),
        "estimated_margin_ngn": sizing.get("estimated_margin"),
        "used_margin_ngn": round(used_margin, 2),
        "margin_limit_ngn": round(balance * MAX_MARGIN_UTILIZATION, 2),
        "margin_capacity_ok": margin_ok, "risk_budget_ok": risk_ok,
        "reason": "Risk and margin checks passed." if not reasons else " ".join(reasons),
    }

def initialize_demo_store() -> None:
    if not database_configured():
        return
    with psycopg.connect(_database_url(), connect_timeout=8) as conn:
        conn.execute("""
          CREATE TABLE IF NOT EXISTS goldsight_demo_account (
            id INTEGER PRIMARY KEY CHECK (id=1),
            balance DOUBLE PRECISION NOT NULL,
            starting_balance DOUBLE PRECISION NOT NULL,
            auto_trade BOOLEAN NOT NULL DEFAULT TRUE,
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
        conn.execute("ALTER TABLE goldsight_demo_trades ADD COLUMN IF NOT EXISTS signal_candle_time BIGINT NOT NULL DEFAULT 0")
        conn.execute("ALTER TABLE goldsight_demo_trades ADD COLUMN IF NOT EXISTS target_levels TEXT NOT NULL DEFAULT '[]'")
        conn.execute("ALTER TABLE goldsight_demo_trades ADD COLUMN IF NOT EXISTS tp1_done BOOLEAN NOT NULL DEFAULT FALSE")
        conn.execute("ALTER TABLE goldsight_demo_trades ADD COLUMN IF NOT EXISTS tp2_done BOOLEAN NOT NULL DEFAULT FALSE")
        conn.execute("ALTER TABLE goldsight_demo_trades ADD COLUMN IF NOT EXISTS partial_pnl DOUBLE PRECISION NOT NULL DEFAULT 0")
        conn.execute("ALTER TABLE goldsight_demo_trades ADD COLUMN IF NOT EXISTS confidence DOUBLE PRECISION")
        conn.execute("ALTER TABLE goldsight_demo_trades ADD COLUMN IF NOT EXISTS staged_management BOOLEAN NOT NULL DEFAULT FALSE")
        # Preserve the original stop after staged management moves the active stop to breakeven.
        conn.execute("ALTER TABLE goldsight_demo_trades ADD COLUMN IF NOT EXISTS initial_stop_loss DOUBLE PRECISION")
        conn.execute("UPDATE goldsight_demo_trades SET initial_stop_loss=stop_loss WHERE initial_stop_loss IS NULL AND tp1_done=FALSE")
        # Nullable for historical trades; new trades reference their exact setup row.
        conn.execute("ALTER TABLE goldsight_demo_trades ADD COLUMN IF NOT EXISTS setup_id BIGINT")
        conn.execute("CREATE INDEX IF NOT EXISTS goldsight_demo_trades_setup_id_idx ON goldsight_demo_trades (setup_id)")
        conn.execute("ALTER TABLE goldsight_demo_trades ADD COLUMN IF NOT EXISTS lot_size DOUBLE PRECISION")
        conn.execute("ALTER TABLE goldsight_demo_trades ADD COLUMN IF NOT EXISTS estimated_margin DOUBLE PRECISION")
        conn.execute("ALTER TABLE goldsight_demo_trades ADD COLUMN IF NOT EXISTS quote_to_account_rate DOUBLE PRECISION")
        conn.execute("ALTER TABLE goldsight_demo_trades ADD COLUMN IF NOT EXISTS contract_size DOUBLE PRECISION")
        conn.execute("""CREATE TABLE IF NOT EXISTS goldsight_demo_pending_orders (id BIGSERIAL PRIMARY KEY, signal_key TEXT NOT NULL UNIQUE, setup_id BIGINT NOT NULL, symbol TEXT NOT NULL, timeframe TEXT NOT NULL, side TEXT NOT NULL, order_type TEXT NOT NULL, entry DOUBLE PRECISION NOT NULL, created_at TIMESTAMPTZ NOT NULL, status TEXT NOT NULL DEFAULT 'PENDING', triggered_at TIMESTAMPTZ, reason TEXT)""")
        conn.execute("CREATE INDEX IF NOT EXISTS goldsight_demo_pending_status_idx ON goldsight_demo_pending_orders (status,symbol,timeframe)")
        now = datetime.now(timezone.utc)
        conn.execute("""INSERT INTO goldsight_demo_account
          (id,balance,starting_balance,auto_trade,created_at,updated_at)
          VALUES (1,%s,%s,TRUE,%s,%s) ON CONFLICT (id) DO NOTHING
        """, (STARTING_BALANCE, STARTING_BALANCE, now, now))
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
        conn.execute("UPDATE goldsight_demo_account SET auto_trade=TRUE,updated_at=%s WHERE id=1 AND auto_trade IS DISTINCT FROM TRUE", (now,))
        conn.commit()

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
    if not database_configured() or market_data.get("status") != "LIVE":
        return False
    # Scanner signal payloads are never used as demo-entry candidates.
    # Current candles/provider context are used only for management and validation.
    candles = market_data.get("candles") or []
    if not candles:
        diagnostics.update(status="NOT_EVALUATED", reason="No candles supplied for demo evaluation.")
        return False
    # API market endpoint has already filtered signal candles; for trade management,
    # use the last fully completed candle only.
    from app.market import completed_candles
    bars = completed_candles(candles, timeframe)
    if not bars:
        diagnostics.update(status="NOT_EVALUATED", reason="No completed candle available for demo evaluation.")
        return False
    bar = bars[-1]
    now = datetime.now(timezone.utc)
    trade_state_changed = False
    connection_context = psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) if connection is None else nullcontext(connection)
    with connection_context as conn:
        # The normal recorder path already holds the account lock in
        # process_demo_market. Keep the legacy lock only for direct entry mode.
        if allow_new_entries:
            account = _account(conn, for_update=True)
        open_trades = conn.execute("SELECT * FROM goldsight_demo_trades WHERE status='OPEN' ORDER BY opened_at").fetchall()
        for trade in open_trades:
            if trade["symbol"] != symbol or trade["timeframe"] != timeframe or int(bar["time"]) <= int(trade.get("signal_candle_time") or 0):
                continue
            high, low = float(bar["high"]), float(bar["low"])
            hit_sl = low <= trade["stop_loss"] if trade["side"] == "BUY" else high >= trade["stop_loss"]
            try:
                stored_targets = json.loads(trade.get("target_levels") or "[]")
                targets = [float(value) for value in stored_targets if math.isfinite(float(value)) and float(value) > 0]
            except (TypeError, ValueError, json.JSONDecodeError):
                targets = []
            # Legacy positions have only TP1 saved.
            if not targets:
                targets = [float(trade["take_profit"])]

            hit_targets = []
            for index, target in enumerate(targets[:3], start=1):
                reached = high >= target if trade["side"] == "BUY" else low <= target
                if reached:
                    hit_targets.append((index, target))
            if not hit_sl and not hit_targets:
                continue

            # OHLC cannot prove intrabar ordering; SL wins ties.
            exit_price = float(trade["stop_loss"]) if hit_sl else float(hit_targets[-1][1])
            won = not hit_sl
            reason = "SL" if hit_sl else f"TP{hit_targets[-1][0]}"
            original_lot = float(trade.get("lot_size") or 1.0)  # Legacy rows without volume use normalized risk-based PnL.
            staged = bool(trade.get("staged_management")) and len(targets) >= 3
            tp1_done, tp2_done = bool(trade.get("tp1_done")), bool(trade.get("tp2_done"))
            partial_pnl = float(trade.get("partial_pnl") or 0)

            def _slice_pnl(lot, price, is_win):
                if lot <= 0:
                    return 0.0
                if trade.get("lot_size") and trade.get("contract_size") and trade.get("quote_to_account_rate"):
                    direction = 1.0 if trade["side"] == "BUY" else -1.0
                    return (price - float(trade["entry"])) * direction * lot * float(trade["contract_size"]) * float(trade["quote_to_account_rate"])
                risk_distance = abs(float(trade["entry"]) - float(trade["stop_loss"]))
                reward_distance = abs(price - float(trade["entry"]))
                fraction = lot / original_lot if original_lot > 0 else 0
                return float(trade["risk_amount"]) * fraction * reward_distance / risk_distance if is_win and risk_distance > 0 else -float(trade["risk_amount"]) * fraction

            if not won or not staged:
                final_pnl = _slice_pnl(original_lot, exit_price, won)
                total_pnl = partial_pnl + final_pnl
                conn.execute("""UPDATE goldsight_demo_trades SET status='CLOSED',closed_at=%s,
                  exit_price=%s,pnl=%s,close_reason=%s,lot_size=0 WHERE id=%s""",
                  (now, exit_price, total_pnl, reason, trade["id"]))
                conn.execute("UPDATE goldsight_demo_account SET balance=balance+%s,updated_at=%s WHERE id=1", (final_pnl, now))
                trade_state_changed = True
                continue

            # Strong setup: 50% at TP1, 25% at TP2, final 25% at TP3.
            remaining_lot = original_lot
            newly_realized = 0.0
            if not tp1_done and any(index >= 1 for index, _ in hit_targets):
                qty = min(remaining_lot, original_lot * 0.50)
                newly_realized += _slice_pnl(qty, targets[0], True)
                remaining_lot -= qty
                tp1_done = True
            if tp1_done and not tp2_done and len(targets) >= 2 and any(index >= 2 for index, _ in hit_targets):
                qty = min(remaining_lot, original_lot * 0.25)
                newly_realized += _slice_pnl(qty, targets[1], True)
                remaining_lot -= qty
                tp2_done = True
            if tp1_done and tp2_done and len(targets) >= 3 and any(index >= 3 for index, _ in hit_targets):
                newly_realized += _slice_pnl(remaining_lot, targets[2], True)
                total_pnl = partial_pnl + newly_realized
                conn.execute("""UPDATE goldsight_demo_trades SET status='CLOSED',closed_at=%s,
                  exit_price=%s,pnl=%s,partial_pnl=%s,close_reason='TP3',lot_size=0,
                  tp1_done=TRUE,tp2_done=TRUE WHERE id=%s""",
                  (now, targets[2], total_pnl, total_pnl, trade["id"]))
            elif newly_realized:
                partial_pnl += newly_realized
                conn.execute("""UPDATE goldsight_demo_trades SET lot_size=%s,stop_loss=%s,
                  tp1_done=%s,tp2_done=%s,partial_pnl=%s,pnl=%s,close_reason=%s WHERE id=%s""",
                  (remaining_lot, float(trade["entry"]) if tp1_done else float(trade["stop_loss"]),
                   tp1_done, tp2_done, partial_pnl, partial_pnl, reason, trade["id"]))
            if newly_realized:
                conn.execute("UPDATE goldsight_demo_account SET balance=balance+%s,updated_at=%s WHERE id=1", (newly_realized, now))
                trade_state_changed = True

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
        eligible_symbol = symbol in DEMO_FIXED_LOTS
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
            if account['auto_trade'] and count < MAX_OPEN_TRADES and quote_live and pending_order_triggered(order_type, pending['entry'], bid, ask):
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
                      VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'PENDING') ON CONFLICT (signal_key) DO NOTHING""",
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
            if count >= MAX_OPEN_TRADES:
                blockers.append(f"open-trade limit reached ({count}/{MAX_OPEN_TRADES})")
            if not account["auto_trade"]:
                blockers.append("demo auto-trading is disabled")
            if signal.get("signal_fresh") is not True:
                blockers.append("signal is not marked fresh")
            if symbol == "BTCUSD" and "exness" not in str(market_data.get("provider", "")).lower():
                blockers.append("BTCUSD requires an Exness-labelled CFD feed")
            if blockers:
                diagnostics.update(status="SKIPPED", reason="; ".join(blockers), signal_status=signal.get("status"))
                logger.info("Demo entry skipped for %s %s %s: %s", symbol, timeframe, signal.get("status"), "; ".join(blockers))
        if (allow_new_entries or pending_triggered) and count < MAX_OPEN_TRADES and account["auto_trade"] and eligible_symbol and candidate and signal.get("signal_fresh") is True:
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
            if not _valid_trade_levels(signal.get("status"), entry, stop, targets[0]):
                diagnostics.update(status="REJECTED", reason="Invalid entry, stop-loss, or take-profit levels/order.")
                logger.info("Demo entry rejected for %s %s: invalid entry/SL/TP ordering or non-finite levels.", symbol, timeframe)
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
                        balance=float(account["balance"]), risk_pct=RISK_FRACTION * 100,
                        entry=float(entry), stop_loss=float(stop), leverage=leverage,
                        contract_size=contract_size, quote_to_account_rate=fx_rate,
                        volume_step=0.01,
                        min_volume=DEMO_FIXED_LOTS[symbol],
                        max_volume=DEMO_FIXED_LOTS[symbol],
                        margin_per_lot_quote=margin_per_lot_quote,
                    )
                    used_margin = conn.execute(
                        "SELECT COALESCE(SUM(estimated_margin),0) AS total FROM goldsight_demo_trades WHERE status='OPEN'"
                    ).fetchone()["total"]
                    # Preserve a 50% free-margin buffer; do not consume the
                    # entire demo balance with estimated margin requirements.
                    # Fixed volumes are used only when the configured size stays within
                    # the existing 1% risk budget; never force a risk-over-budget entry.
                    risk_ok = sizing["status"] == "OK" and float(sizing["estimated_loss"]) <= float(sizing["risk_budget"])
                    margin_ok = _has_margin_capacity(
                        float(account["balance"]), float(used_margin or 0),
                        float(sizing["estimated_margin"]),
                    )
                    if not risk_ok:
                        diagnostics.update(status="REJECTED", reason=f"Position sizing/risk budget failed (estimated loss {sizing.get('estimated_loss')} versus risk budget {sizing.get('risk_budget')}).")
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
                          (setup_id,signal_key,symbol,timeframe,side,entry,stop_loss,initial_stop_loss,take_profit,risk_amount,status,opened_at,signal_candle_time,lot_size,estimated_margin,quote_to_account_rate,contract_size,target_levels,confidence,staged_management)
                          VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'OPEN',%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (signal_key) DO NOTHING""",
                          (saved_setup["id"], key, symbol, timeframe, side, float(entry), float(stop), float(stop), float(targets[0]),
                           float(sizing["estimated_loss"]), now, signal_candle_time,
                           float(sizing["recommended_lot"]), float(sizing["estimated_margin"]), fx_rate, contract_size,
                           json.dumps([float(value) for value in targets[:3]]), float(saved_setup.get("confidence") or 0), bool(len(targets) >= 3)))
                except (TypeError, ValueError, KeyError) as sizing_exc:
                    diagnostics.update(status="REJECTED", reason=f"Demo position sizing error: {sizing_exc}")
                    logger.warning("Demo sizing rejected %s %s: %s", symbol, timeframe, sizing_exc)
        conn.commit()
    return trade_state_changed


def _demo_lot_size(symbol: str) -> float:
    """Return a simulation lot size without making it an entry condition."""
    return DEMO_FIXED_LOTS.get(str(symbol).upper(), 0.01)


def _drain_demo_setup_queue(conn, account, now: datetime) -> tuple[int, int]:
    """Open queued setups at their saved entry until the shared three-trade cap is full.

    No live quote, broker/provider identity, order trigger, margin calculation, or
    risk-budget approval is involved in opening a paper position.
    """
    open_count = int(conn.execute(
        "SELECT count(*) AS n FROM goldsight_demo_trades WHERE status='OPEN'"
    ).fetchone()["n"])
    opened = 0
    while open_count < MAX_OPEN_TRADES:
        queued = conn.execute(
            """SELECT p.id AS pending_id, p.signal_key, h.id AS setup_id,
                      h.symbol, h.timeframe, h.side, h.signal_time, h.entry,
                      h.stop_loss, h.take_profits, h.confidence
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
        if queued["side"] not in {"BUY", "SELL"} or not targets:
            conn.execute(
                """UPDATE goldsight_demo_pending_orders
                   SET status='REJECTED', reason='Saved setup is missing its side or take-profit levels.'
                   WHERE id=%s""",
                (queued["pending_id"],),
            )
            continue

        signal_time = queued["signal_time"]
        if signal_time.tzinfo is None:
            signal_time = signal_time.replace(tzinfo=timezone.utc)
        signal_candle_time = int(signal_time.timestamp())
        symbol = str(queued["symbol"]).upper()
        lot_size = _demo_lot_size(symbol)
        # This R-based amount is only for simulated P/L; it never blocks entry.
        risk_amount = max(float(account["balance"]) * RISK_FRACTION, 0.01)

        inserted = conn.execute(
            """INSERT INTO goldsight_demo_trades
               (setup_id,signal_key,symbol,timeframe,side,entry,stop_loss,initial_stop_loss,take_profit,
                risk_amount,status,opened_at,signal_candle_time,lot_size,
                estimated_margin,quote_to_account_rate,contract_size,target_levels,
                confidence,staged_management)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'OPEN',%s,%s,%s,0,NULL,NULL,%s,%s,%s)
               ON CONFLICT (signal_key) DO NOTHING
               RETURNING id""",
            (
                queued["setup_id"], queued["signal_key"], symbol, queued["timeframe"],
                queued["side"], float(queued["entry"]), float(queued["stop_loss"]),
                float(queued["stop_loss"]), float(targets[0]), risk_amount, now, signal_candle_time, lot_size,
                json.dumps([float(value) for value in targets[:3]]),
                float(queued.get("confidence") or 0), bool(len(targets) >= 3),
            ),
        ).fetchone()

        conn.execute(
            """UPDATE goldsight_demo_pending_orders
               SET status='TRIGGERED', triggered_at=%s, reason=%s
               WHERE id=%s""",
            (
                now,
                "Automatically opened at the saved setup entry; a free demo slot was the only queue condition."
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
) -> None:
    """Automatically open every persisted BUY/SELL setup at its saved entry.

    allow_new_entries is retained for compatibility and intentionally ignored.
    Live completed candles remain in use for managing existing positions, but
    no quote, broker, feed authentication, exact-bar, symbol whitelist, auto
    toggle, margin, or risk-budget check can block a new paper entry. Only three
    simultaneous open demo trades are allowed account-wide; the rest queue FIFO.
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
        # Hold the singleton account lock across position management and queue
        # processing, then refresh its balance only when an exit changed it.
        account = _account(conn, for_update=True)
        managed_changed = False
        if market_data.get("status") == "LIVE" and market_data.get("candles"):
            managed_changed = _manage_demo_market(
                symbol, timeframe, market_data, allow_new_entries=False, connection=conn
            )
        if managed_changed:
            account = _account(conn)

        # Setup History is the durable source for exact levels and deduplication.
        if side in {"BUY", "SELL"} and signal_time:
            try:
                key = _demo_signal_key(symbol, timeframe, str(side), str(signal_time))
            except (TypeError, ValueError):
                key = None
            if key:
                setup = conn.execute(
                    """SELECT id, signal_key, symbol, timeframe, side, entry
                       FROM goldsight_setup_history
                       WHERE signal_key=%s AND symbol=%s AND timeframe=%s AND side=%s""",
                    (key, symbol.upper(), timeframe.lower(), side),
                ).fetchone()
                if setup:
                    result = conn.execute(
                        """INSERT INTO goldsight_demo_pending_orders
                           (signal_key,setup_id,symbol,timeframe,side,order_type,entry,created_at,status)
                           VALUES (%s,%s,%s,%s,%s,'AUTO',%s,%s,'PENDING')
                           ON CONFLICT (signal_key) DO NOTHING
                           RETURNING id""",
                        (
                            setup["signal_key"], setup["id"], setup["symbol"],
                            setup["timeframe"], setup["side"], float(setup["entry"]), now,
                        ),
                    ).fetchone()
                    queued_this_signal = result is not None
                    if not result:
                        existing = conn.execute(
                            "SELECT status FROM goldsight_demo_trades WHERE signal_key=%s",
                            (key,),
                        ).fetchone()
                        if existing:
                            diagnostics.update(status="ALREADY_EXECUTED", reason="This setup already has a demo trade.")
                    else:
                        diagnostics.update(status="QUEUED", reason="Setup accepted for automatic demo execution.")

        should_drain_queue = (
            _queue_state is None
            or not bool(_queue_state.get("drained"))
            or managed_changed
            or queued_this_signal
        )
        if should_drain_queue:
            opened, remaining = _drain_demo_setup_queue(conn, account, now)
            if _queue_state is not None:
                _queue_state["drained"] = True
                _queue_state["remaining"] = remaining
        else:
            opened = 0
            remaining = int(_queue_state.get("remaining") or 0)
        conn.commit()

    if opened:
        diagnostics.update(
            status="OPENED",
            reason=f"{opened} demo trade(s) opened automatically at saved setup entry.",
            opened_count=opened,
            waiting_for_capacity=remaining,
        )
    elif remaining:
        diagnostics.update(
            status="WAITING_FOR_CAPACITY",
            reason=f"{remaining} setup(s) queued; the demo account already has {MAX_OPEN_TRADES} open trades.",
            waiting_for_capacity=remaining,
        )
    elif queued_this_signal:
        diagnostics.update(status="QUEUED", reason="Setup queued for automatic demo execution.")
    elif diagnostics["status"] == "NOT_EVALUATED":
        diagnostics.update(status="NO_NEW_SETUP", reason="No new persisted BUY/SELL setup was supplied.")
    market_data["demo_entry_diagnostics"] = diagnostics




def process_demo_market_batch(items: list[tuple[str, str, dict[str, Any], bool]]) -> dict[str, Any]:
    """Process one recorder cycle on one PostgreSQL connection.

    Items are deliberately evaluated in recorder order. Setup History remains
    the source of truth, pending orders retain FIFO order, and the existing
    queue enforces the single account-wide MAX_OPEN_TRADES limit.
    """
    from time import perf_counter

    batch_started = perf_counter()
    item_durations: list[float] = []
    if not items:
        return {"duration_seconds": 0.0, "item_durations_seconds": []}
    if not database_configured():
        for _, _, market_data, _ in items:
            market_data["demo_entry_diagnostics"] = {
                "status": "DISABLED",
                "reason": "Persistent demo database is not configured.",
            }
            item_durations.append(0.0)
        return {"duration_seconds": 0.0, "item_durations_seconds": item_durations}

    queue_state: dict[str, Any] = {"drained": False, "remaining": 0}
    with psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) as conn:
        for symbol, timeframe, market_data, allow_new_entries in items:
            item_started = perf_counter()
            try:
                process_demo_market(
                    symbol, timeframe, market_data, allow_new_entries,
                    _connection=conn, _queue_state=queue_state,
                )
            except Exception as exc:
                # Roll back only this instrument's uncommitted work. Previous
                # items have committed and remain durable; later items may proceed.
                try:
                    conn.rollback()
                except Exception:
                    logger.exception("Demo batch connection could not roll back after %s %s.", symbol, timeframe)
                logger.warning("Demo batch item failed for %s %s: %s", symbol, timeframe, type(exc).__name__)
                market_data["demo_entry_diagnostics"] = {
                    "status": "ERROR",
                    "reason": "Demo storage or execution processing is temporarily unavailable.",
                }
            item_durations.append(round(perf_counter() - item_started, 3))

    return {
        "duration_seconds": round(perf_counter() - batch_started, 3),
        "item_durations_seconds": item_durations,
    }


def set_demo_automation(enabled: bool) -> dict[str, Any]:
    """Compatibility endpoint: automatic demo execution is always enabled."""
    if not database_configured():
        raise RuntimeError("Demo trading requires DATABASE_URL.")
    initialize_demo_store()
    with psycopg.connect(_database_url(), connect_timeout=8) as conn:
        updated = conn.execute(
            "UPDATE goldsight_demo_account SET auto_trade=TRUE, updated_at=%s WHERE id=1",
            (datetime.now(timezone.utc),),
        ).rowcount
        if not updated:
            raise RuntimeError("Demo account is not initialized.")
        conn.commit()
    return get_demo_account()

def _demo_mark_for_trade(trade: dict[str, Any], quote: dict[str, Any] | None) -> dict[str, Any]:
    """Mark a paper position from the shared quote tracker, retaining stale marks honestly."""
    unavailable = {
        "mark_price": None,
        "mark_pnl": None,
        "mark_status": "UNAVAILABLE",
        "mark_updated_at": None,
        "mark_provider": None,
        "mark_reason": "No retained executable quote is available for this position.",
    }
    if not isinstance(quote, dict):
        return unavailable

    side = str(trade.get("side") or "").upper()
    close_field = "bid" if side == "BUY" else "ask" if side == "SELL" else None
    close_price = quote.get(close_field) if close_field else None
    if isinstance(close_price, bool) or not isinstance(close_price, (int, float)):
        return {**unavailable, "mark_reason": "Executable bid/ask is unavailable."}
    close_price = float(close_price)
    if not math.isfinite(close_price) or close_price <= 0:
        return {**unavailable, "mark_reason": "Executable bid/ask is invalid."}

    entry = trade.get("entry")
    if isinstance(entry, bool) or not isinstance(entry, (int, float)):
        return {**unavailable, "mark_price": close_price, "mark_reason": "Trade entry is invalid."}
    entry = float(entry)
    if not math.isfinite(entry) or entry <= 0:
        return {**unavailable, "mark_price": close_price, "mark_reason": "Trade entry is invalid."}

    direction = 1.0 if side == "BUY" else -1.0
    signed_move = (close_price - entry) * direction
    lot_size = trade.get("lot_size")
    contract_size = trade.get("contract_size")
    conversion_rate = trade.get("quote_to_account_rate")

    try:
        if all(value is not None for value in (lot_size, contract_size, conversion_rate)):
            numbers = (float(lot_size), float(contract_size), float(conversion_rate))
            if all(math.isfinite(value) and value > 0 for value in numbers):
                pnl = signed_move * numbers[0] * numbers[1] * numbers[2]
            else:
                raise ValueError("Invalid saved contract-sizing metadata.")
        else:
            risk_amount = float(trade.get("risk_amount") or 0)
            original_stop = trade.get("initial_stop_loss")
            if original_stop is None:
                original_stop = trade.get("stop_loss")
            risk_distance = abs(entry - float(original_stop or 0))
            staged = bool(trade.get("staged_management"))
            tp1_done = bool(trade.get("tp1_done"))
            tp2_done = bool(trade.get("tp2_done"))
            if risk_distance <= 0 and staged:
                # Older staged trades may already have moved stop_loss to breakeven
                # before initial_stop_loss was introduced. Use TP1 as the legacy 1R fallback.
                targets = trade.get("target_levels") or []
                if isinstance(targets, str):
                    try:
                        targets = json.loads(targets)
                    except (TypeError, ValueError):
                        targets = []
                if isinstance(targets, list) and targets:
                    try:
                        risk_distance = abs(float(targets[0]) - entry)
                    except (TypeError, ValueError, OverflowError):
                        pass
            remaining_fraction = 0.25 if tp2_done else 0.5 if tp1_done else 1.0
            if not math.isfinite(risk_amount) or risk_amount < 0 or not math.isfinite(risk_distance) or risk_distance <= 0:
                raise ValueError("The trade does not contain a valid risk distance.")
            pnl = risk_amount * remaining_fraction * signed_move / risk_distance
    except (TypeError, ValueError, OverflowError):
        return {
            **unavailable,
            "mark_price": close_price,
            "mark_updated_at": quote.get("updated_at"),
            "mark_provider": quote.get("provider"),
            "mark_reason": "Could not calculate P/L from the saved position sizing.",
        }

    if not math.isfinite(pnl):
        return {**unavailable, "mark_price": close_price, "mark_reason": "Calculated floating P/L is invalid."}

    live = quote.get("status") == "LIVE"
    return {
        "mark_price": close_price,
        "mark_pnl": round(pnl, 2),
        "mark_status": "LIVE" if live else "STALE",
        "mark_updated_at": quote.get("updated_at"),
        "mark_provider": quote.get("provider"),
        "mark_reason": "Shared live market quote." if live else "Last known quote; market feed is currently stale or offline.",
    }


def get_demo_account() -> dict[str, Any]:
    if not database_configured():
        raise RuntimeError("Demo trading requires DATABASE_URL.")
    initialize_demo_store()
    with psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) as conn:
        # Keep account totals, the full open-position list and recent history on
        # one PostgreSQL snapshot so concurrent fills cannot produce mixed counts.
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        account = _account(conn)
        trades = conn.execute(
            "SELECT * FROM goldsight_demo_trades ORDER BY opened_at DESC LIMIT 100"
        ).fetchall()
        open_trades = conn.execute(
            "SELECT * FROM goldsight_demo_trades WHERE status='OPEN' ORDER BY opened_at DESC"
        ).fetchall()
        pending_orders = conn.execute(
            "SELECT * FROM goldsight_demo_pending_orders WHERE status='PENDING' ORDER BY created_at DESC LIMIT 100"
        ).fetchall()
        totals = conn.execute("""
          SELECT COUNT(*) FILTER (WHERE status='OPEN') AS open_count,
                 COALESCE(SUM(pnl) FILTER (WHERE status='CLOSED'), 0)
                 + COALESCE(SUM(partial_pnl) FILTER (WHERE status='OPEN'), 0) AS realized_pnl
          FROM goldsight_demo_trades
        """).fetchone()

        # Quotes and floating P/L are calculated once on the API, not separately
        # from whichever timeframe happens to be open in a browser or WebView.
        try:
            from app.market_data_manager import get_tracked_quote
            quotes = {symbol: get_tracked_quote(symbol) for symbol in {str(t["symbol"]).upper() for t in open_trades}}
        except Exception:
            quotes = {}

        marks_by_id: dict[int, dict[str, Any]] = {}
        marked_open_trades = []
        for trade in open_trades:
            mark = _demo_mark_for_trade(trade, quotes.get(str(trade["symbol"]).upper()))
            marks_by_id[int(trade["id"])] = mark
            marked_open_trades.append(trade)

        def serialize_trade(trade: dict[str, Any]) -> dict[str, Any]:
            item = {
                **trade,
                "opened_at": trade["opened_at"].isoformat(),
                "closed_at": trade["closed_at"].isoformat() if trade["closed_at"] else None,
            }
            if str(trade.get("status")) == "OPEN":
                item.update(marks_by_id.get(int(trade["id"]), _demo_mark_for_trade(trade, None)))
            return item

        open_count = int(totals["open_count"] or 0)
        realized = float(totals["realized_pnl"] or 0)
        balance = round(float(account["balance"]), 2)
        available_marks = [
            marks_by_id[int(trade["id"])]["mark_pnl"]
            for trade in marked_open_trades
            if isinstance(marks_by_id[int(trade["id"])].get("mark_pnl"), (int, float))
        ]
        missing_symbols = sorted({
            str(trade["symbol"]).upper()
            for trade in marked_open_trades
            if marks_by_id[int(trade["id"])].get("mark_pnl") is None
        })
        if open_count == 0:
            floating_pnl = 0.0
            floating_status = "NO_OPEN_POSITIONS"
        elif len(available_marks) == open_count:
            floating_pnl = round(sum(float(value) for value in available_marks), 2)
            floating_status = (
                "LIVE" if all(marks_by_id[int(trade["id"])]["mark_status"] == "LIVE" for trade in marked_open_trades)
                else "STALE"
            )
        else:
            floating_pnl = None
            floating_status = "PARTIAL" if available_marks else "UNAVAILABLE"

        return {
          "status": "ok",
          "currency": "NGN",
          "balance": balance,
          "starting_balance": float(account["starting_balance"]),
          "realized_pnl": round(realized, 2),
          "open_count": open_count,
          "max_open_trades": MAX_OPEN_TRADES,
          "risk_per_trade_pct": RISK_FRACTION * 100,
          "max_margin_utilization_pct": MAX_MARGIN_UTILIZATION * 100,
          "auto_trade": True,
          "floating_pnl": floating_pnl,
          "floating_pnl_partial": round(sum(float(value) for value in available_marks), 2),
          "floating_pnl_status": floating_status,
          "equity": round(balance + floating_pnl, 2) if floating_pnl is not None else None,
          "mark_missing_symbols": missing_symbols,
          "snapshot_at": datetime.now(timezone.utc).isoformat(),
          "management": "Trades with three saved targets scale out 50% at TP1, 25% at TP2 and the remaining 25% at TP3, regardless of confidence; stop moves to breakeven after TP1. Trades with fewer than three saved targets close at their available take-profit. SL closes the remaining volume. If SL and TP are touched in the same candle, SL is prioritized.",
          "sizing_note": "Demo starts at ₦300,000. Every persisted BUY/SELL setup is automatically opened at its saved entry price, including instruments outside the legacy fixed-lot list (default simulated lot 0.01). The only entry limit is three simultaneous open demo trades across the account; additional setups wait in a FIFO capacity queue. No broker quote, Exness authentication, order-type trigger, margin calculation or risk-budget rejection is used for paper entry. Simulated P/L is normalized by the account 1% risk unit and setup stop distance; it is not a broker statement. Live completed candles are still used to manage TP/SL outcomes.",
          "risk_engine": "SIGNAL_DRIVEN_PAPER_EXECUTION",
          "fx_rate_configured": _quote_to_ngn_demo_rate("XAUUSD")[0] is not None,
          "fx_rate_source": _quote_to_ngn_demo_rate("XAUUSD")[1],
          "supported_demo_symbols": ["XAUUSD", "BTCUSD", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "NZDUSD", "EURGBP"],
          "pending_orders": [{**p, "created_at": p["created_at"].isoformat()} for p in pending_orders],
          "pending_order_count": len(pending_orders),
          "open_trades": [serialize_trade(trade) for trade in marked_open_trades],
          "trades": [serialize_trade(trade) for trade in trades],
        }

def reset_demo_account() -> dict[str, Any]:
    if not database_configured():
        raise RuntimeError("Demo trading requires DATABASE_URL.")
    initialize_demo_store()
    from app.setup_history import initialize_history_store
    initialize_history_store()
    now=datetime.now(timezone.utc)
    with psycopg.connect(_database_url(),connect_timeout=8) as conn:
        # Acquire the account lock first, matching process_demo_market lock order.
        # Clear paper trades and signal history in one transaction; do not retain
        # RESET audit rows because reset is an explicit global history wipe.
        conn.execute("SELECT id FROM goldsight_demo_account WHERE id=1 FOR UPDATE")
        conn.execute("LOCK TABLE goldsight_setup_history IN ACCESS EXCLUSIVE MODE")
        conn.execute("DELETE FROM goldsight_demo_pending_orders")
        conn.execute("DELETE FROM goldsight_demo_trades")
        conn.execute("DELETE FROM goldsight_setup_history")
        conn.execute("UPDATE goldsight_demo_account SET balance=%s,starting_balance=%s,auto_trade=TRUE,updated_at=%s WHERE id=1",(STARTING_BALANCE,STARTING_BALANCE,now))
        conn.commit()
    return get_demo_account()
