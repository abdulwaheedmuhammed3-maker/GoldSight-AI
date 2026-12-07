"""Authenticated MT5 order queue shared by TradeSight V1 and V2.

The API never connects to a broker directly. A paired MT5 Expert Advisor polls
commands, revalidates the account/quote/risk locally, and reports the result.
All execution switches are OFF by default.
"""
from __future__ import annotations

import json
import math
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import psycopg
from psycopg.rows import dict_row

from app.mt5_bridge import _database_url, _device_for_token, database_configured

MAX_RISK_PERCENT = 5.0
MAX_ORDER_AGE_SECONDS = 45
HEARTBEAT_MAX_AGE_SECONDS = 90
ALLOWED_ACTIONS = {"OPEN", "CLOSE"}
ALLOWED_SIDES = {"BUY", "SELL"}


def _enabled(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def live_trading_enabled() -> bool:
    return _enabled("MT5_ALLOW_LIVE_TRADING", False)


def execution_globally_enabled() -> bool:
    return _enabled("MT5_EXECUTION_ENABLED", False)


def initialize_execution_store() -> None:
    if not database_configured():
        return
    with psycopg.connect(_database_url(), connect_timeout=8) as conn:
        conn.execute("""
            ALTER TABLE tradesight_mt5_devices
              ADD COLUMN IF NOT EXISTS execution_enabled BOOLEAN NOT NULL DEFAULT FALSE,
              ADD COLUMN IF NOT EXISTS auto_trade_enabled BOOLEAN NOT NULL DEFAULT FALSE,
              ADD COLUMN IF NOT EXISTS risk_percent DOUBLE PRECISION NOT NULL DEFAULT 0.5
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS tradesight_mt5_execution_commands (
                command_id TEXT PRIMARY KEY,
                device_id TEXT NOT NULL REFERENCES tradesight_mt5_devices(device_id),
                source_app TEXT NOT NULL CHECK (source_app IN ('V1','V2')),
                source_signal_id TEXT NOT NULL,
                action TEXT NOT NULL CHECK (action IN ('OPEN','CLOSE')),
                symbol TEXT NOT NULL,
                payload JSONB NOT NULL,
                status TEXT NOT NULL DEFAULT 'QUEUED'
                    CHECK (status IN ('QUEUED','CLAIMED','FILLED','REJECTED','CANCELLED','EXPIRED')),
                created_at TIMESTAMPTZ NOT NULL,
                expires_at TIMESTAMPTZ NOT NULL,
                claimed_at TIMESTAMPTZ,
                claim_expires_at TIMESTAMPTZ,
                completed_at TIMESTAMPTZ,
                result JSONB,
                attempt_count INTEGER NOT NULL DEFAULT 0,
                UNIQUE(device_id, source_signal_id)
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS tradesight_mt5_execution_queue_idx
            ON tradesight_mt5_execution_commands(device_id, status, created_at)
        """)
        conn.commit()


def _require_device(token: str) -> dict[str, Any]:
    device = _device_for_token(token)
    if not device:
        raise PermissionError("Unknown, revoked or invalid MT5 bridge token.")
    return device


def _device_state(conn: psycopg.Connection, device_id: str) -> dict[str, Any]:
    row = conn.execute("""
        SELECT device_id, device_name, last_seen_at, last_snapshot,
               execution_enabled, auto_trade_enabled, risk_percent, revoked_at
        FROM tradesight_mt5_devices
        WHERE device_id=%s
    """, (device_id,)).fetchone()
    if not row or row["revoked_at"] is not None:
        raise PermissionError("This MT5 bridge device is revoked.")
    snapshot = row["last_snapshot"] or {}
    last_seen = row["last_seen_at"]
    now = datetime.now(timezone.utc)
    age = (now - last_seen).total_seconds() if last_seen else None
    account_type = str(snapshot.get("account_type") or "").upper()
    terminal_ready = (
        bool(snapshot.get("connected")) and
        age is not None and age <= HEARTBEAT_MAX_AGE_SECONDS and
        bool(snapshot.get("order_execution_enabled"))
    )
    account_allowed = account_type == "DEMO" or (account_type == "REAL" and live_trading_enabled())
    server_ready = execution_globally_enabled() and account_allowed
    return {
        "device_id": row["device_id"],
        "device_name": row["device_name"],
        "last_seen_at": last_seen.isoformat() if last_seen else None,
        "heartbeat_age_seconds": round(age, 1) if age is not None else None,
        "account_type": account_type or None,
        "broker": snapshot.get("broker"),
        "server": snapshot.get("server"),
        "account_currency": snapshot.get("account_currency"),
        "connected": bool(snapshot.get("connected")),
        "balance": snapshot.get("balance"),
        "equity": snapshot.get("equity"),
        "open_positions": snapshot.get("open_positions", 0),
        "position_items": snapshot.get("position_items") or [],
        "terminal_execution_ready": terminal_ready,
        "server_execution_enabled": execution_globally_enabled(),
        "live_trading_enabled": live_trading_enabled(),
        "ready": bool(terminal_ready and server_ready),
        "execution_enabled": bool(row["execution_enabled"]),
        "auto_trade_enabled": bool(row["auto_trade_enabled"]),
        "risk_percent": float(row["risk_percent"]),
    }


def get_execution_settings(token: str) -> dict[str, Any]:
    device = _require_device(token)
    if not database_configured():
        raise RuntimeError("MT5 execution requires persistent PostgreSQL.")
    with psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) as conn:
        state = _device_state(conn, device["device_id"])
    return {"status": "ok", **state, "max_open_positions": 3}


