"""Authenticated Exness MT5 execution queue shared by TradeSight V1 and V2.

The API never connects to a broker or stores broker credentials. Orders are
submitted only by a paired, running MT5 terminal after independent server,
device, account, quote, risk and terminal permission checks.
"""
from __future__ import annotations

import json
import math
import os
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import psycopg
from psycopg.rows import dict_row

from app.mt5_bridge import _device_for_token
from app.setup_history import database_configured, _database_url

_SYMBOL_RE = re.compile(r"^[A-Z0-9._-]{2,24}$")
_TICKET_RE = re.compile(r"^[0-9]{1,24}$")
_TRUTHY = {"1", "true", "yes", "on"}
_HEARTBEAT_MAX_AGE = timedelta(seconds=90)
_COMMAND_TTL = timedelta(seconds=90)
_COMMAND_LEASE = timedelta(seconds=20)
_DEFAULT_RISK_PERCENT = 0.5
_MIN_RISK_PERCENT = 0.1
_MAX_RISK_PERCENT = 5.0
_MIN_OPEN_POSITIONS = 1
_MAX_OPEN_POSITIONS = 3


def _enabled(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in _TRUTHY


def execution_server_enabled() -> bool:
    """Server-side hard stop. Defaults OFF; never enabled by a client setting."""
    return _enabled("MT5_EXECUTION_ENABLED")


def live_trading_server_enabled() -> bool:
    """Separate server-side opt-in for real-money accounts; defaults OFF."""
    return _enabled("MT5_ALLOW_LIVE_TRADING")


def initialize_execution_store() -> None:
    if not database_configured():
        return
    with psycopg.connect(_database_url(), connect_timeout=8) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS tradesight_mt5_execution_settings (
                device_id TEXT PRIMARY KEY REFERENCES tradesight_mt5_devices(device_id) ON DELETE CASCADE,
                execution_enabled BOOLEAN NOT NULL DEFAULT FALSE,
                auto_trade_enabled BOOLEAN NOT NULL DEFAULT FALSE,
                risk_percent DOUBLE PRECISION NOT NULL DEFAULT 0.5,
                max_open_positions INTEGER NOT NULL DEFAULT 3,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        conn.execute("ALTER TABLE tradesight_mt5_execution_settings ADD COLUMN IF NOT EXISTS max_open_positions INTEGER NOT NULL DEFAULT 3")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS tradesight_mt5_order_commands (
                command_id UUID PRIMARY KEY,
                device_id TEXT NOT NULL REFERENCES tradesight_mt5_devices(device_id) ON DELETE CASCADE,
                action TEXT NOT NULL CHECK (action IN ('OPEN','CLOSE')),
                idempotency_key TEXT NOT NULL,
                payload JSONB NOT NULL,
                status TEXT NOT NULL DEFAULT 'PENDING'
                    CHECK (status IN ('PENDING','CLAIMED','FILLED','REJECTED','EXPIRED')),
                result JSONB,
                attempts INTEGER NOT NULL DEFAULT 0,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                claimed_at TIMESTAMPTZ,
                completed_at TIMESTAMPTZ,
                UNIQUE(device_id, idempotency_key)
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS tradesight_mt5_commands_queue_idx
            ON tradesight_mt5_order_commands(device_id, status, created_at)
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS tradesight_mt5_position_samples (
                id BIGSERIAL PRIMARY KEY,
                device_id TEXT NOT NULL REFERENCES tradesight_mt5_devices(device_id) ON DELETE CASCADE,
                ticket TEXT NOT NULL,
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                sampled_at TIMESTAMPTZ NOT NULL,
                price_current DOUBLE PRECISION NOT NULL,
                profit DOUBLE PRECISION NOT NULL,
                swap DOUBLE PRECISION NOT NULL DEFAULT 0
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS tradesight_mt5_position_samples_lookup_idx
            ON tradesight_mt5_position_samples(device_id, ticket, sampled_at DESC)
        """)
        conn.execute("""
            INSERT INTO tradesight_mt5_execution_settings(device_id)
            SELECT device_id FROM tradesight_mt5_devices
            ON CONFLICT (device_id) DO NOTHING
        """)
        conn.commit()


def _authorized_device(token: str) -> dict[str, Any]:
    device = _device_for_token(token)
    if not device:
        raise PermissionError("Unknown, revoked or invalid bridge token.")
    return device


def _device_state(
    conn: psycopg.Connection, device_id: str, *, for_update: bool = False
) -> dict[str, Any]:
    row = conn.execute("""
        SELECT d.device_name, d.last_seen_at, d.last_snapshot, d.revoked_at,
               COALESCE(s.execution_enabled, FALSE) AS execution_enabled,
               COALESCE(s.auto_trade_enabled, FALSE) AS auto_trade_enabled,
               COALESCE(s.risk_percent, %s) AS risk_percent,
               COALESCE(s.max_open_positions, %s) AS max_open_positions,
               s.updated_at AS settings_updated_at
        FROM tradesight_mt5_devices d
        LEFT JOIN tradesight_mt5_execution_settings s ON s.device_id=d.device_id
        WHERE d.device_id=%s
    """ + (" FOR UPDATE OF d" if for_update else ""),
        (_DEFAULT_RISK_PERCENT, _MAX_OPEN_POSITIONS, device_id),
    ).fetchone()
    if not row or row["revoked_at"] is not None:
        raise PermissionError("This MT5 terminal has been revoked.")
    snapshot = row["last_snapshot"] if isinstance(row["last_snapshot"], dict) else {}
    return {**row, "snapshot": snapshot}


def _terminal_ready(state: dict[str, Any], *, require_real: bool = False) -> None:
    now = datetime.now(timezone.utc)
    seen = state.get("last_seen_at")
    if not seen or now - seen > _HEARTBEAT_MAX_AGE or seen > now + timedelta(seconds=5):
        raise PermissionError("The paired Exness MT5 terminal has not sent a recent heartbeat.")
    snapshot = state.get("snapshot") or {}
    if snapshot.get("connected") is not True:
        raise PermissionError("The Exness MT5 terminal is not connected.")
    broker = str(snapshot.get("broker") or "").lower()
    server = str(snapshot.get("server") or "").lower()
    if "exness" not in broker and "exness" not in server:
        raise PermissionError("The paired terminal is not identified as an Exness MT5 account.")
    if snapshot.get("order_execution_enabled") is not True:
        raise PermissionError("Order execution is not enabled in the TradeSight MT5 Expert Advisor.")
    account_type = str(snapshot.get("account_type") or "").upper()
    if account_type == "REAL":
        if not live_trading_server_enabled():
            raise PermissionError("Real-account execution is disabled by the TradeSight server.")
        if snapshot.get("allow_live_trading") is not True:
            raise PermissionError("Real-account execution is not explicitly enabled in the MT5 Expert Advisor.")
    elif account_type == "DEMO":
        if require_real:
            raise PermissionError("A real Exness account is required for this live execution action.")
    else:
        raise PermissionError("Only Exness DEMO or explicitly approved REAL accounts can execute orders.")


def validate_mt5_risk_percent(value: Any) -> float:
    """Validate the saved per-trade risk, with a strict five-percent hard ceiling."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("Risk percent must be numeric.")
    risk = float(value)
    if not math.isfinite(risk) or not _MIN_RISK_PERCENT <= risk <= _MAX_RISK_PERCENT:
        raise ValueError(f"Risk per trade must be between {_MIN_RISK_PERCENT:g}% and {_MAX_RISK_PERCENT:g}%.")
    configured_cap = float(os.getenv("MT5_MAX_RISK_PERCENT", str(_MAX_RISK_PERCENT)))
    server_cap = min(_MAX_RISK_PERCENT, max(_MIN_RISK_PERCENT, configured_cap))
    if risk > server_cap:
        raise ValueError(f"TradeSight server risk cap is {server_cap:g}%.")
    return risk


def validate_mt5_max_open_positions(value: Any) -> int:
    """Validate the terminal-wide concurrent position cap."""
    if isinstance(value, bool):
        raise ValueError("Maximum open positions must be a whole number from 1 to 3.")
    try:
        limit = int(value)
        numeric = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Maximum open positions must be a whole number from 1 to 3.") from exc
    if not math.isfinite(numeric) or numeric != limit or not _MIN_OPEN_POSITIONS <= limit <= _MAX_OPEN_POSITIONS:
        raise ValueError(f"Maximum open positions must be between {_MIN_OPEN_POSITIONS} and {_MAX_OPEN_POSITIONS}.")
    return limit


def get_execution_settings(token: str) -> dict[str, Any]:
    device = _authorized_device(token)
    if not database_configured():
        raise RuntimeError("Persistent MT5 execution requires DATABASE_URL.")
    with psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) as conn:
        state = _device_state(conn, device["device_id"])
    snapshot = state["snapshot"]
    readiness_error = None
    try:
        _terminal_ready(state)
    except PermissionError as exc:
        readiness_error = str(exc)
    return {
        "status": "ok",
        "device_id": device["device_id"],
        "device_name": state["device_name"],
        "server_execution_available": execution_server_enabled(),
        "live_trading_available": live_trading_server_enabled(),
        "execution_enabled": bool(state["execution_enabled"]),
        "auto_trade_enabled": bool(state["auto_trade_enabled"]),
        "risk_percent": float(state["risk_percent"]),
        "max_open_positions": validate_mt5_max_open_positions(state.get("max_open_positions", _MAX_OPEN_POSITIONS)),
        "account_type": snapshot.get("account_type"),
        "broker": snapshot.get("broker"),
        "server": snapshot.get("server"),
        "terminal_connected": snapshot.get("connected") is True,
        "order_execution_enabled_in_terminal": snapshot.get("order_execution_enabled") is True,
        "terminal_ready": readiness_error is None,
        "readiness_message": readiness_error,
        "updated_at": state.get("settings_updated_at"),
    }


def update_execution_settings(
    token: str,
    *,
    execution_enabled: bool,
    auto_trade_enabled: bool,
    risk_percent: float,
    max_open_positions: int | None = None,
) -> dict[str, Any]:
    if not isinstance(execution_enabled, bool) or not isinstance(auto_trade_enabled, bool):
        raise ValueError("Execution settings must be boolean.")
    risk = validate_mt5_risk_percent(risk_percent)
    requested_max_positions = (
        validate_mt5_max_open_positions(max_open_positions)
        if max_open_positions is not None else None
    )
    if auto_trade_enabled and not execution_enabled:
        raise ValueError("Broker Auto Trade cannot be enabled while Broker execution is OFF.")
    if execution_enabled and not execution_server_enabled():
        raise PermissionError("Broker execution has not been enabled by the TradeSight server administrator.")
    device = _authorized_device(token)
    if not database_configured():
        raise RuntimeError("Persistent MT5 execution requires DATABASE_URL.")
    with psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) as conn:
        state = _device_state(conn, device["device_id"], for_update=True)
        if execution_enabled:
            _terminal_ready(state)
        saved_max_positions = (
            requested_max_positions if requested_max_positions is not None
            else validate_mt5_max_open_positions(state.get("max_open_positions", _MAX_OPEN_POSITIONS))
        )
        conn.execute("""
            INSERT INTO tradesight_mt5_execution_settings
                (device_id, execution_enabled, auto_trade_enabled, risk_percent, max_open_positions, updated_at)
            VALUES (%s,%s,%s,%s,%s,NOW())
            ON CONFLICT (device_id) DO UPDATE SET
                execution_enabled=EXCLUDED.execution_enabled,
                auto_trade_enabled=EXCLUDED.auto_trade_enabled,
                risk_percent=EXCLUDED.risk_percent,
                max_open_positions=EXCLUDED.max_open_positions,
                updated_at=NOW()
        """, (device["device_id"], execution_enabled, auto_trade_enabled, risk, saved_max_positions))
        conn.commit()
    return get_execution_settings(token)


def _validate_open_payload(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("Order request must be an object.")
    symbol = str(payload.get("symbol") or "").strip().upper()
    side = str(payload.get("side") or "").strip().upper()
    timeframe = str(payload.get("timeframe") or "").strip().lower()[:8]
    if not _SYMBOL_RE.fullmatch(symbol):
        raise ValueError("A valid broker symbol is required.")
    if side not in {"BUY", "SELL"}:
        raise ValueError("Order side must be BUY or SELL.")
    entry = payload.get("entry")
    stop_loss = payload.get("stop_loss")
    targets = payload.get("take_profits")
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)) or float(value) <= 0 for value in (entry, stop_loss)):
        raise ValueError("Entry and stop-loss prices must be positive finite numbers.")
    if not isinstance(targets, list) or not 3 <= len(targets) <= 4:
        raise ValueError("A signal must include three or four take-profit levels.")
    clean_targets: list[float] = []
    for target in targets:
        if isinstance(target, bool) or not isinstance(target, (int, float)) or not math.isfinite(float(target)) or float(target) <= 0:
            raise ValueError("Every take-profit level must be a positive finite number.")
        clean_targets.append(float(target))
    entry_value = float(entry)
    stop_value = float(stop_loss)
    if side == "BUY":
        if not stop_value < entry_value < clean_targets[0] or any(b <= a for a, b in zip(clean_targets, clean_targets[1:])):
            raise ValueError("BUY stop-loss, entry and targets are not in valid ascending order.")
    else:
        if not stop_value > entry_value > clean_targets[0] or any(b >= a for a, b in zip(clean_targets, clean_targets[1:])):
            raise ValueError("SELL stop-loss, entry and targets are not in valid descending order.")
    idempotency_key = str(payload.get("idempotency_key") or "").strip()
    if not 8 <= len(idempotency_key) <= 128 or not re.fullmatch(r"[A-Za-z0-9._:-]+", idempotency_key):
        raise ValueError("A unique idempotency_key between 8 and 128 safe characters is required.")
    confidence_raw = payload.get("confidence", 0.0)
    if isinstance(confidence_raw, bool) or not isinstance(confidence_raw, (int, float)):
        raise ValueError("confidence must be numeric.")
    confidence = float(confidence_raw)
    if not math.isfinite(confidence):
        raise ValueError("confidence must be finite.")
    return {
        "symbol": symbol,
        "side": side,
        "timeframe": timeframe,
        "entry": entry_value,
        "stop_loss": stop_value,
        "take_profits": clean_targets,
        "setup_id": str(payload.get("setup_id") or "")[:128],
        "confidence": max(0.0, min(100.0, confidence)),
        "idempotency_key": idempotency_key,
    }


