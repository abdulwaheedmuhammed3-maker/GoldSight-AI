"""Web Push delivery for fresh GoldSight setup alerts.

Configure VAPID_PUBLIC_KEY, VAPID_PRIVATE_KEY and VAPID_CLAIMS_EMAIL.
Subscriptions and notification history are stored in PostgreSQL.
"""
from __future__ import annotations

import json
import math
import os
import base64
from urllib.parse import quote
from datetime import datetime, timezone, timedelta
from typing import Any

import psycopg
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from psycopg.rows import dict_row
from app.setup_history import _database_url, database_configured


def _remote_trade_outcome_push_enabled() -> bool:
    """Require explicit opt-in for server-sent trade alerts.

    V1 and V2 are local-first: each installation evaluates its own trade ledger
    and raises TP/SL notifications on that device. Workspace-wide FCM/Web Push
    can alert phones that do not hold the corresponding local position, so it
    remains disabled unless an operator deliberately enables legacy remote
    trade-outcome delivery.
    """
    return os.getenv("TRADESIGHT_ENABLE_REMOTE_TRADE_OUTCOME_PUSH", "").strip().lower() in {
        "1", "true", "yes", "on",
    }


def public_key() -> str | None:
    return os.getenv("VAPID_PUBLIC_KEY") or None


def _load_vapid_key():
    """Load PEM or base64url raw/DER VAPID private keys from environment."""
    from py_vapid import Vapid
    value = os.getenv("VAPID_PRIVATE_KEY", "").strip()
    if not value:
        raise RuntimeError("VAPID_PRIVATE_KEY is empty.")
    if "-----BEGIN" in value:
        key = Vapid.from_pem(value.encode("utf-8"))
    else:
        key = Vapid.from_string(value)
    derived_public = key.public_key.public_bytes(
        encoding=Encoding.X962,
        format=PublicFormat.UncompressedPoint,
    )
    derived_public_b64 = base64.urlsafe_b64encode(derived_public).decode("ascii").rstrip("=")
    configured_public = (public_key() or "").strip().rstrip("=")
    if not configured_public or derived_public_b64 != configured_public:
        raise RuntimeError("VAPID_PUBLIC_KEY does not match VAPID_PRIVATE_KEY. Use the matching key pair.")
    return key


def service_status() -> dict[str, Any]:
    """Report configuration readiness, not guaranteed delivery to a device."""
    key = public_key()
    private_key = os.getenv("VAPID_PRIVATE_KEY", "").strip()
    email = os.getenv("VAPID_CLAIMS_EMAIL", "").strip()
    try:
        import pywebpush  # noqa: F401
        dependency_ready = True
    except ImportError:
        dependency_ready = False
    claims_address = email.removeprefix("mailto:").strip()
    claims_email_valid = bool(
        email.startswith("mailto:")
        and "@" in claims_address
        and "." in claims_address.rsplit("@", 1)[-1]
        and not any(character.isspace() for character in claims_address)
    )
    # Validate the actual EC key pair without exposing either secret. A mere
    # presence check misses a public/private mismatch that can cause
    # push-service BadJwtToken rejections.
    private_public_key_match = False
    if key and private_key and dependency_ready:
        try:
            _load_vapid_key()
            private_public_key_match = True
        except Exception:
            private_public_key_match = False

    ready = bool(
        key and private_key and claims_email_valid
        and database_configured() and dependency_ready
        and private_public_key_match
    )
    return {
        "enabled": ready,
        "public_key": key,
        "checks": {
            "public_key": bool(key),
            "private_key": bool(private_key),
            "private_public_key_match": private_public_key_match,
            "claims_email": claims_email_valid,
            "database_configured": database_configured(),
            "delivery_library": dependency_ready,
        },
        "note": "Configuration-ready and a matching key pair do not guarantee remote delivery. Send a test notification to confirm provider acceptance.",
    }


def _ensure_workspace_push_subscriptions(conn) -> None:
    """Create/upgrade the push-subscription table without losing existing devices."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS goldsight_push_subscriptions (
            endpoint TEXT PRIMARY KEY,
            subscription JSONB NOT NULL,
            created_at TIMESTAMPTZ NOT NULL,
            last_seen_at TIMESTAMPTZ NOT NULL
        )
    """)
    conn.execute("ALTER TABLE goldsight_push_subscriptions ADD COLUMN IF NOT EXISTS workspace_id TEXT")


def save_subscription(subscription: dict[str, Any], workspace_id: str | None = None) -> None:
    if not database_configured():
        raise RuntimeError("Push subscriptions require DATABASE_URL.")
    endpoint = subscription.get("endpoint")
    keys = subscription.get("keys") or {}
    if not isinstance(endpoint, str) or not endpoint.startswith("https://"):
        raise ValueError("A valid HTTPS push endpoint is required.")
    if not isinstance(keys.get("p256dh"), str) or not isinstance(keys.get("auth"), str):
        raise ValueError("Push subscription keys are missing.")
    if not workspace_id:
        raise ValueError("An authenticated workspace is required to register push notifications.")
    now = datetime.now(timezone.utc)
    with psycopg.connect(_database_url()) as conn:
        _ensure_workspace_push_subscriptions(conn)
        conn.execute("""
            INSERT INTO goldsight_push_subscriptions
                (endpoint, subscription, workspace_id, created_at, last_seen_at)
            VALUES (%s, %s::jsonb, %s, %s, %s)
            ON CONFLICT (endpoint) DO UPDATE SET
              subscription = EXCLUDED.subscription,
              workspace_id = EXCLUDED.workspace_id,
              last_seen_at = EXCLUDED.last_seen_at
        """, (endpoint, json.dumps(subscription), str(workspace_id), now, now))
        conn.commit()