def update_execution_settings(
    token: str,
    *,
    execution_enabled: bool | None = None,
    auto_trade_enabled: bool | None = None,
    risk_percent: float | None = None,
) -> dict[str, Any]:
    device = _require_device(token)
    if not database_configured():
        raise RuntimeError("MT5 execution requires persistent PostgreSQL.")
    if execution_enabled is not None and not isinstance(execution_enabled, bool):
        raise ValueError("execution_enabled must be boolean.")
    if auto_trade_enabled is not None and not isinstance(auto_trade_enabled, bool):
        raise ValueError("auto_trade_enabled must be boolean.")
    if risk_percent is not None:
        if isinstance(risk_percent, bool) or not isinstance(risk_percent, (int, float)):
            raise ValueError("risk_percent must be numeric.")
        if not math.isfinite(float(risk_percent)) or not 0.1 <= float(risk_percent) <= MAX_RISK_PERCENT:
            raise ValueError("Risk per broker trade must be between 0.1% and 5%.")
    with psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) as conn:
        state = _device_state(conn, device["device_id"])
        next_enabled = state["execution_enabled"] if execution_enabled is None else execution_enabled
        next_auto = state["auto_trade_enabled"] if auto_trade_enabled is None else auto_trade_enabled
        if next_enabled and not state["ready"]:
            raise RuntimeError(
                "MT5 execution is not ready. Confirm the server execution switch, a fresh connected terminal, "
                "and EnableOrderExecution in the MT5 Expert Advisor."
            )
        if next_auto and not next_enabled:
            raise ValueError("Enable broker execution before enabling Broker Auto Trade.")
        conn.execute("""
            UPDATE tradesight_mt5_devices
            SET execution_enabled=%s,
                auto_trade_enabled=%s,
                risk_percent=COALESCE(%s, risk_percent)
            WHERE device_id=%s AND revoked_at IS NULL
        """, (next_enabled, next_auto, float(risk_percent) if risk_percent is not None else None, device["device_id"]))
        conn.commit()
        state = _device_state(conn, device["device_id"])
    return {"status": "ok", **state, "max_open_positions": 3}


def _positive_number(payload: dict[str, Any], key: str) -> float:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{key} must be numeric.")
    number = float(value)
    if not math.isfinite(number) or number <= 0 or number > 1e12:
        raise ValueError(f"{key} must be a positive finite number.")
    return number