def _enqueue(
    conn: psycopg.Connection,
    device_id: str,
    action: str,
    idempotency_key: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    command_id = uuid.uuid4()
    row = conn.execute("""
        INSERT INTO tradesight_mt5_order_commands
            (command_id, device_id, action, idempotency_key, payload)
        VALUES (%s,%s,%s,%s,%s::jsonb)
        ON CONFLICT (device_id, idempotency_key) DO UPDATE SET
            idempotency_key=EXCLUDED.idempotency_key
        RETURNING command_id, action, payload, status, result, created_at
    """, (command_id, device_id, action, idempotency_key, json.dumps(payload))).fetchone()
    return dict(row)


def queue_open_order(token: str, payload: dict[str, Any], *, automatic: bool = False) -> dict[str, Any]:
    order = _validate_open_payload(payload)
    device = _authorized_device(token)
    if not execution_server_enabled():
        raise PermissionError("Exness broker execution is disabled by the TradeSight server.")
    if not database_configured():
        raise RuntimeError("Persistent MT5 execution requires DATABASE_URL.")
    with psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) as conn:
        # Lock the paired-device row so simultaneous manual/automatic submissions
        # cannot both consume the same final account position slot.
        state = _device_state(conn, device["device_id"], for_update=True)
        _terminal_ready(state)
        if not state["execution_enabled"]:
            raise PermissionError("Turn on Broker execution in TradeSight Settings first.")
        if automatic and not state["auto_trade_enabled"]:
            raise PermissionError("Broker Auto Trade is OFF; manual approval is required.")
        # Count every broker position, including positions opened manually in MT5,
        # plus unconfirmed OPEN commands whose terminal fills are still pending.
        snapshot = state["snapshot"]
        position_items = snapshot.get("position_items", [])
        snapshot_open_count = max(
            int(snapshot.get("open_positions", 0) or 0),
            len(position_items) if isinstance(position_items, list) else 0,
        )
        max_open_positions = validate_mt5_max_open_positions(
            state.get("max_open_positions", _MAX_OPEN_POSITIONS)
        )
        pending_count_row = conn.execute("""
            SELECT COUNT(*) AS n
            FROM tradesight_mt5_order_commands
            WHERE device_id=%s AND action='OPEN' AND status IN ('PENDING','CLAIMED')
        """, (device["device_id"],)).fetchone()
        pending_open_count = int((pending_count_row or {}).get("n") or 0)
        if snapshot_open_count + pending_open_count >= max_open_positions:
            raise PermissionError(
                f"Maximum open positions reached ({snapshot_open_count + pending_open_count}/{max_open_positions}). "
                "Close a broker position or increase the limit in Exness MT5 execution settings."
            )
        # Do not queue duplicates while this symbol is already open or has an
        # unresolved OPEN command. The terminal independently enforces this.
        for position in position_items if isinstance(position_items, list) else []:
            if str(position.get("symbol") or "").upper() == order["symbol"]:
                raise PermissionError("A broker position is already open for this symbol.")
        duplicate = conn.execute("""
            SELECT 1 FROM tradesight_mt5_order_commands
            WHERE device_id=%s AND action='OPEN' AND status IN ('PENDING','CLAIMED')
              AND upper(payload->>'symbol')=%s
            LIMIT 1
        """, (device["device_id"], order["symbol"])).fetchone()
        if duplicate:
            raise PermissionError("An order for this symbol is already awaiting MT5 confirmation.")
        settings_risk = validate_mt5_risk_percent(state["risk_percent"])
        command_payload = {
            **order,
            "risk_percent": settings_risk,
            "max_open_positions": max_open_positions,
            "action": "OPEN",
            "automatic": bool(automatic),
        }
        queued = _enqueue(conn, device["device_id"], "OPEN", order["idempotency_key"], command_payload)
        conn.commit()
    return {**queued, "command_id": str(queued["command_id"]), "status": queued["status"], "accepted": True}


