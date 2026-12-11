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

SUPPORTED_SETUP_TIMEFRAMES = frozenset({
    "1m", "5m", "15m", "30m", "45m", "1h", "2h", "4h", "1d", "1w", "1M",
})

MAX_ACTIVE_SETUPS_PER_SYMBOL = 3
ACTIVE_SETUP_STATUSES = ("DETECTED", "ACTIVE", "TP1_HIT", "TP2_HIT")


def normalize_setup_timeframe(value: Any) -> str:
    """Normalize timeframe identifiers without collapsing monthly 1M into 1m."""
    raw = str(value or "").strip()
    return "1M" if raw == "1M" else raw.lower()


def provider_family(value: Any) -> str | None:
    """Return a stable provider identity, ignoring REST/tick/host display suffixes."""
    raw = str(value or "").strip().lower()
    if not raw:
        return None
    for family in ("exness", "binance", "oanda", "biquote", "siftingio"):
        if family in raw:
            return family
    if "metatrader" in raw or raw == "mt5" or raw.startswith("mt5 "):
        return "mt5"
    return raw


def same_provider_source(expected: Any, observed: Any) -> bool:
    """Only advance an outcome with the same identifiable market-data source."""
    expected_family = provider_family(expected)
    observed_family = provider_family(observed)
    return bool(expected_family and observed_family and expected_family == observed_family)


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
        conn.execute("ALTER TABLE goldsight_setup_history ADD COLUMN IF NOT EXISTS demo_execution_status TEXT NOT NULL DEFAULT 'NOT_EVALUATED'")
        conn.execute("ALTER TABLE goldsight_setup_history ADD COLUMN IF NOT EXISTS demo_execution_reason TEXT")
        conn.execute("ALTER TABLE goldsight_setup_history ADD COLUMN IF NOT EXISTS demo_execution_updated_at TIMESTAMPTZ")

        # Older candle-based monitoring could activate and stop/target a setup
        # inside the same OHLC candle. OHLC cannot prove whether that extreme
        # happened before or after entry, so reopen those ambiguous outcomes;
        # subsequent completed candles will resolve them without deleting history.
        conn.execute("""
            UPDATE goldsight_setup_history
            SET status='ACTIVE', outcome_at=NULL, outcome_price=NULL,
                reached_target=NULL, targets_hit='[]'::jsonb
            WHERE status IN ('SL_HIT','TP1_HIT','TP2_HIT','TP3_HIT','TP4_HIT')
              AND entered_at IS NOT NULL AND outcome_at=entered_at
        """)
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
        conn.execute("ALTER TABLE goldsight_notifications ADD COLUMN IF NOT EXISTS remote_delivery_disabled_at TIMESTAMPTZ")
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