def _preference_enabled(subscription: dict[str, Any], category: str) -> bool:
    """Category approvals are device-specific and default to denied."""
    preferences = subscription.get("preferences") or {}
    return isinstance(preferences, dict) and preferences.get(category) is True


def remove_subscription(endpoint: str, workspace_id: str | None = None) -> None:
    if not database_configured():
        return
    with psycopg.connect(_database_url()) as conn:
        if workspace_id:
            conn.execute(
                "DELETE FROM goldsight_push_subscriptions WHERE endpoint = %s AND workspace_id = %s",
                (endpoint, str(workspace_id)),
            )
        else:
            conn.execute("DELETE FROM goldsight_push_subscriptions WHERE endpoint = %s", (endpoint,))
        conn.commit()


def list_notifications(limit: int = 50, workspace_id: str | None = None) -> list[dict[str, Any]]:
    """List shared market/news alerts plus trade outcomes belonging to one workspace."""
    if not database_configured():
        return []
    with psycopg.connect(_database_url(), row_factory=dict_row) as conn:
        workspace_setup_ids: set[int] = set()
        workspace_signal_keys: set[str] = set()
        if workspace_id:
            conn.execute(
                "SELECT set_config('tradesight.workspace_id', %s, false)",
                (str(workspace_id),),
            )
            # Demo ledgers use FORCE RLS. These queries can only see the selected
            # workspace, so a trade outcome from another workspace is not exposed.
            for row in conn.execute(
                """SELECT setup_id,signal_key FROM goldsight_demo_trades
                   UNION ALL
                   SELECT setup_id,signal_key FROM goldsight_demo_pending_orders"""
            ).fetchall():
                if row.get("setup_id") is not None:
                    workspace_setup_ids.add(int(row["setup_id"]))
                if row.get("signal_key"):
                    workspace_signal_keys.add(str(row["signal_key"]))
        rows = conn.execute("""
            SELECT id, event_key, title, body, payload, created_at
            FROM goldsight_notifications
            WHERE COALESCE(payload->>'event_type','') <> 'ACTIVE'
              AND NOT (payload ? 'order_type')
            ORDER BY created_at DESC LIMIT %s
        """, (500 if workspace_id else max(1, min(limit, 100)),)).fetchall()
    filtered = []
    for row in rows:
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        if str(payload.get("type") or "").upper() == "TRADE_OUTCOME" and workspace_id:
            setup_id = payload.get("setup_id")
            try:
                setup_id = int(setup_id) if setup_id is not None else None
            except (TypeError, ValueError, OverflowError):
                setup_id = None
            signal_key = str(payload.get("signal_key") or "")
            if setup_id not in workspace_setup_ids and (not signal_key or signal_key not in workspace_signal_keys):
                continue
        row["created_at"] = row["created_at"].isoformat()
        filtered.append(row)
        if len(filtered) >= max(1, min(limit, 100)):
            break
    return filtered


def _format_notification_price(symbol: str, value: Any) -> str:
    """Format prices for human-readable alerts without changing stored precision."""
    if value is None:
        return "—"
    try:
        price = float(value)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(price):
        return "—"
    normalized_symbol = str(symbol or "").upper().replace("/", "").replace("_", "")
    if normalized_symbol.startswith(("XAU", "BTC")):
        decimals = 2
    elif normalized_symbol.endswith("JPY"):
        decimals = 3
    elif len(normalized_symbol) == 6 and normalized_symbol.isalpha():
        # Standard non-JPY FX pairs quote to five decimal places.
        decimals = 5
    else:
        decimals = 2
    return f"{price:,.{decimals}f}"


def is_high_quality_setup(signal: dict[str, Any]) -> bool:
    """Push only strong setups; all fresh setups remain in persisted signal history."""
    try:
        confidence = float(signal.get("confidence"))
        rr_values = signal.get("rr") or []
        first_rr = float(rr_values[0]) if isinstance(rr_values, (list, tuple)) and rr_values else float(rr_values)
    except (TypeError, ValueError, OverflowError, IndexError):
        return False
    return math.isfinite(confidence) and confidence >= 80 and math.isfinite(first_rr) and first_rr >= 1.5


def classify_order_type(side: Any, entry: Any, market_price: Any) -> str:
    """Classify BUY/SELL as LIMIT, STOP, or MARKET against the quote at signal time."""
    normalized_side = str(side or "").upper()
    try:
        entry_price = float(entry)
        quote_price = float(market_price)
    except (TypeError, ValueError):
        return f"{normalized_side} MARKET" if normalized_side in {"BUY", "SELL"} else "UNKNOWN"
    if not math.isfinite(entry_price) or not math.isfinite(quote_price):
        return f"{normalized_side} MARKET" if normalized_side in {"BUY", "SELL"} else "UNKNOWN"
    if normalized_side == "BUY":
        return "BUY LIMIT" if entry_price < quote_price else "BUY STOP" if entry_price > quote_price else "BUY MARKET"
    if normalized_side == "SELL":
        return "SELL LIMIT" if entry_price > quote_price else "SELL STOP" if entry_price < quote_price else "SELL MARKET"
    return "UNKNOWN"


def _format_setup_notification_content(
    symbol: str, order_type: str, timeframe: str,
    entry: Any, stop_loss: Any, targets: list[Any],
) -> tuple[str, str]:
    """Build compact setup notifications without displaying internal score values."""
    upper_symbol = str(symbol or "").upper().replace("/", "").replace("_", "")
    if upper_symbol.startswith("XAU"):
        instrument_label = "XAU"
    elif upper_symbol.startswith("BTC"):
        instrument_label = "BTC"
    else:
        instrument_label = str(symbol or "MARKET").upper()
    title = f"{instrument_label} · {order_type} · {timeframe}"
    body = f"Entry {_format_notification_price(symbol, entry)} · SL {_format_notification_price(symbol, stop_loss)} · " + " / ".join(
        f"TP{i+1} {_format_notification_price(symbol, value)}" for i, value in enumerate(targets)
    )
    return title, body