def queue_close_order(token: str, ticket: str, symbol: str, idempotency_key: str) -> dict[str, Any]:
    clean_ticket = str(ticket or "").strip()
    clean_symbol = str(symbol or "").strip().upper()
    key = str(idempotency_key or "").strip()
    if not _TICKET_RE.fullmatch(clean_ticket) or not _SYMBOL_RE.fullmatch(clean_symbol):
        raise ValueError("A valid open-position ticket and symbol are required.")
    if not 8 <= len(key) <= 128 or not re.fullmatch(r"[A-Za-z0-9._:-]+", key):
        raise ValueError("A unique idempotency_key between 8 and 128 safe characters is required.")
    device = _authorized_device(token)
    if not execution_server_enabled() or not database_configured():
        raise PermissionError("Exness broker execution is unavailable.")
    with psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) as conn:
        state = _device_state(conn, device["device_id"])
        _terminal_ready(state)
        # Closing/reducing an existing position remains available when new entries
        # are disabled in TradeSight. The terminal and server gates still apply.
        found = any(
            str(item.get("ticket")) == clean_ticket and str(item.get("symbol", "")).upper() == clean_symbol
            for item in state["snapshot"].get("position_items", [])
        )
        if not found:
            raise PermissionError("That broker position is not present in the latest Exness MT5 snapshot.")
        queued = _enqueue(conn, device["device_id"], "CLOSE", key, {
            "action": "CLOSE", "ticket": clean_ticket, "symbol": clean_symbol,
            "idempotency_key": key,
        })
        conn.commit()
    return {**queued, "command_id": str(queued["command_id"]), "status": queued["status"], "accepted": True}