def _validate_open_payload(payload: dict[str, Any]) -> dict[str, Any]:
    symbol = str(payload.get("symbol") or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9._-]{3,24}", symbol):
        raise ValueError("A valid broker symbol is required.")
    side = str(payload.get("side") or "").strip().upper()
    if side not in ALLOWED_SIDES:
        raise ValueError("side must be BUY or SELL.")
    volume = _positive_number(payload, "volume")
    entry = _positive_number(payload, "entry")
    stop_loss = _positive_number(payload, "stop_loss")
    targets = payload.get("take_profits")
    if not isinstance(targets, list) or len(targets) not in (3, 4):
        raise ValueError("Three or four take-profit levels are required.")
    clean_targets: list[float] = []
    for target in targets:
        if isinstance(target, bool) or not isinstance(target, (int, float)):
            raise ValueError("Every take-profit level must be numeric.")
        value = float(target)
        if not math.isfinite(value) or value <= 0:
            raise ValueError("Every take-profit level must be positive and finite.")
        clean_targets.append(value)
    if side == "BUY":
        if not stop_loss < entry or any(a >= b for a, b in zip([entry, *clean_targets[:-1]], clean_targets)):
            raise ValueError("BUY levels must be ordered: stop-loss below entry, then ascending targets.")
    else:
        if not stop_loss > entry or any(a <= b for a, b in zip([entry, *clean_targets[:-1]], clean_targets)):
            raise ValueError("SELL levels must be ordered: stop-loss above entry, then descending targets.")
    risk_percent = payload.get("risk_percent", 0.5)
    if isinstance(risk_percent, bool) or not isinstance(risk_percent, (int, float)):
        raise ValueError("risk_percent must be numeric.")
    risk_percent = float(risk_percent)
    if not math.isfinite(risk_percent) or not 0.1 <= risk_percent <= MAX_RISK_PERCENT:
        raise ValueError("risk_percent must be between 0.1% and 5%.")
    timeframe = str(payload.get("timeframe") or "").strip()[:8]
    source_signal_id = str(payload.get("signal_id") or "").strip()
    if not source_signal_id or len(source_signal_id) > 160:
        raise ValueError("A stable signal_id is required for duplicate-order protection.")
    return {
        "symbol": symbol,
        "side": side,
        "volume": volume,
        "entry": entry,
        "stop_loss": stop_loss,
        "take_profits": clean_targets,
        "timeframe": timeframe,
        "signal_id": source_signal_id,
        "risk_percent": risk_percent,
        "max_open_positions": 3,
    }


def create_open_command(token: str, source_app: str, payload: dict[str, Any]) -> dict[str, Any]:
    device = _require_device(token)
    app = str(source_app or "").strip().upper()
    if app not in {"V1", "V2"}:
        raise ValueError("source_app must be V1 or V2.")
    order = _validate_open_payload(payload)
    if not execution_globally_enabled():
        raise RuntimeError("Broker execution is disabled on the TradeSight server.")
    if not database_configured():
        raise RuntimeError("MT5 execution requires persistent PostgreSQL.")
    now = datetime.now(timezone.utc)
    with psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) as conn:
        state = _device_state(conn, device["device_id"])
        if not state["execution_enabled"] or not state["ready"]:
            raise RuntimeError("Broker execution is not armed or the MT5 terminal is not ready.")
        if state["account_type"] == "REAL" and not live_trading_enabled():
            raise PermissionError("Live-account execution is disabled by the TradeSight server.")
        age = state["heartbeat_age_seconds"]
        if age is None or age > HEARTBEAT_MAX_AGE_SECONDS:
            raise RuntimeError("The MT5 terminal heartbeat is too old to execute a new order.")
        snapshot = state["position_items"]
        if int(state["open_positions"] or 0) >= 3:
            raise RuntimeError("The MT5 account already has three open positions.")
        if any(str(item.get("symbol", "")).upper() == order["symbol"] for item in snapshot):
            raise RuntimeError("An MT5 position is already open for this symbol.")
        equity = state["equity"] or state["balance"]
        if not isinstance(equity, (int, float)) or float(equity) <= 0:
            raise RuntimeError("The MT5 terminal must send a current equity snapshot before orders can be queued.")
        if order["risk_percent"] > state["risk_percent"] + 1e-9:
            raise ValueError("Requested trade risk exceeds the maximum risk saved for this MT5 device.")
        # Check for a queued/claimed order for the same symbol before accepting another one.
        pending = conn.execute("""
            SELECT command_id FROM tradesight_mt5_execution_commands
            WHERE device_id=%s AND symbol=%s AND status IN ('QUEUED','CLAIMED')
              AND expires_at>%s LIMIT 1
        """, (device["device_id"], order["symbol"], now)).fetchone()
        if pending:
            raise RuntimeError("An order for this symbol is already waiting for MT5 execution.")
        command_id = uuid.uuid4().hex
        full_payload = {
            **order,
            "source_app": app,
            "account_type": state["account_type"],
            "risk_equity": float(equity),
            "risk_budget": float(equity) * order["risk_percent"] / 100.0,
            "created_at": now.isoformat(),
        }
        inserted = conn.execute("""
            INSERT INTO tradesight_mt5_execution_commands
              (command_id,device_id,source_app,source_signal_id,action,symbol,payload,status,created_at,expires_at)
            VALUES (%s,%s,%s,%s,'OPEN',%s,%s::jsonb,'QUEUED',%s,%s)
            ON CONFLICT (device_id, source_signal_id) DO NOTHING
            RETURNING command_id
        """, (command_id, device["device_id"], app, order["signal_id"], order["symbol"],
              json.dumps(full_payload), now, now + timedelta(seconds=MAX_ORDER_AGE_SECONDS))).fetchone()
        if not inserted:
            existing = conn.execute("""
                SELECT command_id,status,result FROM tradesight_mt5_execution_commands
                WHERE device_id=%s AND source_signal_id=%s
            """, (device["device_id"], order["signal_id"])).fetchone()
            conn.commit()
            return {"status": "duplicate", **dict(existing)}
        conn.commit()
    return {"status": "queued", "command_id": command_id, "expires_at": (now + timedelta(seconds=MAX_ORDER_AGE_SECONDS)).isoformat()}