def queue_setup_notification(
    conn, symbol: str, timeframe: str, signal: dict[str, Any],
    order_type: str | None = None,
) -> None:
    """Atomically queue a confirmed setup alert with its history record.

    The outbox row is committed in the caller's setup-history transaction, so
    a process restart cannot leave a saved setup with no retryable notification.
    """
    side = signal.get("status")
    resolved_order_type = order_type or signal.get("order_type") or f"{str(side or 'UPDATE').upper()} MARKET"
    signal_time = signal.get("signal_time") or ""
    event_key = f"{symbol}:{timeframe}:{side}:{resolved_order_type}:{signal_time}"
    entry, sl = signal.get("entry"), signal.get("stop_loss")
    targets = signal.get("take_profits") or []
    title, body = _format_setup_notification_content(
        symbol, resolved_order_type, timeframe, entry, sl, targets,
    )
    payload = {
        "event_key": event_key, "symbol": symbol, "timeframe": timeframe,
        "side": side, "order_type": resolved_order_type,
        "entry": entry, "stop_loss": sl, "take_profits": targets,
        "confidence": signal.get("confidence"), "signal_time": signal_time,
        "setup_id": signal.get("setup_id"), "signal_key": signal.get("signal_key"),
        "reasons": signal.get("reasons") or [],
        "invalidation": signal.get("invalidation"),
    }
    conn.execute(
        """
        INSERT INTO goldsight_notifications (event_key,title,body,payload,created_at)
        VALUES (%s,%s,%s,%s::jsonb,%s)
        ON CONFLICT (event_key) DO NOTHING
        """,
        (event_key, title, body, json.dumps(payload), datetime.now(timezone.utc)),
    )


def _send_setup_notification_once(symbol: str, timeframe: str, signal: dict[str, Any], order_type: str | None = None) -> int:
    """Persist once; retry delivery until at least one subscribed device accepts the push."""
    if not database_configured():
        return 0
    signal_time = signal.get("signal_time") or ""
    side = signal.get("status")
    order_type = order_type or signal.get("order_type") or f"{str(side or 'UPDATE').upper()} MARKET"
    event_key = f"{symbol}:{timeframe}:{side}:{order_type}:{signal_time}"
    entry = signal.get("entry")
    sl = signal.get("stop_loss")
    tps = signal.get("take_profits") or []
    upper_symbol = str(symbol or "").upper().replace("/", "").replace("_", "")
    title, body = _format_setup_notification_content(
        symbol, order_type, timeframe, entry, sl, tps,
    )
    payload = {
        "event_key": event_key, "symbol": symbol, "timeframe": timeframe, "side": side, "order_type": order_type,
        "entry": entry, "stop_loss": sl, "take_profits": tps,
        "confidence": signal.get("confidence"), "signal_time": signal_time,
        "setup_id": signal.get("setup_id"), "signal_key": signal.get("signal_key"),
        "reasons": signal.get("reasons") or [], "invalidation": signal.get("invalidation"),
    }
    with psycopg.connect(_database_url(), row_factory=dict_row) as conn:
        conn.execute("""
            INSERT INTO goldsight_notifications (event_key, title, body, payload, created_at)
            VALUES (%s, %s, %s, %s::jsonb, %s)
            ON CONFLICT (event_key) DO NOTHING
        """, (event_key, title, body, json.dumps(payload), datetime.now(timezone.utc)))
        row = conn.execute(
            "SELECT push_sent_at FROM goldsight_notifications WHERE event_key = %s FOR UPDATE",
            (event_key,),
        ).fetchone()
        if not row or row["push_sent_at"] is not None:
            conn.commit()
            return 0

        # Per-instrument cooldown: allow one setup push every 20 minutes
        # for each symbol independently. Other instruments are unaffected.
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"setup-push-cooldown:{upper_symbol}",))
        latest_delivery = conn.execute(
            """
            SELECT MAX(push_sent_at) AS latest
            FROM goldsight_notifications
            WHERE push_sent_at IS NOT NULL
              AND payload->>'symbol' = %s
              AND event_key NOT LIKE 'news:'
            """,
            (symbol,),
        ).fetchone()
        latest_sent_at = latest_delivery.get("latest") if latest_delivery else None
        if latest_sent_at and latest_sent_at > datetime.now(timezone.utc) - timedelta(minutes=20):
            conn.commit()
            return 0

        subscriptions = conn.execute("SELECT endpoint, subscription FROM goldsight_push_subscriptions").fetchall()
        conn.commit()
    fcm_sent = 0
    try:
        from app.fcm_notifications import send_to_devices
        fcm_sent = send_to_devices(
            title, body,
            {"type": "SETUP", "url": f"/?setup={symbol}&tf={timeframe}", "symbol": symbol, "timeframe": timeframe, "side": str(side or ""), "order_type": order_type, "setup_id": signal.get("setup_id"), "signal_key": signal.get("signal_key")},
            preference="setups",
        )
    except Exception:
        import logging
        logging.getLogger(__name__).exception("FCM setup alert delivery failed.")
    if not subscriptions or not os.getenv("VAPID_PRIVATE_KEY") or not public_key():
        if fcm_sent:
            with psycopg.connect(_database_url()) as conn:
                conn.execute(
                    "UPDATE goldsight_notifications SET push_sent_at = %s WHERE event_key = %s AND push_sent_at IS NULL",
                    (datetime.now(timezone.utc), event_key),
                )
                conn.commit()
        return fcm_sent
    try:
        from pywebpush import webpush
    except ImportError:
        return 0
    sent = 0
    for subscription in subscriptions:
        if not _preference_enabled(subscription["subscription"], "setups"):
            continue
        try:
            encoded_signal_time = quote(signal_time, safe="")
            webpush(
                subscription_info=subscription["subscription"],
                data=json.dumps({"title": title, "body": body, "url": f"/?setup={symbol}&tf={timeframe}&signal_time={encoded_signal_time}", "setup_id": signal.get("setup_id"), "signal_key": signal.get("signal_key")}),
                vapid_private_key=_load_vapid_key(),
                vapid_claims={"sub": os.getenv("VAPID_CLAIMS_EMAIL", "mailto:admin@goldsight.local")},
                ttl=300,
            )
            sent += 1
        except Exception as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status in (404, 410):
                remove_subscription(subscription["endpoint"])
    if sent or fcm_sent:
        with psycopg.connect(_database_url()) as conn:
            conn.execute(
                "UPDATE goldsight_notifications SET push_sent_at = %s WHERE event_key = %s AND push_sent_at IS NULL",
                (datetime.now(timezone.utc), event_key),
            )
            conn.commit()
    return sent + fcm_sent