def claim_next_command(token: str) -> dict[str, Any]:
    device = _authorized_device(token)
    if not execution_server_enabled() or not database_configured():
        return {"status": "empty"}
    now = datetime.now(timezone.utc)
    with psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) as conn:
        state = _device_state(conn, device["device_id"])
        try:
            _terminal_ready(state)
        except PermissionError:
            return {"status": "empty"}
        conn.execute("""
            UPDATE tradesight_mt5_order_commands
            SET status='EXPIRED', completed_at=NOW(),
                result='{"status":"EXPIRED","reason":"Command expired before MT5 claimed it."}'::jsonb
            WHERE device_id=%s AND status='PENDING'
              AND created_at < NOW() - INTERVAL '90 seconds'
        """, (device["device_id"],))
        row = conn.execute("""
            WITH candidate AS (
                SELECT command_id
                FROM tradesight_mt5_order_commands
                WHERE device_id=%s
                  AND (status='PENDING' OR
                       (status='CLAIMED' AND claimed_at < NOW() - INTERVAL '20 seconds'))
                  AND created_at > NOW() - INTERVAL '90 seconds'
                  AND (%s OR action='CLOSE')
                ORDER BY created_at ASC
                LIMIT 1
                FOR UPDATE SKIP LOCKED
            )
            UPDATE tradesight_mt5_order_commands c
            SET status='CLAIMED', claimed_at=%s, attempts=attempts+1
            FROM candidate
            WHERE c.command_id=candidate.command_id
            RETURNING c.command_id, c.action, c.payload, c.attempts
        """, (device["device_id"], bool(state["execution_enabled"]), now)).fetchone()
        conn.commit()
    if not row:
        return {"status": "empty"}
    payload = row["payload"] if isinstance(row["payload"], dict) else {}
    return {
        "status": "command",
        "command_id": str(row["command_id"]),
        "action": row["action"],
        "attempt": row["attempts"],
        **payload,
    }