def create_close_command(token: str, source_app: str, ticket: str, symbol: str) -> dict[str, Any]:
    device = _require_device(token)
    app = str(source_app or "").strip().upper()
    clean_ticket = str(ticket or "").strip()
    clean_symbol = str(symbol or "").strip().upper()
    if app not in {"V1", "V2"} or not clean_ticket or len(clean_ticket) > 32:
        raise ValueError("A valid source_app and MT5 position ticket are required.")
    if not re.fullmatch(r"[A-Z0-9._-]{3,24}", clean_symbol):
        raise ValueError("A valid broker symbol is required.")
    if not execution_globally_enabled() or not database_configured():
        raise RuntimeError("MT5 execution is not available.")
    now = datetime.now(timezone.utc)
    source_signal_id = f"CLOSE:{clean_ticket}:{uuid.uuid4().hex[:12]}"
    with psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) as conn:
        state = _device_state(conn, device["device_id"])
        if not state["execution_enabled"] or not state["ready"]:
            raise RuntimeError("Broker execution is not armed or the MT5 terminal is not ready.")
        exists = any(str(item.get("ticket")) == clean_ticket and str(item.get("symbol", "")).upper() == clean_symbol
                     for item in state["position_items"])
        if not exists:
            raise RuntimeError("That MT5 position was not present in the latest terminal snapshot.")
        command_id = uuid.uuid4().hex
        payload = {"ticket": clean_ticket, "symbol": clean_symbol, "source_app": app}
        conn.execute("""
            INSERT INTO tradesight_mt5_execution_commands
              (command_id,device_id,source_app,source_signal_id,action,symbol,payload,status,created_at,expires_at)
            VALUES (%s,%s,%s,%s,'CLOSE',%s,%s::jsonb,'QUEUED',%s,%s)
        """, (command_id, device["device_id"], app, source_signal_id, clean_symbol,
              json.dumps(payload), now, now + timedelta(seconds=MAX_ORDER_AGE_SECONDS)))
        conn.commit()
    return {"status": "queued", "command_id": command_id}