def send_setup_notification(symbol: str, timeframe: str, signal: dict[str, Any], order_type: str | None = None) -> int:
    """Serialize delivery attempts for an event across concurrent workers."""
    side = signal.get("status")
    resolved_order_type = order_type or signal.get("order_type") or f"{str(side or 'UPDATE').upper()} MARKET"
    signal_time = signal.get("signal_time") or ""
    event_key = f"{symbol}:{timeframe}:{side}:{resolved_order_type}:{signal_time}"
    if not database_configured():
        return 0

    # A session-level lock remains held while provider calls happen on their own
    # connections. A transaction-level lock would be released before delivery.
    with psycopg.connect(_database_url()) as lock_conn:
        lock_conn.execute("SELECT pg_advisory_lock(hashtext(%s))", (f"setup-push-event:{event_key}",))
        lock_conn.commit()
        try:
            return _send_setup_notification_once(symbol, timeframe, signal, resolved_order_type)
        finally:
            lock_conn.execute("SELECT pg_advisory_unlock(hashtext(%s))", (f"setup-push-event:{event_key}",))
            lock_conn.commit()


def retry_pending_setup_notifications(limit: int = 30) -> int:
    """Detection-time setup alerts are intentionally disabled; triggers use outcome events."""
    return 0



def _trade_outcome_notification_content(event: dict[str, Any]) -> tuple[str, str, str, dict[str, Any]]:
    """Build one stable entry-trigger or TP/SL notification payload."""
    symbol = str(event.get("symbol") or "").upper()
    timeframe = str(event.get("timeframe") or "")
    side = str(event.get("side") or "").upper()
    event_type = str(event.get("event_type") or "").upper()
    setup_id = event.get("setup_id")
    signal_key = str(event.get("signal_key") or "")
    identity = str(setup_id if setup_id is not None else signal_key)
    if not symbol or not timeframe or side not in {"BUY", "SELL"}:
        raise ValueError("A valid symbol, timeframe and trade side are required.")
    if event_type not in {"SETUP_SENT", "TRIGGERED", "TP1", "TP2", "TP3", "TP4", "SL"} or not identity:
        raise ValueError("A valid SETUP_SENT, TRIGGERED or TP/SL event type is required.")

    event_key = f"trade-outcome:{identity}:{event_type}"
    if event_type == "SETUP_SENT":
        price = event.get("entry")
        title = f"{symbol} · {side} SETUP SENT · {timeframe}"
        body = (
            f"{symbol} {side} setup has been saved to Setup History. "
            f"Entry {_format_notification_price(symbol, price)} · "
            f"SL {_format_notification_price(symbol, event.get('stop_loss'))}"
        )
    elif event_type == "TRIGGERED":
        price = event.get("trigger_price", event.get("entry"))
        title = f"{symbol} · {side} SETUP TRIGGERED · {timeframe}"
        body = (
            f"{symbol} {side} setup entry triggered at {_format_notification_price(symbol, price)}. "
            f"SL {_format_notification_price(symbol, event.get('stop_loss'))}"
        )
    else:
        price = event.get("target_price") if event_type.startswith("TP") else event.get("stop_loss")
        instrument_label = "XAU" if symbol.startswith("XAU") else "BTC" if symbol.startswith("BTC") else symbol
        title = f"{instrument_label} · {event_type} HIT · {side} · {timeframe}"
        body = (
            f"{symbol} {side} setup reached {event_type} at {_format_notification_price(symbol, price)}. "
            f"Entry {_format_notification_price(symbol, event.get('entry'))} · "
            f"SL {_format_notification_price(symbol, event.get('stop_loss'))}"
        )

    payload = {
        **event,
        "event_key": event_key,
        "type": "TRADE_OUTCOME",
        "title": title,
        "body": body,
        "target_price": price if event_type in {"SETUP_SENT", "TRIGGERED"} or event_type.startswith("TP") else None,
    }
    return event_key, title, body, payload



def queue_trade_outcome_notification(conn, event: dict[str, Any]) -> None:
    """Write the outcome event to the notification outbox in the same DB transaction."""
    event_key, title, body, payload = _trade_outcome_notification_content(event)
    conn.execute(
        """INSERT INTO goldsight_notifications (event_key, title, body, payload, created_at)
           VALUES (%s, %s, %s, %s::jsonb, %s)
           ON CONFLICT (event_key) DO NOTHING""",
        (event_key, title, body, json.dumps(payload), datetime.now(timezone.utc)),
    )


