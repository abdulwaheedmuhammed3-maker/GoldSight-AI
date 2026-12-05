"""Persistent server-side recording of valid setups.

Requires DATABASE_URL pointing to a persistent PostgreSQL database. No browser
state or ephemeral local file is used as the source of truth.
"""
from __future__ import annotations

import json
import os
import math
import threading
from datetime import datetime, timezone, timedelta
from typing import Any

import psycopg
from psycopg_pool import ConnectionPool
from psycopg.rows import dict_row

_pool: ConnectionPool | None = None
_pool_lock = threading.Lock()


def _database_pool_settings() -> tuple[int, float]:
    """Return a bounded pool size and wait timeout for the API's concurrent recorder work."""
    try:
        configured_size = int(os.getenv("TRADESIGHT_DB_POOL_MAX_SIZE", "6"))
    except (TypeError, ValueError):
        configured_size = 6
    try:
        configured_timeout = float(os.getenv("TRADESIGHT_DB_POOL_TIMEOUT_SECONDS", "20"))
    except (TypeError, ValueError):
        configured_timeout = 20.0
    max_size = max(4, min(10, configured_size))
    timeout = max(10.0, min(30.0, configured_timeout))
    return max_size, timeout


def _get_pool() -> ConnectionPool:
    """Return the process-wide bounded pool used by hot-path persistence.

    Aiven connections are reused instead of opening a fresh TLS/PostgreSQL
    session for every candle or setup operation. The lock prevents concurrent
    first requests from creating duplicate pools during API startup.
    """
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                max_size, timeout = _database_pool_settings()
                _pool = ConnectionPool(
                    conninfo=_database_url(),
                    min_size=1,
                    max_size=max_size,
                    timeout=timeout,
                    kwargs={"connect_timeout": 8},
                    reconnect_timeout=30,
                    name="tradesight-postgres",
                    open=True,
                )
    return _pool


def database_configured() -> bool:
    return bool(os.getenv("DATABASE_URL", "").strip())


def _database_url() -> str:
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError("DATABASE_URL is not configured; persistent setup history is disabled.")
    # Render may provide postgres://; psycopg accepts postgresql:// consistently.
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    return url


def initialize_history_store() -> None:
    if not database_configured():
        return
    with psycopg.connect(_database_url(), connect_timeout=8) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS goldsight_setup_history (
                id BIGSERIAL PRIMARY KEY,
                signal_key TEXT NOT NULL UNIQUE,
                symbol TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                side TEXT NOT NULL CHECK (side IN ('BUY', 'SELL')),
                signal_time TIMESTAMPTZ NOT NULL,
                detected_at TIMESTAMPTZ NOT NULL,
                entry DOUBLE PRECISION NOT NULL,
                stop_loss DOUBLE PRECISION NOT NULL,
                take_profits JSONB NOT NULL,
                rr JSONB,
                confidence INTEGER,
                trend TEXT,
                reasons JSONB NOT NULL,
                invalidation TEXT,
                provider TEXT,
                status TEXT NOT NULL DEFAULT 'DETECTED',
                outcome_at TIMESTAMPTZ,
                outcome_price DOUBLE PRECISION,
                entered_at TIMESTAMPTZ,
                reached_target INTEGER,
                targets_hit JSONB NOT NULL DEFAULT '[]'::jsonb
            )
        """)
        conn.execute("ALTER TABLE goldsight_setup_history ADD COLUMN IF NOT EXISTS trade_type TEXT NOT NULL DEFAULT 'TECHNICAL TRADE'")
        conn.execute("ALTER TABLE goldsight_setup_history ADD COLUMN IF NOT EXISTS news_context JSONB")
        conn.execute("ALTER TABLE goldsight_setup_history ADD COLUMN IF NOT EXISTS entry_style TEXT NOT NULL DEFAULT 'STANDARD'")
        conn.execute("ALTER TABLE goldsight_setup_history ADD COLUMN IF NOT EXISTS outcome_at TIMESTAMPTZ")
        conn.execute("ALTER TABLE goldsight_setup_history ADD COLUMN IF NOT EXISTS outcome_price DOUBLE PRECISION")
        conn.execute("ALTER TABLE goldsight_setup_history ADD COLUMN IF NOT EXISTS entered_at TIMESTAMPTZ")
        conn.execute("ALTER TABLE goldsight_setup_history ADD COLUMN IF NOT EXISTS reached_target INTEGER")
        conn.execute("ALTER TABLE goldsight_setup_history ADD COLUMN IF NOT EXISTS targets_hit JSONB NOT NULL DEFAULT '[]'::jsonb")
        conn.execute("ALTER TABLE goldsight_setup_history ADD COLUMN IF NOT EXISTS last_quote_at TIMESTAMPTZ")
        conn.execute("CREATE INDEX IF NOT EXISTS goldsight_setup_detected_at_idx ON goldsight_setup_history (detected_at DESC)")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS goldsight_push_subscriptions (
                endpoint TEXT PRIMARY KEY,
                subscription JSONB NOT NULL,
                created_at TIMESTAMPTZ NOT NULL,
                last_seen_at TIMESTAMPTZ NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS goldsight_notifications (
                id BIGSERIAL PRIMARY KEY,
                event_key TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                body TEXT NOT NULL,
                payload JSONB NOT NULL,
                created_at TIMESTAMPTZ NOT NULL
            )
        """)
        conn.execute("ALTER TABLE goldsight_notifications ADD COLUMN IF NOT EXISTS push_sent_at TIMESTAMPTZ")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS tradesight_gis_gci_shadow (
                id BIGSERIAL PRIMARY KEY,
                candidate_key TEXT NOT NULL UNIQUE,
                symbol TEXT NOT NULL,
                side TEXT NOT NULL CHECK (side IN ('BUY', 'SELL')),
                signal_time TIMESTAMPTZ NOT NULL,
                detected_at TIMESTAMPTZ NOT NULL,
                entry DOUBLE PRECISION NOT NULL,
                stop_loss DOUBLE PRECISION NOT NULL,
                take_profits JSONB NOT NULL,
                rr JSONB,
                gci_score DOUBLE PRECISION,
                gci_band TEXT,
                gci_regime TEXT,
                gci_status TEXT,
                weekly_as_of TIMESTAMPTZ,
                price_basis TEXT,
                quote_status TEXT,
                targets_hit JSONB NOT NULL DEFAULT '[]'::jsonb,
                status TEXT NOT NULL DEFAULT 'OPEN',
                outcome_at TIMESTAMPTZ,
                outcome_price DOUBLE PRECISION,
                bars_observed INTEGER NOT NULL DEFAULT 0,
                last_processed_candle TIMESTAMPTZ,
                ambiguous_same_candle BOOLEAN NOT NULL DEFAULT FALSE,
                max_favourable_excursion_r DOUBLE PRECISION,
                max_adverse_excursion_r DOUBLE PRECISION,
                updated_at TIMESTAMPTZ NOT NULL
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS tradesight_gis_gci_shadow_status_idx ON tradesight_gis_gci_shadow (symbol, status, detected_at DESC)")
        conn.commit()


def is_symbol_in_setup_cooldown(symbol: str, cooldown_minutes: int = 10) -> bool:
    """Apply cooldown only when persistence is healthy; DB outages never block signal analysis."""
    if not database_configured():
        return False
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=max(1, cooldown_minutes))
    try:
        with _get_pool().connection() as conn:
            row = conn.execute(
                """SELECT 1 FROM goldsight_setup_history
                   WHERE UPPER(symbol) = UPPER(%s) AND detected_at >= %s
                   ORDER BY detected_at DESC LIMIT 1""",
                (symbol, cutoff),
            ).fetchone()
        return row is not None
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning(
            "Setup cooldown persistence unavailable; continuing fresh signal analysis: %s",
            type(exc).__name__,
        )
        return False