def active_setup_count(symbol: str) -> int:
    """Count unresolved setups for one instrument; TP3 and SL release a slot."""
    if not database_configured():
        return 0
    try:
        with _get_pool().connection() as conn:
            row = conn.execute(
                """SELECT COUNT(*) FROM goldsight_setup_history
                   WHERE UPPER(symbol)=UPPER(%s) AND status = ANY(%s)""",
                (symbol, list(ACTIVE_SETUP_STATUSES)),
            ).fetchone()
        return max(0, int(row[0] if row else 0))
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning(
            "Active setup capacity could not be verified for %s: %s",
            symbol, type(exc).__name__,
        )
        # Fail closed: do not advertise a new setup when its per-symbol slot
        # count cannot be checked against the persistent history.
        return MAX_ACTIVE_SETUPS_PER_SYMBOL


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
    setup_sent_event = None
    with _get_pool().connection() as conn:
        # Serialize admissions by instrument. Parallel timeframe scans for the
        # same symbol must observe one shared three-slot capacity.
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (symbol.upper(),))
        existing = conn.execute(
            "SELECT 1 FROM goldsight_setup_history WHERE signal_key=%s LIMIT 1",
            (key,),
        ).fetchone()
        if existing is not None:
            conn.commit()
            return False
        active_row = conn.execute(
            """SELECT COUNT(*) FROM goldsight_setup_history
               WHERE UPPER(symbol)=UPPER(%s) AND status = ANY(%s)""",
            (symbol, list(ACTIVE_SETUP_STATUSES)),
        ).fetchone()
        active_count = int(active_row[0] if active_row else 0)
        capacity_blocked = active_count >= MAX_ACTIVE_SETUPS_PER_SYMBOL
        if capacity_blocked:
            # Preserve every valid scanner signal for diagnostics, but do not
            # count a capacity-blocked observation as an active setup.
            import logging
            logging.getLogger(__name__).info(
                "Setup archived as capacity-blocked: symbol=%s active=%s limit=%s",
                symbol, active_count, MAX_ACTIVE_SETUPS_PER_SYMBOL,
            )

        detected_at = datetime.now(timezone.utc)
        # signal_key uniquely identifies symbol + timeframe + side + completed
        # signal candle. This blocks duplicate notifications for the same setup.
        result = conn.execute("""
            INSERT INTO goldsight_setup_history (
                signal_key, symbol, timeframe, side, signal_time, detected_at,
                entry, stop_loss, take_profits, rr, confidence, trend, reasons,
                invalidation, provider, trade_type, news_context, entry_style, status
            ) VALUES (
                %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s,
                %s::jsonb, %s, %s, %s, %s::jsonb, %s, %s
            )
            ON CONFLICT (signal_key) DO NOTHING
            RETURNING id
        """, (
            key, symbol, timeframe, side, parsed_signal_time, detected_at,
            float(entry), float(stop_loss), json.dumps(take_profits),
            json.dumps(signal.get("rr")) if signal.get("rr") is not None else None,
            signal.get("confidence"), signal.get("trend"),
            json.dumps(signal.get("reasons") or []), signal.get("invalidation"),
            market_data.get("provider"),
            signal.get("trade_type", "TECHNICAL TRADE"),
            json.dumps(signal.get("news_context")) if signal.get("news_context") is not None else None,
            signal.get("entry_style", "STANDARD"),
            "CAPACITY_BLOCKED" if capacity_blocked else "DETECTED",
        ))
        inserted_row = result.fetchone()
        inserted = inserted_row is not None
        if inserted and not capacity_blocked:
            setup_id = (
                inserted_row.get("id")
                if isinstance(inserted_row, dict)
                else inserted_row[0]
            )
            setup_sent_event = {
                "setup_id": setup_id,
                "signal_key": key,
                "symbol": symbol,
                "timeframe": timeframe,
                "side": side,
                "signal_time": parsed_signal_time.isoformat(),
                "entry": float(entry),
                "stop_loss": float(stop_loss),
                "target_price": float(entry),
                "observed_price": float(entry),
                "event_type": "SETUP_SENT",
                "outcome_at": detected_at.isoformat(),
            }
            from app.push_notifications import queue_trade_outcome_notification
            queue_trade_outcome_notification(conn, setup_sent_event)
        conn.commit()

    # The event is already durable in the same transaction as Setup History.
    # Deliver after commit so push-provider latency never holds the DB lock.
    if setup_sent_event is not None:
        try:
            from app.push_notifications import send_trade_outcome_notification
            send_trade_outcome_notification(setup_sent_event)
        except Exception as exc:
            import logging
            logging.getLogger(__name__).warning(
                "Setup-sent notification delivery deferred for %s: %s",
                key, type(exc).__name__,
            )
    return inserted




def update_setup_demo_execution_by_id(setup_id: int, status: str, reason: str | None = None) -> bool:
    """Persist demo execution disposition against the original generated setup."""
    allowed = {
        "NOT_EVALUATED", "MANUAL_APPROVAL_REQUIRED", "QUEUED", "OPENED",
        "ALREADY_EXECUTED", "REJECTED", "EXPIRED", "WAITING_FOR_CAPACITY",
        "WAITING_FOR_SYMBOL", "TRIGGERED", "ALREADY_QUEUED", "SETUP_NOT_PERSISTED", "ERROR",
        "DISABLED", "SKIPPED",
    }
    normalized = str(status or "ERROR").strip().upper()[:40]
    if normalized not in allowed or not database_configured():
        return False
    with _get_pool().connection() as conn:
        result = conn.execute(
            """UPDATE goldsight_setup_history
               SET demo_execution_status=%s, demo_execution_reason=%s,
                   demo_execution_updated_at=%s
               WHERE id=%s
                 AND COALESCE(demo_execution_status, '') NOT IN ('OPENED', 'ALREADY_EXECUTED')
               RETURNING id""",
            (normalized, str(reason or "")[:500] or None, datetime.now(timezone.utc), int(setup_id)),
        )
        updated = result.fetchone() is not None
        conn.commit()
    return updated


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