def _workspaces_with_demo_setup(setup_id: Any, signal_key: str) -> list[str]:
    """Find only workspaces that actually hold or queued this setup."""
    try:
        from app.auth import list_workspace_ids
        from app.demo_trading import demo_workspace_scope, _connect
        workspace_ids = list_workspace_ids()
    except Exception:
        return []
    matched: list[str] = []
    try:
        normalized_id = int(setup_id) if setup_id is not None else None
    except (TypeError, ValueError, OverflowError):
        normalized_id = None
    for workspace_id in workspace_ids:
        try:
            with demo_workspace_scope(workspace_id):
                with _connect(row_factory=dict_row) as conn:
                    row = conn.execute(
                        """SELECT 1 FROM goldsight_demo_trades
                       WHERE setup_id=%s OR signal_key=%s
                       UNION ALL
                       SELECT 1 FROM goldsight_demo_pending_orders
                       WHERE setup_id=%s OR signal_key=%s
                       LIMIT 1""",
                    (normalized_id, signal_key, normalized_id, signal_key),
                    ).fetchone()
            if row:
                matched.append(str(workspace_id))
        except Exception:
            continue
    return matched


def _send_trade_outcome_notification_once(event: dict[str, Any]) -> int:
    """Deliver TP/SL alerts only to workspaces that hold or queued the setup."""
    if not database_configured():
        return 0
    try:
        event_key, title, body, payload = _trade_outcome_notification_content(event)
    except ValueError:
        return 0

    # Local-first app builds deliver their own setup/TP/SL events directly from
    # the device-local ledger. Suppress legacy workspace-wide remote fan-out by
    # default, and mark the outbox row handled so old events are not replayed
    # later if an operator changes the flag.
    if not _remote_trade_outcome_push_enabled():
        with psycopg.connect(_database_url()) as conn:
            conn.execute(
                """INSERT INTO goldsight_notifications
                   (event_key, title, body, payload, created_at)
                   VALUES (%s, %s, %s, %s::jsonb, %s)
                   ON CONFLICT (event_key) DO NOTHING""",
                (event_key, title, body, json.dumps(payload), datetime.now(timezone.utc)),
            )
            conn.execute(
                """UPDATE goldsight_notifications
                   SET push_sent_at = COALESCE(push_sent_at, %s)
                   WHERE event_key = %s""",
                (datetime.now(timezone.utc), event_key),
            )
            conn.commit()
        return 0

    symbol = str(event.get("symbol") or "").upper()
    timeframe = str(event.get("timeframe") or "")
    side = str(event.get("side") or "").upper()
    event_type = str(event.get("event_type") or "").upper()
    setup_id = event.get("setup_id")
    signal_key = str(event.get("signal_key") or "")
    workspace_ids = _workspaces_with_demo_setup(setup_id, signal_key)
    with psycopg.connect(_database_url(), row_factory=dict_row) as conn:
        conn.execute(
            """INSERT INTO goldsight_notifications (event_key, title, body, payload, created_at)
               VALUES (%s, %s, %s, %s::jsonb, %s)
               ON CONFLICT (event_key) DO NOTHING""",
            (event_key, title, body, json.dumps(payload), datetime.now(timezone.utc)),
        )
        row = conn.execute(
            "SELECT push_sent_at FROM goldsight_notifications WHERE event_key = %s FOR UPDATE",
            (event_key,),
        ).fetchone()
        if not row or row["push_sent_at"] is not None:
            conn.commit()
            return 0
        subscriptions = []
        if workspace_ids:
            _ensure_workspace_push_subscriptions(conn)
            subscriptions = conn.execute(
                """SELECT endpoint, subscription, workspace_id
                   FROM goldsight_push_subscriptions WHERE workspace_id = ANY(%s)""",
                (workspace_ids,),
            ).fetchall()
        conn.commit()

    url = f"/?setup={setup_id}" if setup_id is not None else "/"
    fcm_sent = 0
    try:
        from app.fcm_notifications import send_to_devices
        for workspace_id in workspace_ids:
            fcm_sent += send_to_devices(
                title, body,
                {
                    "type": "TRADE_OUTCOME", "event_type": event_type, "url": url,
                    "symbol": symbol, "timeframe": timeframe, "side": side,
                    "setup_id": setup_id, "signal_key": signal_key,
                },
                preference="setups", workspace_id=workspace_id,
            )
    except Exception:
        import logging
        logging.getLogger(__name__).exception("FCM trade-outcome notification delivery failed.")

    web_sent = 0
    if subscriptions and os.getenv("VAPID_PRIVATE_KEY") and public_key():
        try:
            from pywebpush import webpush
            vapid_key = _load_vapid_key()
        except ImportError:
            vapid_key = None
        except Exception:
            import logging
            logging.getLogger(__name__).exception("VAPID key unavailable for trade-outcome notification.")
            vapid_key = None
        if vapid_key is not None:
            for subscription in subscriptions:
                if not _preference_enabled(subscription["subscription"], "setups"):
                    continue
                try:
                    webpush(
                        subscription_info=subscription["subscription"],
                        data=json.dumps({
                            "title": title, "body": body, "url": url,
                            "type": "TRADE_OUTCOME", "event_type": event_type,
                            "setup_id": setup_id, "signal_key": signal_key,
                        }),
                        vapid_private_key=vapid_key,
                        vapid_claims={"sub": os.getenv("VAPID_CLAIMS_EMAIL", "mailto:admin@goldsight.local")},
                        ttl=86400,
                    )
                    web_sent += 1
                except Exception as exc:
                    status = getattr(getattr(exc, "response", None), "status_code", None)
                    if status in (404, 410):
                        remove_subscription(subscription["endpoint"], subscription.get("workspace_id"))
                    else:
                        import logging
                        logging.getLogger(__name__).exception("Web Push trade-outcome delivery failed.")

    if fcm_sent or web_sent:
        with psycopg.connect(_database_url()) as conn:
            conn.execute(
                "UPDATE goldsight_notifications SET push_sent_at = %s WHERE event_key = %s AND push_sent_at IS NULL",
                (datetime.now(timezone.utc), event_key),
            )
            conn.commit()
    return fcm_sent + web_sent