def report_command_result(token: str, command_id: str, result: dict[str, Any]) -> dict[str, Any]:
    device = _authorized_device(token)
    try:
        command_uuid = uuid.UUID(command_id)
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError("Invalid command identifier.") from exc
    if not isinstance(result, dict):
        raise ValueError("MT5 command result must be an object.")
    status = str(result.get("status") or "").upper()
    if status not in {"FILLED", "REJECTED"}:
        raise ValueError("MT5 command status must be FILLED or REJECTED.")
    safe: dict[str, Any] = {"status": status}
    for key in ("reason", "symbol", "side", "broker_order_ticket", "broker_deal_ticket", "position_ticket", "retcode", "retcode_text"):
        value = result.get(key)
        if value is not None:
            safe[key] = str(value)[:240]
    for key in ("volume", "fill_price", "stop_loss", "take_profit"):
        value = result.get(key)
        if value is not None:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
                raise ValueError(f"MT5 result field {key} must be finite numeric data.")
            safe[key] = float(value)
    if status == "FILLED" and not safe.get("broker_order_ticket"):
        raise ValueError("A FILLED response must include the broker order ticket.")
    if not database_configured():
        raise RuntimeError("Persistent MT5 execution requires DATABASE_URL.")
    with psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) as conn:
        updated = conn.execute("""
            UPDATE tradesight_mt5_order_commands
            SET status=%s, result=%s::jsonb, completed_at=NOW()
            WHERE command_id=%s AND device_id=%s AND status='CLAIMED'
            RETURNING command_id, action, status, result
        """, (status, json.dumps(safe), command_uuid, device["device_id"])).fetchone()
        if not updated:
            existing = conn.execute("""
                SELECT command_id, action, status, result
                FROM tradesight_mt5_order_commands
                WHERE command_id=%s AND device_id=%s
            """, (command_uuid, device["device_id"])).fetchone()
            if not existing:
                raise PermissionError("The command does not belong to this paired MT5 terminal.")
            if existing["status"] in {"FILLED", "REJECTED"} and existing["result"] == safe:
                return {**dict(existing), "command_id": str(existing["command_id"]), "duplicate": True}
            raise PermissionError("The command is not awaiting a broker result.")
        conn.commit()
    return {**dict(updated), "command_id": str(updated["command_id"])}