def _quote_crosses_level(previous_price: float | None, current_price: float, level: float, side: str, kind: str) -> bool:
    """Detect a directional level crossing from consecutive validated quotes."""
    if previous_price is None or previous_price == current_price:
        return False
    if kind == "ENTRY":
        return previous_price > level >= current_price if side == "BUY" else previous_price < level <= current_price
    if kind == "TP":
        return previous_price < level <= current_price if side == "BUY" else previous_price > level >= current_price
    if kind == "SL":
        return previous_price > level >= current_price if side == "BUY" else previous_price < level <= current_price
    return False


def refresh_setup_outcomes_from_quote(
    symbol: str,
    quote: dict[str, Any],
    previous_price: float | None = None,
) -> int:
    """Advance open setup outcomes from each independently validated live quote.

    This is a fast path for entry/TP/SL detection. Completed-candle history remains
    the recovery path after restarts or missed provider updates.
    """
    if not database_configured() or quote.get("status") != "LIVE":
        return 0
    try:
        current_price = float(quote.get("price"))
    except (TypeError, ValueError, OverflowError):
        return 0
    if not math.isfinite(current_price) or current_price <= 0:
        return 0

    quote_stamp = quote.get("updated_at")
    try:
        outcome_at = datetime.fromisoformat(str(quote_stamp).replace("Z", "+00:00"))
        if outcome_at.tzinfo is None or outcome_at.utcoffset() is None:
            return 0
        outcome_at = outcome_at.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return 0

    updated = 0
    outcome_events: list[dict[str, Any]] = []
    with _get_pool().connection() as conn:
        with conn.cursor(row_factory=dict_row) as cursor:
            cursor.execute(
                """SELECT id, timeframe, side, signal_time, entry, stop_loss, take_profits,
                          status, entered_at, reached_target, targets_hit, outcome_at, provider
                   FROM goldsight_setup_history
                   WHERE symbol=%s AND status IN ('DETECTED','ACTIVE','TP1_HIT','TP2_HIT','TP3_HIT')
                     AND NOT EXISTS (
                         SELECT 1 FROM goldsight_notifications n
                         WHERE n.event_key = 'trade-outcome:' || goldsight_setup_history.id::text || ':SL'
                     )
                   ORDER BY signal_time""",
                (symbol,),
            )
            rows = cursor.fetchall()

        for row in rows:
            if not same_provider_source(row.get("provider"), quote.get("provider")):
                continue
            side = str(row["side"]).upper()
            timeframe = str(row["timeframe"])
            entry = float(row["entry"])
            stop = float(row["stop_loss"])
            targets = [float(value) for value in (row.get("take_profits") or [])]
            hit_indices = set(int(value) for value in (row.get("targets_hit") or []))
            entered_at = row.get("entered_at")
            if outcome_at <= row["signal_time"]:
                continue

            if entered_at is None:
                if not _quote_crosses_level(previous_price, current_price, entry, side, "ENTRY"):
                    continue
                entered_at = outcome_at
                conn.execute(
                    """UPDATE goldsight_setup_history
                       SET status='ACTIVE', entered_at=%s
                       WHERE id=%s AND status='DETECTED' AND entered_at IS NULL""",
                    (entered_at, row["id"]),
                )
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
                    "event_type": "TRIGGERED",
                    "target_price": entry,
                    "outcome_at": outcome_at.isoformat(),
                })
                updated += 1
                # The trigger notification is separate from the saved/detected
                # setup and from later TP/SL milestone notifications.
                continue

            touched = [
                index for index, target in enumerate(targets)
                if index not in hit_indices and _quote_crosses_level(
                    previous_price, current_price, target, side, "TP"
                )
            ]
            stop_hit = _quote_crosses_level(previous_price, current_price, stop, side, "SL")
            new_events = _new_outcome_events(hit_indices, touched, stop_hit)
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
                    "target_price": targets[target_number - 1] if target_number else None,
                    "outcome_at": outcome_at.isoformat(),
                })

            if touched:
                hit_indices.update(touched)
            if not new_events:
                continue

            reached_target = max(hit_indices) + 1 if hit_indices else row.get("reached_target")
            final_status = None
            final_price = None
            if stop_hit:
                if hit_indices:
                    highest = max(hit_indices)
                    final_status = f"TP{highest + 1}_HIT"
                    final_price = targets[highest]
                else:
                    final_status = "SL_HIT"
                    final_price = stop
            elif targets and len(hit_indices) == len(targets):
                final_status = f"TP{max(hit_indices) + 1}_HIT"
                final_price = targets[max(hit_indices)]
            elif hit_indices:
                final_status = f"TP{max(hit_indices) + 1}_HIT"

            if final_status in {"SL_HIT"} or (targets and len(hit_indices) == len(targets)):
                conn.execute(
                    """UPDATE goldsight_setup_history
                       SET status=%s, outcome_at=%s, outcome_price=%s,
                           reached_target=%s, targets_hit=%s::jsonb
                       WHERE id=%s AND status IN ('ACTIVE','TP1_HIT','TP2_HIT','TP3_HIT')""",
                    (final_status, outcome_at, final_price, reached_target, json.dumps(sorted(hit_indices)), row["id"]),
                )
            else:
                conn.execute(
                    """UPDATE goldsight_setup_history
                       SET status=%s, outcome_at=%s, outcome_price=%s,
                           reached_target=%s, targets_hit=%s::jsonb
                       WHERE id=%s AND status IN ('ACTIVE','TP1_HIT','TP2_HIT','TP3_HIT')""",
                    (final_status, outcome_at, final_price, reached_target, json.dumps(sorted(hit_indices)), row["id"]),
                )
            updated += 1

        if outcome_events:
            from app.push_notifications import queue_trade_outcome_notification
            for event in outcome_events:
                queue_trade_outcome_notification(conn, event)
        conn.commit()

    if outcome_events:
        from app.push_notifications import send_trade_outcome_notification
        for event in outcome_events:
            try:
                send_trade_outcome_notification(event)
            except Exception:
                import logging
                logging.getLogger(__name__).exception(
                    "Live quote outcome notification failed for setup %s", event.get("setup_id")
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
    # Use the canonical timeframe calendar so every scanner timeframe is
    # evaluated consistently. Monthly candles need calendar-month boundaries,
    # not a fixed 30-day approximation.
    from app.market import TIMEFRAME_SECONDS, candle_close_timestamp
    seconds = TIMEFRAME_SECONDS.get(timeframe)
    if not candles or seconds is None:
        return 0
    now_ts = datetime.now(timezone.utc).timestamp()
    bars = sorted((
        bar for bar in candles
        if bar.get("closed") is not False
        and candle_close_timestamp(int(bar.get("time", 0)), timeframe) <= now_ts
    ), key=lambda bar: int(bar.get("time", 0)))
    updated = 0
    outcome_events: list[dict[str, Any]] = []
    with _get_pool().connection() as conn:
        # Keep dict rows scoped to this cursor. Mutating conn.row_factory on a
        # pooled connection would leak into the next borrower of that session.
        with conn.cursor(row_factory=dict_row) as cursor:
            cursor.execute(
                """SELECT id, side, signal_time, entry, stop_loss, take_profits,
                          status, entered_at, reached_target, targets_hit, outcome_at, outcome_price, provider
                   FROM goldsight_setup_history
                   WHERE symbol=%s AND timeframe=%s AND status IN ('DETECTED','ACTIVE','TP1_HIT','TP2_HIT','TP3_HIT')
                   ORDER BY signal_time""", (symbol, timeframe)
            )
            rows = cursor.fetchall()
        for row in rows:
            if not same_provider_source(row.get("provider"), market_data.get("provider")):
                continue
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
                    if row["status"] == "DETECTED":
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
                            "event_type": "TRIGGERED",
                            "target_price": entry,
                            "outcome_at": stamp.isoformat(),
                        })
                    # This OHLC bar may contain extremes that occurred before
                    # entry was reached. Do not infer TP/SL from the activation bar.
                    continue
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

    allowed_timeframes = SUPPORTED_SETUP_TIMEFRAMES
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
            timeframe = normalize_setup_timeframe(item.get("timeframe") or item.get("tf"))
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
                       invalidation, provider, status, trade_type, entry_style, news_context, outcome_at, outcome_price, entered_at, reached_target, targets_hit,
                       demo_execution_status, demo_execution_reason, demo_execution_updated_at
                FROM goldsight_setup_history
                ORDER BY detected_at DESC
                LIMIT %s OFFSET %s
            """, (max(1, min(limit, 200)), max(0, offset)))
            rows = cursor.fetchall()
    for row in rows:
        row["signal_time"] = row["signal_time"].isoformat()
        row["detected_at"] = row["detected_at"].isoformat()
        for field in ("outcome_at", "entered_at", "demo_execution_updated_at"):
            if row.get(field):
                row[field] = row[field].isoformat()
    return rows