def _record_setup_persisted(symbol: str, timeframe: str, market_data: dict[str, Any]) -> bool:
    """Insert one genuinely observed, fresh BUY/SELL setup; duplicate candles are ignored."""
    signal = market_data.get("signal") or {}
    if market_data.get("status") != "LIVE" or signal.get("status") not in {"BUY", "SELL"}:
        return False
    if signal.get("signal_fresh") is not True:
        return False
    signal_time = signal.get("signal_time")
    entry, stop_loss = signal.get("entry"), signal.get("stop_loss")
    take_profits = signal.get("take_profits")
    if not signal_time or entry is None or stop_loss is None or not isinstance(take_profits, list) or not take_profits:
        return False
    try:
        parsed_signal_time = datetime.fromisoformat(signal_time.replace("Z", "+00:00"))
        if parsed_signal_time.tzinfo is None:
            parsed_signal_time = parsed_signal_time.replace(tzinfo=timezone.utc)
        parsed_signal_time = parsed_signal_time.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return False
    side = signal["status"]
    key = f"{symbol}:{timeframe}:{side}:{parsed_signal_time.isoformat()}"
    with _get_pool().connection() as conn:
        # signal_key uniquely identifies symbol + timeframe + side + completed
        # signal candle. This blocks duplicate alerts, not distinct opportunities.
        result = conn.execute("""
            INSERT INTO goldsight_setup_history (
                signal_key, symbol, timeframe, side, signal_time, detected_at,
                entry, stop_loss, take_profits, rr, confidence, trend, reasons,
                invalidation, provider, trade_type, news_context, entry_style
            ) VALUES (
                %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s,
                %s::jsonb, %s, %s, %s, %s::jsonb, %s
            )
            ON CONFLICT (signal_key) DO NOTHING
            RETURNING id
        """, (
            key, symbol, timeframe, side, parsed_signal_time, datetime.now(timezone.utc),
            float(entry), float(stop_loss), json.dumps(take_profits),
            json.dumps(signal.get("rr")) if signal.get("rr") is not None else None,
            signal.get("confidence"), signal.get("trend"),
            json.dumps(signal.get("reasons") or []), signal.get("invalidation"),
            market_data.get("provider"),
            signal.get("trade_type", "TECHNICAL TRADE"),
            json.dumps(signal.get("news_context")) if signal.get("news_context") is not None else None,
            signal.get("entry_style", "STANDARD"),
        ))
        inserted_row = result.fetchone()
        inserted = inserted_row is not None
        inserted_setup_id = int(inserted_row[0]) if inserted_row else None
        notification_signal = None
        order_type = None
        if inserted:
            # Commit the confirmed setup and its notification outbox event in
            # the same transaction. A crash between recording and push delivery
            # therefore leaves a retryable event, never an orphaned setup.
            from app.push_notifications import classify_order_type, queue_setup_notification
            quote_price = market_data.get("ask") if side == "BUY" else market_data.get("bid")
            if quote_price is None:
                quote_price = market_data.get("price")
            order_type = classify_order_type(side, entry, quote_price)
            notification_signal = dict(signal)
            notification_signal["order_type"] = order_type
            notification_signal["setup_id"] = inserted_setup_id
            notification_signal["signal_key"] = key
            queue_setup_notification(
                conn, symbol, timeframe, notification_signal, order_type
            )
        conn.commit()
    if inserted and notification_signal is not None:
        try:
            from app.push_notifications import send_setup_notification
            # The durable outbox row already exists; this is an immediate
            # delivery attempt. The background retry recovers any interruption.
            send_setup_notification(symbol, timeframe, notification_signal, order_type)
        except Exception:
            import logging
            logging.getLogger(__name__).exception("Could not deliver setup push notification")
    return inserted