def send_trade_outcome_notification(event: dict[str, Any]) -> int:
    """Serialize each outcome event independently so retries cannot double-send."""
    if not database_configured():
        return 0
    setup_id = event.get("setup_id")
    identity = str(setup_id if setup_id is not None else event.get("signal_key") or "")
    event_key = f"trade-outcome:{identity}:{str(event.get('event_type') or '').upper()}"
    if not identity:
        return 0
    with psycopg.connect(_database_url()) as lock_conn:
        lock_conn.execute("SELECT pg_advisory_lock(hashtext(%s))", (f"trade-outcome-push:{event_key}",))
        lock_conn.commit()
        try:
            return _send_trade_outcome_notification_once(event)
        finally:
            lock_conn.execute("SELECT pg_advisory_unlock(hashtext(%s))", (f"trade-outcome-push:{event_key}",))
            lock_conn.commit()


def retry_pending_trade_outcome_notifications(limit: int = 50) -> int:
    """Retry outcome events saved to history whose push provider did not accept them."""
    if not database_configured():
        return 0
    if not _remote_trade_outcome_push_enabled():
        # Retire old queued remote trade alerts while local-only V1/V2 are active.
        # Do not deliver them if a remote-push flag is enabled at a later date.
        with psycopg.connect(_database_url()) as conn:
            conn.execute(
                """UPDATE goldsight_notifications
                   SET push_sent_at = COALESCE(push_sent_at, %s)
                   WHERE event_key LIKE 'trade-outcome:%%'
                     AND push_sent_at IS NULL""",
                (datetime.now(timezone.utc),),
            )
            conn.commit()
        return 0
    with psycopg.connect(_database_url(), row_factory=dict_row) as conn:
        rows = conn.execute(
            """SELECT payload FROM goldsight_notifications
               WHERE event_key LIKE 'trade-outcome:%%'
                 AND COALESCE(payload->>'event_type','') <> 'ACTIVE'
                 AND push_sent_at IS NULL AND created_at >= %s
               ORDER BY created_at DESC LIMIT %s""",
            (datetime.now(timezone.utc) - timedelta(days=7), max(1, min(limit, 100))),
        ).fetchall()
    delivered = 0
    for row in rows:
        payload = row.get("payload") or {}
        delivered += send_trade_outcome_notification(payload)
    return delivered


def is_news_notification_eligible(item: dict[str, Any]) -> bool:
    """Accept classified news; each device's region/topic approvals decide delivery.

    Country-labelled low-impact international stories are now valid because users
    explicitly choose which regions and topics they want to receive.
    """
    return bool(
        str(item.get("country") or "").strip()
        or str(item.get("topic") or "").strip()
        or item.get("impact") == "HIGH"
    )


def _news_preference_matches(subscription: dict[str, Any], item: dict[str, Any]) -> bool:
    """Match a headline against the device's independently approved region/topic choices."""
    preferences = subscription.get("preferences") or {}
    news = preferences.get("news") if isinstance(preferences, dict) else None
    if not isinstance(news, dict):
        return False
    country = str(item.get("country") or "").upper()
    headline_text = f"{item.get('title') or ''} {item.get('summary') or ''}".lower()
    nigeria_markers = ("nigeria", "nigerian", "lagos", "abuja", "port harcourt", "kano", "kwara", "ilorin", "naira", "nairametrics")
    if country == "AF" and any(marker in headline_text for marker in nigeria_markers):
        country = "NG"
    african_countries = {
        "DZ", "AO", "BJ", "BW", "BF", "BI", "CV", "CM", "CF", "TD", "KM", "CD", "CG",
        "CI", "DJ", "EG", "GQ", "ER", "SZ", "ET", "GA", "GM", "GH", "GN", "GW", "KE",
        "LS", "LR", "LY", "MG", "MW", "ML", "MR", "MU", "MA", "MZ", "NA", "NE", "RW",
        "ST", "SN", "SC", "SL", "SO", "ZA", "SS", "SD", "TZ", "TG", "TN", "UG", "ZM", "ZW",
    }
    region_keys = []
    if country == "NG":
        region_keys.append("nigeria")
    elif country == "AF" or country in african_countries:
        region_keys.append("africa")
    elif country == "US":
        region_keys.append("usa")
    elif country == "GB":
        region_keys.append("uk")
    elif country in {"GLOBAL", "EU"}:
        region_keys.append("global")

    topic = str(item.get("topic") or "").lower()
    if topic == "economic":
        topic_keys = ["economic"]
    elif topic == "football":
        topic_keys = ["football"]
    else:
        topic_keys = []
    return any(news.get(key) is True for key in region_keys + topic_keys)