def claim_next_command(token: str) -> dict[str, Any] | None:
    device = _require_device(token)
    if not execution_globally_enabled() or not database_configured():
        return None
    now = datetime.now(timezone.utc)
    with psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) as conn:
        state = _device_state(conn, device["device_id"])
        if not state["ready"] or not state["execution_enabled"]:
            return None
        conn.execute("""
            UPDATE tradesight_mt5_execution_commands
            SET status='EXPIRED', completed_at=%s
            WHERE device_id=%s AND status='QUEUED' AND expires_at<=%s
        """, (now, device["device_id"], now))
        row = conn.execute("""
            WITH candidate AS (
              SELECT command_id
              FROM tradesight_mt5_execution_commands
              WHERE device_id=%s AND expires_at>%s
                AND (status='QUEUED' OR (status='CLAIMED' AND claim_expires_at<=%s))
              ORDER BY created_at
              FOR UPDATE SKIP LOCKED
              LIMIT 1
            )
            UPDATE tradesight_mt5_execution_commands AS command
            SET status='CLAIMED', claimed_at=%s,
                claim_expires_at=%s, attempt_count=attempt_count+1
            FROM candidate
            WHERE command.command_id=candidate.command_id
            RETURNING command.command_id, command.action, command.symbol,
                      command.payload, command.expires_at
        """, (device["device_id"], now, now, now, now + timedelta(seconds=30))).fetchone()
        conn.commit()
    if not row:
        return None
    payload = row["payload"] if isinstance(row["payload"], dict) else json.loads(row["payload"])
    return {
        "command_id": row["command_id"],
        "action": row["action"],
        "symbol": row["symbol"],
        "payload": payload,
        "expires_at": row["expires_at"].isoformat(),
    }


def complete_command(token: str, command_id: str, result: dict[str, Any]) -> dict[str, Any]:
    device = _require_device(token)
    if not isinstance(result, dict):
        raise ValueError("Execution result must be an object.")
    status = str(result.get("status") or "").strip().upper()
    if status not in {"FILLED", "REJECTED"}:
        raise ValueError("Execution result status must be FILLED or REJECTED.")
    allowed = {"status", "reason", "broker_order_ticket", "broker_deal_ticket", "symbol",
               "side", "volume", "fill_price", "stop_loss", "take_profit", "retcode", "retcode_text"}
    clean: dict[str, Any] = {}
    for key in allowed:
        if key not in result:
            continue
        value = result[key]
        if key in {"volume", "fill_price", "stop_loss", "take_profit"} and value is not None:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
                raise ValueError(f"{key} must be a finite number.")
            clean[key] = float(value)
        elif value is not None:
            clean[key] = str(value)[:240]
    clean["status"] = status
    if not database_configured():
        raise RuntimeError("MT5 execution requires persistent PostgreSQL.")
    with psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) as conn:
        row = conn.execute("""
            UPDATE tradesight_mt5_execution_commands
            SET status=%s, completed_at=%s, claim_expires_at=NULL, result=%s::jsonb
            WHERE command_id=%s AND device_id=%s AND status='CLAIMED'
            RETURNING command_id,status,result
        """, (status, datetime.now(timezone.utc), json.dumps(clean), command_id, device["device_id"])).fetchone()
        if not row:
            raise PermissionError("Command is unknown, expired, already completed or belongs to another terminal.")
        conn.commit()
    return {"status": "ok", "command_id": row["command_id"], "result": row["result"]}


def cancel_command(token: str, command_id: str) -> dict[str, Any]:
    device = _require_device(token)
    if not database_configured():
        raise RuntimeError("MT5 execution requires persistent PostgreSQL.")
    with psycopg.connect(_database_url(), connect_timeout=8) as conn:
        row = conn.execute("""
            UPDATE tradesight_mt5_execution_commands
            SET status='CANCELLED',completed_at=%s
            WHERE command_id=%s AND device_id=%s AND status='QUEUED'
            RETURNING command_id
        """, (datetime.now(timezone.utc), command_id, device["device_id"])).fetchone()
        conn.commit()
    if not row:
        raise RuntimeError("This order is no longer waiting in the queue and cannot be cancelled.")
    return {"status": "cancelled", "command_id": command_id}


def list_commands(token: str, limit: int = 20) -> list[dict[str, Any]]:
    device = _require_device(token)
    if not database_configured():
        raise RuntimeError("MT5 execution requires persistent PostgreSQL.")
    count = max(1, min(50, int(limit)))
    with psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row) as conn:
        rows = conn.execute("""
            SELECT command_id,source_app,source_signal_id,action,symbol,status,
                   created_at,completed_at,result
            FROM tradesight_mt5_execution_commands
            WHERE device_id=%s ORDER BY created_at DESC LIMIT %s
        """, (device["device_id"], count)).fetchall()
    return [dict(row) for row in rows]