def record_setup(symbol: str, timeframe: str, market_data: dict[str, Any]) -> bool:
    """Persist a setup only when storage is healthy; keep live analysis independent."""
    try:
        return _record_setup_persisted(symbol, timeframe, market_data)
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning(
            "Setup persistence unavailable; live market analysis remains enabled: %s",
            type(exc).__name__,
        )
        return False


def _target_reached_before_entry(side: str, low: float, high: float, entry: float, targets: list[float]) -> bool:
    """Return true when price reaches a profit target without ever touching entry."""
    if low <= entry <= high:
        return False
    if side == "BUY":
        return low > entry and any(high >= target for target in targets)
    return high < entry and any(low <= target for target in targets)


def _same_candle_outcome(side: str, low: float, high: float, stop: float, targets: list[float]) -> tuple[str | None, float | None, list[int]]:
    """Return all touched targets even when the same candle also touches SL.

    Setup-history policy gives target progress priority when a candle contains
    both target and stop touches: persist every newly touched TP, emit its
    notification, and also retain the independent SL event. The final history
    outcome is then the highest TP reached before/with that stop, never SL.
    """
    stop_hit = low <= stop if side == "BUY" else high >= stop
    touched = [i for i, target in enumerate(targets)
               if (high >= target if side == "BUY" else low <= target)]
    if stop_hit:
        return "SL_HIT", stop, touched
    if touched:
        highest = max(touched)
        return f"TP{highest + 1}_HIT", targets[highest], touched
    return None, None, []


def _preserve_tp_outcome_after_stop(
    candle_status: str, candle_price: float | None, candle_stamp: datetime,
    hit_indices: set[int], targets: list[float], highest_tp_stamp: datetime | None,
) -> tuple[str, float | None, datetime]:
    """A setup that reached any TP remains TP_HIT in terminal history status."""
    if candle_status == "SL_HIT" and hit_indices:
        highest = max(hit_indices)
        return f"TP{highest + 1}_HIT", targets[highest], highest_tp_stamp or candle_stamp
    return candle_status, candle_price, candle_stamp



def _new_outcome_events(previous_hits: set[int], touched_indices: list[int], stop_hit: bool) -> list[tuple[str, int | None]]:
    """Return only newly reached TP levels plus an independent SL event."""
    events = [("TP", index + 1) for index in sorted(set(touched_indices) - set(previous_hits))]
    if stop_hit:
        events.append(("SL", None))
    return events


def _setup_activation_notification_event(
    row: dict[str, Any], symbol: str, timeframe: str, entered_at: datetime | None,
) -> dict[str, Any] | None:
    """Build the once-only activation event when a DETECTED setup first touches entry."""
    if row.get("status") != "DETECTED" or entered_at is None:
        return None
    signal_time = row["signal_time"]
    signal_time_text = signal_time.isoformat() if hasattr(signal_time, "isoformat") else str(signal_time)
    return {
        "setup_id": row["id"],
        "signal_key": f"{symbol}:{timeframe}:{row['side']}:{signal_time_text}",
        "symbol": symbol,
        "timeframe": timeframe,
        "side": row["side"],
        "signal_time": signal_time_text,
        "entry": float(row["entry"]),
        "stop_loss": float(row["stop_loss"]),
        "take_profits": [float(value) for value in (row.get("take_profits") or [])],
        "event_type": "ACTIVE",
        "outcome_at": entered_at.isoformat(),
    }


def _canonical_outcome_provider(value: Any) -> str:
    """Normalize candle and quote provider labels before matching a setup to its quote."""
    label = str(value or "").strip().lower()
    if not label:
        return ""
    if "mt5" in label:
        return "mt5"
    for provider in ("exness", "oanda", "binance", "biquote"):
        if provider in label:
            return provider
    return label.split(" · ", 1)[0].strip()


def _validated_outcome_quote(symbol: str, quote: dict[str, Any], now: datetime | None = None) -> dict[str, Any] | None:
    """Accept only a fresh, positive, correctly-sided quote from the requested symbol."""
    if not isinstance(quote, dict) or str(quote.get("status") or "").upper() != "LIVE":
        return None
    if str(quote.get("symbol") or "").upper() != symbol.upper():
        return None
    quote_type = str(quote.get("quote_type") or "").lower()
    if "snapshot" in quote_type or "cached" in quote_type:
        return None
    provider = _canonical_outcome_provider(quote.get("provider"))
    if not provider:
        return None

    try:
        bid_raw, ask_raw = quote.get("bid"), quote.get("ask")
        if (
            isinstance(bid_raw, bool) or isinstance(ask_raw, bool)
            or not isinstance(bid_raw, (int, float))
            or not isinstance(ask_raw, (int, float))
        ):
            return None
        bid, ask = float(bid_raw), float(ask_raw)
        if not math.isfinite(bid) or not math.isfinite(ask) or bid <= 0 or ask < bid:
            return None
        stamp_raw = quote.get("updated_at")
        if not isinstance(stamp_raw, str) or not stamp_raw.strip():
            return None
        stamp = datetime.fromisoformat(stamp_raw.replace("Z", "+00:00"))
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            return None
        stamp = stamp.astimezone(timezone.utc)
        current = now or datetime.now(timezone.utc)
        age = (current.astimezone(timezone.utc) - stamp).total_seconds()
        if not math.isfinite(age) or age < -5 or age > 60:
            return None
    except (TypeError, ValueError, OverflowError, AttributeError):
        return None

    return {
        **quote,
        "symbol": symbol.upper(),
        "provider_key": provider,
        "bid": bid,
        "ask": ask,
        "stamp": stamp,
    }