def send_news_notification(item: dict[str, Any]) -> int:
    """Persist once and deliver only to devices approving a matching news region or topic."""
    if not database_configured():
        return 0
    article_url = item.get("url")
    headline = str(item.get("title") or "").strip()
    if not isinstance(article_url, str) or not article_url.startswith("https://") or not headline:
        return 0
    assets = item.get("assets") or []
    country = str(item.get("country") or "").upper()
    nigeria_news = country == "NG"
    high_impact = item.get("impact") == "HIGH"
    source = str(item.get("source") or "News")
    category = "Nigeria news" if nigeria_news else ("African news" if country in {"AF", "DZ", "AO", "BJ", "BW", "BF", "BI", "CV", "CM", "CF", "TD", "KM", "CD", "CG", "CI", "DJ", "EG", "GQ", "ER", "SZ", "ET", "GA", "GM", "GH", "GN", "GW", "KE", "LS", "LR", "LY", "MG", "MW", "ML", "MR", "MU", "MA", "MZ", "NA", "NE", "RW", "ST", "SN", "SC", "SL", "SO", "ZA", "SS", "SD", "TZ", "TG", "TN", "UG", "ZM", "ZW"} else "Global news")
    title = f"{category} · {source}"
    asset_labels = [asset for asset in assets if asset in {"XAUUSD", "BTCUSD", "EURUSD", "GBPUSD"}]
    context = ", ".join(asset_labels) if asset_labels else ("Nigeria" if nigeria_news else "Markets")
    body = f"{context}: {headline}"[:240]
    event_key = f"news:{item.get('id') or article_url}"
    payload = {
        "event_key": event_key, "type": "NEWS", "title": headline,
        "source": source, "url": article_url, "published_at": item.get("published_at"),
        "assets": assets, "country": item.get("country"), "impact": item.get("impact"),
    }
    with psycopg.connect(_database_url(), row_factory=dict_row) as conn:
        inserted = conn.execute("""
            INSERT INTO goldsight_notifications (event_key, title, body, payload, created_at)
            VALUES (%s, %s, %s, %s::jsonb, %s)
            ON CONFLICT (event_key) DO NOTHING RETURNING id
        """, (event_key, title, body, json.dumps(payload), datetime.now(timezone.utc))).fetchone()
        if not inserted:
            return 0
        subscriptions = conn.execute("SELECT endpoint, subscription FROM goldsight_push_subscriptions").fetchall()
        conn.commit()
    fcm_sent = 0
    try:
        from app.fcm_notifications import send_news_to_devices
        fcm_sent = send_news_to_devices(item, title, body, article_url)
    except Exception:
        import logging
        logging.getLogger(__name__).exception("FCM news alert delivery failed.")
    if not subscriptions or not os.getenv("VAPID_PRIVATE_KEY") or not public_key():
        return fcm_sent
    try:
        from pywebpush import webpush
    except ImportError:
        return 0
    sent = 0
    for row in subscriptions:
        if not _news_preference_matches(row["subscription"], item):
            continue
        try:
            webpush(
                subscription_info=row["subscription"],
                data=json.dumps({"title": title, "body": body, "url": article_url, "event_key": event_key}),
                vapid_private_key=_load_vapid_key(),
                vapid_claims={"sub": os.getenv("VAPID_CLAIMS_EMAIL", "mailto:admin@goldsight.local")},
                ttl=3600,
            )
            sent += 1
        except Exception as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status in (404, 410):
                remove_subscription(row["endpoint"])
    return sent + fcm_sent


def send_test_notification(subscription: dict[str, Any], workspace_id: str | None = None) -> None:
    """Send a test push only to the exact device and authenticated workspace."""
    if not database_configured():
        raise RuntimeError("Push testing requires DATABASE_URL.")
    endpoint = subscription.get("endpoint")
    if not isinstance(endpoint, str) or not endpoint.startswith("https://"):
        raise ValueError("A valid HTTPS device subscription is required.")
    with psycopg.connect(_database_url(), row_factory=dict_row) as conn:
        if not workspace_id:
            raise ValueError("An authenticated workspace is required to test push notifications.")
        _ensure_workspace_push_subscriptions(conn)
        row = conn.execute(
            """SELECT endpoint, subscription FROM goldsight_push_subscriptions
               WHERE endpoint = %s AND workspace_id = %s""",
            (endpoint, str(workspace_id)),
        ).fetchone()
    if not row:
        raise LookupError("This device is not registered. Enable push notifications again and retry.")
    if not os.getenv("VAPID_PRIVATE_KEY") or not public_key():
        raise RuntimeError("Push delivery keys are not configured.")
    try:
        from pywebpush import webpush
    except ImportError as exc:
        raise RuntimeError("The Web Push delivery library is unavailable.") from exc
    try:
        webpush(
            subscription_info=row["subscription"],
            data=json.dumps({
                "title": "TradeSight test notification",
                "body": "Success — this Android device can receive TradeSight push alerts.",
                "url": "/",
                "event_key": f"tradesight-test-{int(datetime.now(timezone.utc).timestamp())}",
            }),
            vapid_private_key=_load_vapid_key(),
            vapid_claims={"sub": os.environ["VAPID_CLAIMS_EMAIL"]},
            ttl=120,
        )
    except Exception as exc:
        import logging
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None)
        # Keep provider diagnostics in server logs; never expose subscription
        # endpoints, auth keys, or VAPID private material to the browser.
        response_text = getattr(response, "text", "") if response is not None else ""
        logging.getLogger(__name__).exception(
            "Web Push test delivery failed (exception=%s, http_status=%s, provider_response=%s)",
            type(exc).__name__, status, str(response_text)[:1000],
        )
        if status in (404, 410):
            remove_subscription(endpoint, workspace_id)
            raise LookupError("The device subscription has expired. Enable push notifications again.") from exc
        if status == 401 or status == 403:
            raise RuntimeError("The push provider rejected VAPID authentication. Check that the public/private VAPID keys belong together and that VAPID_CLAIMS_EMAIL is valid.") from exc
        if status is not None:
            raise RuntimeError(f"The push provider rejected the test notification (HTTP {status}). Check backend logs for provider details.") from exc
        raise RuntimeError("The push test failed before provider acceptance. Check backend logs for the exception details.") from exc