def list_order_commands(token: str, limit: int = 30) -> dict[str, Any]:
    device = _authorized_device(token)
    if not database_configured():
        raise RuntimeError("Persistent MT5 execution requires DATABASE_URL.")
    count = max(1, min(100, int(limit)))
    with psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) as conn:
        rows = conn.execute("""
            SELECT command_id, action, payload, status, result, attempts, created_at, completed_at
            FROM tradesight_mt5_order_commands
            WHERE device_id=%s ORDER BY created_at DESC LIMIT %s
        """, (device["device_id"], count)).fetchall()
    return {"status": "ok", "orders": [
        {**dict(row), "command_id": str(row["command_id"])} for row in rows
    ]}


def record_position_samples(device_id: str, snapshot: dict[str, Any]) -> None:
    positions = snapshot.get("position_items") if isinstance(snapshot, dict) else None
    if not isinstance(positions, list) or not database_configured():
        return
    now = datetime.now(timezone.utc)
    values: list[tuple[Any, ...]] = []
    for item in positions[:50]:
        if not isinstance(item, dict):
            continue
        ticket = str(item.get("ticket") or "").strip()
        symbol = str(item.get("symbol") or "").strip().upper()
        side = str(item.get("type") or "").strip().upper()
        price = item.get("price_current")
        profit = item.get("profit")
        swap = item.get("swap", 0.0)
        numeric = (price, profit, swap)
        if not _TICKET_RE.fullmatch(ticket) or not _SYMBOL_RE.fullmatch(symbol) or side not in {"BUY", "SELL"}:
            continue
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)) for value in numeric):
            continue
        if float(price) <= 0:
            continue
        values.append((device_id, ticket, symbol, side, now, float(price), float(profit), float(swap)))
    if not values:
        return
    with psycopg.connect(_database_url(), connect_timeout=8) as conn:
        # psycopg 3 exposes executemany on cursors, not Connection objects.
        with conn.cursor() as cursor:
            cursor.executemany("""
                INSERT INTO tradesight_mt5_position_samples
                    (device_id,ticket,symbol,side,sampled_at,price_current,profit,swap)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
            """, values)
        # Seven days of detailed marks are enough for the in-app open-trade chart.
        conn.execute("""
            DELETE FROM tradesight_mt5_position_samples
            WHERE device_id=%s AND sampled_at < NOW() - INTERVAL '7 days'
        """, (device_id,))
        conn.commit()


def position_price_history(token: str, ticket: str, limit: int = 500) -> dict[str, Any]:
    device = _authorized_device(token)
    clean_ticket = str(ticket or "").strip()
    if not _TICKET_RE.fullmatch(clean_ticket):
        raise ValueError("A valid broker position ticket is required.")
    if not database_configured():
        raise RuntimeError("Persistent MT5 execution requires DATABASE_URL.")
    count = max(10, min(1000, int(limit)))
    with psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) as conn:
        rows = conn.execute("""
            SELECT ticket,symbol,side,sampled_at,price_current,profit,swap
            FROM tradesight_mt5_position_samples
            WHERE device_id=%s AND ticket=%s
            ORDER BY sampled_at DESC LIMIT %s
        """, (device["device_id"], clean_ticket, count)).fetchall()
    points = [dict(row) for row in reversed(rows)]
    return {"status": "ok", "ticket": clean_ticket, "points": points}