def _quote_entry_crossed(
    row: dict[str, Any],
    quote: dict[str, Any],
    previous_quote: dict[str, Any] | None,
) -> bool:
    """Detect an entry crossing from two successive accepted quotes, not a midpoint guess."""
    side = str(row.get("side") or "").upper()
    entry = float(row["entry"])
    current_executable = quote["ask"] if side == "BUY" else quote["bid"]
    # A quote whose spread straddles the entry is enough to confirm a touch.
    if quote["bid"] <= entry <= quote["ask"]:
        return True

    previous = _validated_outcome_quote(str(row.get("symbol") or quote["symbol"]), previous_quote or {})
    if (
        previous is None
        or previous["provider_key"] != quote["provider_key"]
        or previous["stamp"] >= quote["stamp"]
    ):
        return False
    signal_time = row.get("signal_time")
    if signal_time is not None:
        if signal_time.tzinfo is None:
            signal_time = signal_time.replace(tzinfo=timezone.utc)
        if previous["stamp"] <= signal_time.astimezone(timezone.utc):
            return False
    previous_executable = previous["ask"] if side == "BUY" else previous["bid"]
    return min(previous_executable, current_executable) <= entry <= max(previous_executable, current_executable)


def _evaluate_setup_quote_row(
    row: dict[str, Any],
    quote: dict[str, Any],
    previous_quote: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Apply one validated quote to one setup and return a durable state transition."""
    symbol = str(row.get("symbol") or quote.get("symbol") or "").upper()
    timeframe = str(row.get("timeframe") or "")
    side = str(row.get("side") or "").upper()
    if side not in {"BUY", "SELL"}:
        return None
    if _canonical_outcome_provider(row.get("provider")) != quote.get("provider_key"):
        return None

    stamp = quote["stamp"]
    signal_time = row.get("signal_time")
    if signal_time is None:
        return None
    if signal_time.tzinfo is None:
        signal_time = signal_time.replace(tzinfo=timezone.utc)
    signal_time = signal_time.astimezone(timezone.utc)
    if stamp <= signal_time:
        return None

    last_quote_at = row.get("last_quote_at")
    if last_quote_at is not None:
        if last_quote_at.tzinfo is None:
            last_quote_at = last_quote_at.replace(tzinfo=timezone.utc)
        if stamp <= last_quote_at.astimezone(timezone.utc):
            return None

    entry = float(row["entry"])
    stop = float(row["stop_loss"])
    try:
        raw_targets = row.get("take_profits") or []
        if isinstance(raw_targets, str):
            raw_targets = json.loads(raw_targets)
        targets = [float(value) for value in raw_targets]
        if not targets or any(not math.isfinite(value) or value <= 0 for value in targets):
            return None
    except (TypeError, ValueError, json.JSONDecodeError):
        return None

    hit_indices = set()
    try:
        raw_hits = row.get("targets_hit") or []
        if isinstance(raw_hits, str):
            raw_hits = json.loads(raw_hits)
        hit_indices = {
            int(value) for value in raw_hits
            if not isinstance(value, bool) and 0 <= int(value) < len(targets)
        }
    except (TypeError, ValueError, json.JSONDecodeError):
        hit_indices = set()

    current_status = str(row.get("status") or "DETECTED").upper()
    entered_at = row.get("entered_at")
    if entered_at is not None and entered_at.tzinfo is None:
        entered_at = entered_at.replace(tzinfo=timezone.utc)
    outcome_at = row.get("outcome_at")
    if outcome_at is not None and outcome_at.tzinfo is None:
        outcome_at = outcome_at.replace(tzinfo=timezone.utc)
    outcome_price = row.get("outcome_price")
    reached_target = row.get("reached_target")
    events: list[dict[str, Any]] = []
    next_status = current_status

    if entered_at is None:
        if not _quote_entry_crossed(row, quote, previous_quote):
            # A stop or target reached before entry voids a missed setup.
            pre_entry_stop = (
                quote["bid"] <= stop if side == "BUY" else quote["ask"] >= stop
            )
            pre_entry_targets = [
                index for index, target in enumerate(targets)
                if (quote["bid"] >= target if side == "BUY" else quote["ask"] <= target)
            ]
            if pre_entry_stop or pre_entry_targets:
                next_status = "VOID"
                outcome_at = stamp
                outcome_price = stop if pre_entry_stop else targets[max(pre_entry_targets)]
            return {
                "status": next_status,
                "entered_at": entered_at,
                "reached_target": reached_target,
                "targets_hit": sorted(hit_indices),
                "outcome_at": outcome_at,
                "outcome_price": outcome_price,
                "last_quote_at": stamp,
                "events": events,
            }

        entered_at = stamp
        activation = _setup_activation_notification_event(row, symbol, timeframe, entered_at)
        if activation is not None:
            events.append(activation)
        next_status = "ACTIVE"

    # Closing a BUY uses bid; closing a SELL uses ask.
    exit_price = quote["bid"] if side == "BUY" else quote["ask"]
    stop_hit = exit_price <= stop if side == "BUY" else exit_price >= stop
    touched = [
        index for index, target in enumerate(targets)
        if (exit_price >= target if side == "BUY" else exit_price <= target)
    ]

    if stop_hit:
        if not any(event.get("event_type") == "SL" for event in events):
            events.append({
                "setup_id": row["id"],
                "signal_key": f"{symbol}:{timeframe}:{side}:{signal_time.isoformat()}",
                "symbol": symbol,
                "timeframe": timeframe,
                "side": side,
                "signal_time": signal_time.isoformat(),
                "entry": entry,
                "stop_loss": stop,
                "take_profits": targets,
                "event_type": "SL",
                "target_number": None,
                "target_price": None,
                "outcome_at": stamp.isoformat(),
                "observed_price": exit_price,
            })
        if hit_indices:
            highest = max(hit_indices)
            next_status = f"TP{highest + 1}_HIT"
            # Preserve the highest previously reached TP as the final history outcome.
            outcome_at = outcome_at or stamp
            outcome_price = outcome_price or targets[highest]
            reached_target = highest + 1
        else:
            next_status = "SL_HIT"
            outcome_at = stamp
            outcome_price = stop
    else:
        new_hits = sorted(set(touched) - hit_indices)
        for index in new_hits:
            hit_indices.add(index)
            events.append({
                "setup_id": row["id"],
                "signal_key": f"{symbol}:{timeframe}:{side}:{signal_time.isoformat()}",
                "symbol": symbol,
                "timeframe": timeframe,
                "side": side,
                "signal_time": signal_time.isoformat(),
                "entry": entry,
                "stop_loss": stop,
                "take_profits": targets,
                "event_type": f"TP{index + 1}",
                "target_number": index + 1,
                "target_price": targets[index],
                "outcome_at": stamp.isoformat(),
                "observed_price": exit_price,
            })
        if hit_indices:
            highest = max(hit_indices)
            reached_target = highest + 1
            next_status = f"TP{highest + 1}_HIT"
            if new_hits:
                outcome_at = stamp
                outcome_price = targets[highest]

    return {
        "status": next_status,
        "entered_at": entered_at,
        "reached_target": reached_target,
        "targets_hit": sorted(hit_indices),
        "outcome_at": outcome_at,
        "outcome_price": outcome_price,
        "last_quote_at": stamp,
        "events": events,
    }


def refresh_setup_outcomes_from_quote(
    symbol: str,
    quote: dict[str, Any],
    previous_quote: dict[str, Any] | None = None,
) -> int:
    """Advance V1 setup activation and TP/SL milestones on each validated fresh quote."""
    if not database_configured():
        return 0
    symbol = str(symbol or "").strip().upper()
    validated = _validated_outcome_quote(symbol, quote)
    if validated is None:
        return 0

    updated = 0
    notification_events: list[dict[str, Any]] = []
    with _get_pool().connection() as conn:
        with conn.cursor(row_factory=dict_row) as cursor:
            cursor.execute(
                """SELECT id, symbol, timeframe, side, signal_time, entry, stop_loss,
                          take_profits, provider, status, outcome_at, outcome_price,
                          entered_at, reached_target, targets_hit, last_quote_at
                   FROM goldsight_setup_history
                   WHERE UPPER(symbol)=%s
                     AND status IN ('DETECTED','ACTIVE','TP1_HIT','TP2_HIT','TP3_HIT')
                     AND NOT (status='TP3_HIT' AND jsonb_array_length(take_profits) <= 3)
                     AND NOT EXISTS (
                         SELECT 1 FROM goldsight_notifications n
                         WHERE n.event_key = 'trade-outcome:' || goldsight_setup_history.id::text || ':SL'
                     )
                   ORDER BY signal_time
                   FOR UPDATE""",
                (symbol,),
            )
            rows = cursor.fetchall()

        for row in rows:
            transition = _evaluate_setup_quote_row(row, validated, previous_quote)
            if transition is None:
                continue
            try:
                raw_hits = row.get("targets_hit") or []
                if isinstance(raw_hits, str):
                    raw_hits = json.loads(raw_hits)
                existing_hits = sorted(int(value) for value in raw_hits)
            except (TypeError, ValueError, json.JSONDecodeError):
                existing_hits = []
            state_changed = (
                transition["status"] != row.get("status")
                or transition["entered_at"] != row.get("entered_at")
                or transition["reached_target"] != row.get("reached_target")
                or transition["targets_hit"] != existing_hits
                or transition["outcome_at"] != row.get("outcome_at")
                or transition["outcome_price"] != row.get("outcome_price")
            )
            if not state_changed and not transition["events"]:
                continue
            conn.execute(
                """UPDATE goldsight_setup_history
                   SET status=%s, outcome_at=%s, outcome_price=%s,
                       entered_at=COALESCE(entered_at,%s), reached_target=%s,
                       targets_hit=%s::jsonb, last_quote_at=%s
                   WHERE id=%s
                     AND status IN ('DETECTED','ACTIVE','TP1_HIT','TP2_HIT','TP3_HIT')""",
                (
                    transition["status"],
                    transition["outcome_at"],
                    transition["outcome_price"],
                    transition["entered_at"],
                    transition["reached_target"],
                    json.dumps(transition["targets_hit"]),
                    transition["last_quote_at"],
                    row["id"],
                ),
            )
            updated += 1
            for event in transition["events"]:
                from app.push_notifications import queue_trade_outcome_notification
                queue_trade_outcome_notification(conn, event)
                notification_events.append(event)
        conn.commit()

    if notification_events:
        from app.push_notifications import send_trade_outcome_notification
        for event in notification_events:
            try:
                send_trade_outcome_notification(event)
            except Exception:
                import logging
                logging.getLogger(__name__).exception(
                    "Could not deliver live-quote %s notification for setup %s",
                    event.get("event_type"), event.get("setup_id"),
                )
    return updated


def refresh_setup_outcomes(symbol: str, timeframe: str, market_data: dict[str, Any]) -> int:
    """Track entry, TP progression, and final SL/TP outcome from completed candles.

    If SL and a target are touched in one candle, target-touch priority is used
    for history display because the requested convention is to record TP hits.
    A target reached before entry voids the missed setup.
    """
    if not database_configured() or market_data.get("status") != "LIVE":
        return 0
    candles = market_data.get("candles") or []
    seconds = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400}.get(timeframe)
    if not candles or not seconds:
        return 0
    now_ts = datetime.now(timezone.utc).timestamp()
    bars = sorted((bar for bar in candles if bar.get("closed") is not False
                   and int(bar.get("time", 0)) + seconds <= now_ts),
                  key=lambda bar: int(bar.get("time", 0)))
    updated = 0
    outcome_events: list[dict[str, Any]] = []
    with _get_pool().connection() as conn:
        # Keep dict rows scoped to this cursor. Mutating conn.row_factory on a
        # pooled connection would leak into the next borrower of that session.
        with conn.cursor(row_factory=dict_row) as cursor:
            cursor.execute(
                """SELECT id, side, signal_time, entry, stop_loss, take_profits,
                          status, entered_at, reached_target, targets_hit, outcome_at, outcome_price
                   FROM goldsight_setup_history
                   WHERE symbol=%s AND timeframe=%s AND status IN ('DETECTED','ACTIVE','TP1_HIT','TP2_HIT','TP3_HIT')
                   ORDER BY signal_time
                    FOR UPDATE""", (symbol, timeframe)
            )
            rows = cursor.fetchall()
        for row in rows:
            side = row["side"]
            entry, stop = float(row["entry"]), float(row["stop_loss"])
            targets = [float(v) for v in (row["take_profits"] or [])]
            entered_at = row["entered_at"]
            hit_indices = set(int(v) for v in (row.get("targets_hit") or []))
            reached_target = row.get("reached_target")
            final_status = final_price = final_stamp = None
            # A TP progress status already persisted its target timestamp and
            # price. Seed these values when re-evaluating later candles so a
            # subsequent SL does not overwrite the outcome time with the stop
            # candle (the TP remains the recorded highest target outcome).
            highest_tp_stamp = (
                row.get("outcome_at")
                if row["status"] in {"TP1_HIT", "TP2_HIT", "TP3_HIT"}
                else None
            )
            for bar in bars:
                stamp = datetime.fromtimestamp(int(bar["time"]), timezone.utc)
                if stamp <= row["signal_time"] or (entered_at is not None and stamp <= entered_at):
                    continue
                high, low = float(bar["high"]), float(bar["low"])
                if entered_at is None:
                    if not (low <= entry <= high):
                        stop_before_entry = low <= stop if side == "BUY" else high >= stop
                        if stop_before_entry:
                            final_status, final_price, final_stamp = "VOID", stop, stamp
                            break
                        if _target_reached_before_entry(side, low, high, entry, targets):
                            touched_before_entry = [
                                target for target in targets
                                if (high >= target if side == "BUY" else low <= target)
                            ]
                            missed_target = (
                                max(touched_before_entry) if side == "BUY"
                                else min(touched_before_entry)
                            )
                            final_status, final_price, final_stamp = "VOID", missed_target, stamp
                            break
                        continue
                    entered_at = stamp
                candle_status, candle_price, touched = _same_candle_outcome(side, low, high, stop, targets)
                new_events = _new_outcome_events(hit_indices, touched, candle_status == "SL_HIT")
                for event_kind, target_number in new_events:
                    outcome_events.append({
                        "setup_id": row["id"],
                        "signal_key": f"{symbol}:{timeframe}:{side}:{row['signal_time'].isoformat()}",
                        "symbol": symbol,
                        "timeframe": timeframe,
                        "side": side,
                        "signal_time": row["signal_time"].isoformat(),
                        "entry": entry,
                        "stop_loss": stop,
                        "take_profits": targets,
                        "event_type": f"TP{target_number}" if event_kind == "TP" else "SL",
                        "target_number": target_number,
                        "target_price": targets[target_number - 1] if target_number is not None and target_number <= len(targets) else None,
                        "outcome_at": stamp.isoformat(),
                    })
                if touched:
                    previous_highest = max(hit_indices) if hit_indices else -1
                    hit_indices.update(touched)
                    reached_target = max(hit_indices) + 1
                    if max(hit_indices) > previous_highest:
                        highest_tp_stamp = stamp
                if candle_status:
                    # TP1–TP3 are progress states for four-target setups: continue
                    # through later completed candles so the recorded outcome can
                    # advance through TP4. A stop or final target ends progression.
                    if candle_status == "SL_HIT" or (targets and reached_target >= len(targets)):
                        final_status, final_price, final_stamp = _preserve_tp_outcome_after_stop(
                            candle_status, candle_price, stamp, hit_indices, targets, highest_tp_stamp
                        )
                        break
                    final_status, final_price, final_stamp = candle_status, candle_price, stamp
            activation_event = _setup_activation_notification_event(row, symbol, timeframe, entered_at)
            if activation_event is not None:
                outcome_events.append(activation_event)

            targets_json = json.dumps(sorted(hit_indices))
            if final_status:
                conn.execute(
                    """UPDATE goldsight_setup_history
                       SET status=%s, outcome_at=%s, outcome_price=%s,
                           entered_at=COALESCE(entered_at,%s), reached_target=%s,
                           targets_hit=%s::jsonb
                       WHERE id=%s AND status IN ('DETECTED','ACTIVE','TP1_HIT','TP2_HIT','TP3_HIT')""",
                    (final_status, final_stamp, final_price, entered_at, reached_target, targets_json, row["id"]),
                )
                updated += 1
            elif entered_at is not None or hit_indices:
                if row["status"] in {"TP1_HIT", "TP2_HIT", "TP3_HIT"}:
                    # If this refresh lacks enough candle history to re-evaluate,
                    # retain the last known TP progress rather than reverting it.
                    conn.execute(
                        """UPDATE goldsight_setup_history
                           SET entered_at=COALESCE(entered_at,%s),
                               reached_target=%s, targets_hit=%s::jsonb
                           WHERE id=%s AND status IN ('TP1_HIT','TP2_HIT','TP3_HIT')""",
                        (entered_at, reached_target, targets_json, row["id"]),
                    )
                else:
                    conn.execute(
                        """UPDATE goldsight_setup_history
                           SET status='ACTIVE', entered_at=COALESCE(entered_at,%s),
                               reached_target=%s, targets_hit=%s::jsonb
                           WHERE id=%s AND status IN ('DETECTED','ACTIVE')""",
                        (entered_at, reached_target, targets_json, row["id"]),
                    )
                updated += 1
        if outcome_events:
            # If entry and a target/stop are touched in the same candle, notify
            # activation first; TP/SL milestones remain separate follow-up events.
            outcome_events.sort(key=lambda event: 0 if event.get("event_type") == "ACTIVE" else 1)
            from app.push_notifications import queue_trade_outcome_notification
            for event in outcome_events:
                queue_trade_outcome_notification(conn, event)
        conn.commit()
    if outcome_events:
        try:
            from app.push_notifications import send_trade_outcome_notification
            for event in outcome_events:
                try:
                    send_trade_outcome_notification(event)
                except Exception:
                    import logging
                    logging.getLogger(__name__).exception(
                        "Could not deliver %s notification for setup %s",
                        event.get("event_type"), event.get("setup_id"),
                    )
        except Exception:
            import logging
            logging.getLogger(__name__).exception("Trade-outcome notification delivery is unavailable.")
    return updated

def import_local_setups(items: list[dict[str, Any]]) -> dict[str, int]:
    """Safely merge a user's legacy device-local setup snapshot into shared history.

    Records are keyed with the same symbol/timeframe/side/signal-candle key used by
    the live recorder. Re-importing a snapshot is idempotent and can advance stored
    TP progress/outcomes without downgrading a more advanced server record.
    """
    if not database_configured():
        raise RuntimeError("Persistent setup history is not configured.")

    allowed_timeframes = {"5m", "15m", "30m", "1h", "4h"}
    allowed_statuses = {"DETECTED", "ACTIVE", "VOID", "SL_HIT", "TP1_HIT", "TP2_HIT", "TP3_HIT", "TP4_HIT"}

    def parse_stamp(value: Any) -> datetime | None:
        if not isinstance(value, str) or not value.strip():
            return None
        try:
            stamp = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return stamp.astimezone(timezone.utc)

    def finite_number(value: Any) -> float | None:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None

    saved = 0
    skipped = 0
    with psycopg.connect(_database_url(), connect_timeout=8) as conn:
        for item in items:
            if not isinstance(item, dict):
                skipped += 1
                continue
            symbol = str(item.get("symbol") or "").strip().upper()
            timeframe = str(item.get("timeframe") or item.get("tf") or "").strip().lower()
            side = str(item.get("side") or "").strip().upper()
            signal_time = parse_stamp(item.get("signal_time") or item.get("candleTime") or item.get("time"))
            detected_at = parse_stamp(item.get("detected_at") or item.get("time")) or signal_time
            entry = finite_number(item.get("entry"))
            stop_loss = finite_number(item.get("stop_loss"))
            targets_raw = item.get("take_profits")
            targets = [finite_number(value) for value in targets_raw] if isinstance(targets_raw, list) else []
            if (
                not symbol or len(symbol) > 12 or not symbol.isalnum()
                or timeframe not in allowed_timeframes or side not in {"BUY", "SELL"}
                or signal_time is None or detected_at is None
                or entry is None or stop_loss is None
                or not targets or any(value is None for value in targets)
            ):
                skipped += 1
                continue

            targets = [float(value) for value in targets if value is not None][:4]
            if not targets:
                skipped += 1
                continue
            status = str(item.get("status") or "DETECTED").strip().upper()
            if status not in allowed_statuses:
                status = "DETECTED"
            rr_raw = item.get("rr")
            rr_values = [finite_number(value) for value in rr_raw] if isinstance(rr_raw, list) else None
            rr_json = json.dumps([value for value in rr_values if value is not None]) if rr_values is not None else None
            reasons = item.get("reasons") if isinstance(item.get("reasons"), list) else []
            reasons = [str(value)[:500] for value in reasons[:30]]
            targets_hit_raw = item.get("targets_hit", item.get("targetsHit", []))
            targets_hit = sorted({
                int(value) for value in targets_hit_raw
                if isinstance(value, (int, float)) and math.isfinite(float(value))
                and int(value) in {0, 1, 2, 3}
            }) if isinstance(targets_hit_raw, list) else []
            reached_target_raw = item.get("reached_target", item.get("reachedTarget"))
            try:
                reached_target = int(reached_target_raw) if reached_target_raw is not None else None
            except (TypeError, ValueError):
                reached_target = None
            if reached_target not in {1, 2, 3, 4}:
                reached_target = None
            confidence_raw = item.get("confidence")
            try:
                confidence = int(confidence_raw) if confidence_raw is not None else None
            except (TypeError, ValueError):
                confidence = None
            outcome_at = parse_stamp(item.get("outcome_at") or item.get("outcomeAt"))
            entered_at = parse_stamp(item.get("entered_at") or item.get("enteredAt"))
            outcome_price = finite_number(item.get("outcome_price", item.get("outcomePrice")))
            signal_key = f"{symbol}:{timeframe}:{side}:{signal_time.isoformat()}"

            result = conn.execute("""
                INSERT INTO goldsight_setup_history (
                    signal_key, symbol, timeframe, side, signal_time, detected_at,
                    entry, stop_loss, take_profits, rr, confidence, trend, reasons,
                    invalidation, provider, status, trade_type, entry_style,
                    outcome_at, outcome_price, entered_at, reached_target, targets_hit
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb,
                    %s, %s, %s::jsonb, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s::jsonb
                )
                ON CONFLICT (signal_key) DO UPDATE SET
                    status = CASE
                        WHEN EXCLUDED.reached_target > COALESCE(goldsight_setup_history.reached_target, 0)
                            THEN EXCLUDED.status
                        WHEN goldsight_setup_history.status IN ('DETECTED', 'ACTIVE')
                             AND EXCLUDED.status NOT IN ('DETECTED', 'ACTIVE')
                            THEN EXCLUDED.status
                        ELSE goldsight_setup_history.status
                    END,
                    outcome_at = CASE
                        WHEN EXCLUDED.outcome_at IS NOT NULL AND (
                            goldsight_setup_history.outcome_at IS NULL OR
                            COALESCE(EXCLUDED.reached_target, 0) >
                                COALESCE(goldsight_setup_history.reached_target, 0)
                        ) THEN EXCLUDED.outcome_at
                        ELSE goldsight_setup_history.outcome_at
                    END,
                    outcome_price = CASE
                        WHEN EXCLUDED.outcome_at IS NOT NULL AND (
                            goldsight_setup_history.outcome_at IS NULL OR
                            COALESCE(EXCLUDED.reached_target, 0) >
                                COALESCE(goldsight_setup_history.reached_target, 0)
                        ) THEN EXCLUDED.outcome_price
                        ELSE goldsight_setup_history.outcome_price
                    END,
                    entered_at = COALESCE(goldsight_setup_history.entered_at, EXCLUDED.entered_at),
                    reached_target = CASE
                        WHEN EXCLUDED.reached_target IS NULL THEN goldsight_setup_history.reached_target
                        ELSE GREATEST(COALESCE(goldsight_setup_history.reached_target, 0), EXCLUDED.reached_target)
                    END,
                    targets_hit = (
                        SELECT COALESCE(jsonb_agg(target_index ORDER BY target_index), '[]'::jsonb)
                        FROM (
                            SELECT DISTINCT value::integer AS target_index
                            FROM jsonb_array_elements_text(
                                COALESCE(goldsight_setup_history.targets_hit, '[]'::jsonb) || EXCLUDED.targets_hit
                            ) AS target_values(value)
                        ) AS merged_targets
                    )
                RETURNING id
            """, (
                signal_key, symbol, timeframe, side, signal_time, detected_at,
                entry, stop_loss, json.dumps(targets), rr_json, confidence,
                str(item.get("trend") or "")[:80] or None, json.dumps(reasons),
                str(item.get("invalidation") or "")[:1000] or None,
                str(item.get("provider") or "")[:120] or None, status,
                str(item.get("trade_type") or "TECHNICAL TRADE")[:80],
                str(item.get("entry_style") or "STANDARD")[:40],
                outcome_at, outcome_price, entered_at, reached_target,
                json.dumps(targets_hit),
            ))
            if result.fetchone() is not None:
                saved += 1
        conn.commit()
    return {"received": len(items), "saved_or_updated": saved, "skipped": skipped}


def list_setups(limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
    if not database_configured():
        return []
    with _get_pool().connection() as conn:
        # Scope mapping rows to this cursor; preserve the pooled session default.
        with conn.cursor(row_factory=dict_row) as cursor:
            cursor.execute("""
                SELECT id, symbol, timeframe, side, signal_time, detected_at, entry,
                       stop_loss, take_profits, rr, confidence, trend, reasons,
                       invalidation, provider, status, trade_type, entry_style, news_context, outcome_at, outcome_price, entered_at, reached_target, targets_hit
                FROM goldsight_setup_history
                ORDER BY detected_at DESC
                LIMIT %s OFFSET %s
            """, (max(1, min(limit, 200)), max(0, offset)))
            rows = cursor.fetchall()
    for row in rows:
        row["signal_time"] = row["signal_time"].isoformat()
        row["detected_at"] = row["detected_at"].isoformat()
        for field in ("outcome_at", "entered_at"):
            if row.get(field):
                row[field] = row[field].isoformat()
    return rows