def send_opportunity_notification(item: dict[str, Any]) -> int:
    """Send a recent Tech & Careers item only to devices that opted in."""
    if not database_configured():
        return 0
    from datetime import timedelta
    try:
        published = datetime.fromisoformat(str(item.get("published_at") or "").replace("Z", "+00:00"))
        if published.tzinfo is None:
            published = published.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return 0
    now = datetime.now(timezone.utc)
    if published < now - timedelta(hours=36) or published > now + timedelta(minutes=10):
        return 0
    url = item.get("url")
    headline = str(item.get("title") or "").strip()
    if not isinstance(url, str) or not url.startswith("https://") or not headline:
        return 0
    event_key = "opportunity:" + str(item.get("id") or url)
    category = str(item.get("category") or "TECH").upper()
    preference_by_category = {"TECH": "tech_news", "WEB": "web_development", "AI": "ai_news", "JOBS": "remote_jobs"}
    preference = preference_by_category.get(category)
    if not preference:
        return 0
    title = "TradeSight · " + {"TECH": "Technology", "WEB": "Web Development", "AI": "AI News", "JOBS": "Remote Jobs"}[category]
    body = (str(item.get("source") or "TradeSight") + ": " + headline)[:240]
    with psycopg.connect(_database_url(), row_factory=dict_row) as conn:
        inserted = conn.execute("""
            INSERT INTO goldsight_notifications (event_key, title, body, payload, created_at)
            VALUES (%s, %s, %s, %s::jsonb, %s)
            ON CONFLICT (event_key) DO NOTHING RETURNING id
        """, (event_key, title, body, json.dumps({"type": "OPPORTUNITY", "url": url, "category": category}), now)).fetchone()
        if not inserted:
            return 0
        subscriptions = conn.execute("SELECT endpoint, subscription FROM goldsight_push_subscriptions").fetchall()
        conn.commit()
    delivered = 0
    try:
        from app.fcm_notifications import send_to_devices
        delivered += send_to_devices(title, body, {"type": "OPPORTUNITY", "url": url, "category": category}, preference=preference)
    except Exception:
        import logging
        logging.getLogger(__name__).exception("FCM Tech & Careers notification failed.")
    if subscriptions and os.getenv("VAPID_PRIVATE_KEY") and public_key():
        try:
            from pywebpush import webpush
            for row in subscriptions:
                if not _preference_enabled(row["subscription"], preference):
                    continue
                try:
                    webpush(subscription_info=row["subscription"], data=json.dumps({"title": title, "body": body, "url": url, "event_key": event_key, "type": "OPPORTUNITY"}), vapid_private_key=_load_vapid_key(), vapid_claims={"sub": os.getenv("VAPID_CLAIMS_EMAIL", "mailto:admin@goldsight.local")}, ttl=3600)
                    delivered += 1
                except Exception as exc:
                    status = getattr(getattr(exc, "response", None), "status_code", None)
                    if status in (404, 410):
                        remove_subscription(row["endpoint"])
        except ImportError:
            pass
    return delivered

def send_stock_suggestion_notification(item: dict[str, Any]) -> int:
    """Send a stock-investment research suggestion only to devices approving stocks."""
    if not database_configured():
        return 0
    ticker = str(item.get("ticker") or "").strip().upper()
    headline = str(item.get("title") or "").strip()
    if not ticker or not headline:
        return 0
    event_key = f"stock:{item.get('id') or ticker + ':' + headline}"
    title = f"Stock research · {ticker}"
    body = headline[:240]
    payload = {
        "event_key": event_key, "type": "STOCK", "ticker": ticker,
        "title": headline, "url": item.get("url") or "/?tab=stocks",
    }
    with psycopg.connect(_database_url(), row_factory=dict_row) as conn:
        inserted = conn.execute("""
            INSERT INTO goldsight_notifications (event_key, title, body, payload, created_at)
            VALUES (%s, %s, %s, %s::jsonb, %s)
            ON CONFLICT (event_key) DO NOTHING RETURNING id
        """, (event_key, title, body, json.dumps(payload), datetime.now(timezone.utc))).fetchone()
        if not inserted:
            return 0
        subscriptions = conn.execute("SELECT endpoint, subscription FROM goldsight_push_subscriptions").fetchall()
        conn.commit()
    fcm_sent = 0
    try:
        from app.fcm_notifications import send_to_devices
        fcm_sent = send_to_devices(
            title, body,
            {"type": "STOCK", "url": str(payload["url"]), "ticker": ticker},
            preference="stocks",
        )
    except Exception:
        import logging
        logging.getLogger(__name__).exception("FCM stock alert delivery failed.")
    if not subscriptions or not os.getenv("VAPID_PRIVATE_KEY") or not public_key():
        return fcm_sent
    try:
        from pywebpush import webpush
    except ImportError:
        return 0
    sent = 0
    for row in subscriptions:
        if not _preference_enabled(row["subscription"], "stocks"):
            continue
        try:
            webpush(
                subscription_info=row["subscription"],
                data=json.dumps({"title": title, "body": body, "url": payload["url"], "event_key": event_key, "type": "STOCK"}),
                vapid_private_key=_load_vapid_key(),
                vapid_claims={"sub": os.getenv("VAPID_CLAIMS_EMAIL", "mailto:admin@goldsight.local")},
                ttl=3600,
            )
            sent += 1
        except Exception as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status in (404, 410):
                remove_subscription(row["endpoint"])
    return sent + fcm_sent
