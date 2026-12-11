"""Name/PIN authentication and server-owned V1 workspaces.

PINs are stored using scrypt; bearer sessions are random, hashed and revocable.
Workspace IDs are only meaningful after membership has been checked server-side.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import uuid
from threading import Lock
from datetime import datetime, timedelta, timezone
from typing import Any

import psycopg
from psycopg.rows import dict_row

from app.setup_history import database_configured, _database_url

SESSION_DAYS = 30
MAX_PIN_FAILURES = 5
PIN_LOCK_MINUTES = 15
_AUTH_READY = False
_AUTH_LOCK = Lock()
_NAME_RE = re.compile(r"^[\w][\w .'-]{1,38}[\w.]$", re.UNICODE)
_PIN_RE = re.compile(r"^\d{4}$")


def _connect():
    if not database_configured():
        raise RuntimeError("TradeSight authentication requires DATABASE_URL.")
    return psycopg.connect(_database_url(), connect_timeout=8, row_factory=dict_row)


def _normalize_name(value: str) -> tuple[str, str]:
    if not isinstance(value, str):
        raise ValueError("Enter your name.")
    name = " ".join(value.strip().split())
    if not 3 <= len(name) <= 40 or not _NAME_RE.fullmatch(name):
        raise ValueError("Name must be 3–40 characters and use letters, numbers, spaces, dots, apostrophes or hyphens.")
    return name, name.casefold()


def _validate_pin(pin: str) -> str:
    if not isinstance(pin, str) or not _PIN_RE.fullmatch(pin):
        raise ValueError("Your PIN must contain exactly 4 digits.")
    return pin


def _hash_pin(pin: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(pin.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return "scrypt$16384$8$1$" + salt.hex() + "$" + digest.hex()


def _verify_pin(pin: str, encoded: str) -> bool:
    try:
        algorithm, n, r, p, salt_hex, digest_hex = encoded.split("$", 5)
        if algorithm != "scrypt":
            return False
        actual = hashlib.scrypt(
            pin.encode("utf-8"), salt=bytes.fromhex(salt_hex),
            n=int(n), r=int(r), p=int(p), dklen=len(bytes.fromhex(digest_hex)),
        )
        return hmac.compare_digest(actual, bytes.fromhex(digest_hex))
    except (ValueError, TypeError):
        return False


def initialize_auth_store() -> None:
    global _AUTH_READY
    if _AUTH_READY:
        return
    with _AUTH_LOCK:
        if _AUTH_READY:
            return
        with _connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS tradesight_users (
                    id UUID PRIMARY KEY,
                    display_name TEXT NOT NULL,
                    normalized_name TEXT NOT NULL UNIQUE,
                    pin_hash TEXT NOT NULL,
                    failed_pin_attempts INTEGER NOT NULL DEFAULT 0,
                    locked_until TIMESTAMPTZ,
                    created_at TIMESTAMPTZ NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS tradesight_sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id UUID NOT NULL REFERENCES tradesight_users(id) ON DELETE CASCADE,
                    created_at TIMESTAMPTZ NOT NULL,
                    expires_at TIMESTAMPTZ NOT NULL
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS tradesight_sessions_user_idx ON tradesight_sessions(user_id)")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS tradesight_workspaces (
                    id TEXT PRIMARY KEY,
                    user_id UUID NOT NULL REFERENCES tradesight_users(id) ON DELETE CASCADE,
                    name TEXT NOT NULL,
                    broker TEXT NOT NULL DEFAULT 'Not connected',
                    account_type TEXT NOT NULL DEFAULT 'Demo',
                    symbols JSONB NOT NULL DEFAULT '[\"XAUUSD\",\"BTCUSD\"]'::jsonb,
                    created_at TIMESTAMPTZ NOT NULL,
                    UNIQUE(user_id, name)
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS tradesight_workspaces_user_idx ON tradesight_workspaces(user_id, created_at)")
            conn.commit()
        _AUTH_READY = True


def _issue_session(conn, user_id: uuid.UUID) -> str:
    raw = secrets.token_urlsafe(48)
    token_hash = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    now = datetime.now(timezone.utc)
    conn.execute("DELETE FROM tradesight_sessions WHERE expires_at <= %s", (now,))
    conn.execute(
        "INSERT INTO tradesight_sessions(token_hash,user_id,created_at,expires_at) VALUES (%s,%s,%s,%s)",
        (token_hash, user_id, now, now + timedelta(days=SESSION_DAYS)),
    )
    return raw


def register_user(name: str, pin: str) -> dict[str, Any]:
    initialize_auth_store()
    display_name, normalized = _normalize_name(name)
    pin = _validate_pin(pin)
    pin_hash = _hash_pin(pin)
    now = datetime.now(timezone.utc)
    user_id = uuid.uuid4()
    # Personal Trading always receives a new workspace ID. The reserved "legacy"
    # partition remains attached separately as an imported account so a previous
    # V1 balance can never override the balance supplied during registration.
    workspace_id = str(uuid.uuid4())
    with _connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(20261210, 42)")
        existing_users = int(conn.execute("SELECT COUNT(*) AS n FROM tradesight_users").fetchone()["n"])
        try:
            conn.execute(
                """INSERT INTO tradesight_users
                   (id,display_name,normalized_name,pin_hash,created_at)
                   VALUES (%s,%s,%s,%s,%s)""",
                (user_id, display_name, normalized, pin_hash, now),
            )
        except psycopg.errors.UniqueViolation as exc:
            raise ValueError("That name is already registered. Sign in or choose another name.") from exc
        conn.execute(
            """INSERT INTO tradesight_workspaces
               (id,user_id,name,broker,account_type,symbols,created_at)
               VALUES (%s,%s,'Personal Trading','Not connected','Demo',
                       '[\"XAUUSD\",\"BTCUSD\"]'::jsonb,%s)""",
            (workspace_id, user_id, now),
        )

        if existing_users == 0:
            # Preserve the reserved legacy ledger as a separately selectable
            # imported workspace. The new Personal Trading workspace above stays
            # empty so the API can initialize it with the requested starting balance.
            legacy_data = conn.execute(
                """SELECT
                     EXISTS(SELECT 1 FROM goldsight_demo_account WHERE id=1) AS has_account,
                     EXISTS(SELECT 1 FROM goldsight_demo_trades) AS has_trades,
                     EXISTS(SELECT 1 FROM goldsight_demo_pending_orders) AS has_pending"""
            ).fetchone()
            if any(bool(legacy_data.get(key)) for key in ("has_account", "has_trades", "has_pending")):
                conn.execute(
                    """INSERT INTO tradesight_workspaces
                       (id,user_id,name,broker,account_type,symbols,created_at)
                       VALUES ('legacy',%s,'Imported V1 account','Not connected','Demo',
                               '["XAUUSD","BTCUSD"]'::jsonb,%s)
                       ON CONFLICT (id) DO NOTHING""",
                    (user_id, now),
                )

        # Keep old V1 installation-specific accounts accessible after the
        # migration to authenticated workspaces. Device IDs are converted by
        # initialize_demo_store() to stable legacy-device-* workspace IDs.
        has_device_registry = conn.execute(
            "SELECT to_regclass('public.goldsight_demo_devices') AS table_name"
        ).fetchone()["table_name"]
        if has_device_registry:
            devices = conn.execute(
                "SELECT device_id FROM goldsight_demo_devices ORDER BY created_at,device_id"
            ).fetchall()
            for device in devices:
                imported_id = "legacy-device-" + str(device["device_id"])
                conn.execute(
                    "SELECT set_config('tradesight.workspace_id', %s, true)",
                    (imported_id,),
                )
                has_account = conn.execute(
                    "SELECT 1 FROM goldsight_demo_account WHERE id=1"
                ).fetchone()
                if not has_account:
                    continue
                suffix = str(device["device_id"])[-6:]
                conn.execute(
                    """INSERT INTO tradesight_workspaces
                       (id,user_id,name,broker,account_type,symbols,created_at)
                       VALUES (%s,%s,%s,'Not connected','Demo','["XAUUSD","BTCUSD"]'::jsonb,%s)
                       ON CONFLICT (id) DO NOTHING""",
                    (imported_id, user_id, f"Imported device {suffix}", now),
                )
            conn.execute(
                "SELECT set_config('tradesight.workspace_id', 'legacy', true)"
            )
        token = _issue_session(conn, user_id)
        conn.commit()
    return {"token": token, "user": {"id": str(user_id), "name": display_name},
            "workspaces": list_workspaces(user_id), "active_workspace_id": workspace_id}



def ensure_primary_personal_workspace(user_id: str | uuid.UUID) -> tuple[str, bool]:
    """Ensure a fresh Personal Trading workspace; report whether this call migrated an old owner."""
    initialize_auth_store()
    with _connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(20261210, 42)")
        current = conn.execute(
            """SELECT id FROM tradesight_workspaces
               WHERE user_id=%s AND name='Personal Trading' AND id <> 'legacy'
               ORDER BY created_at,id LIMIT 1 FOR UPDATE""",
            (user_id,),
        ).fetchone()
        if current:
            workspace_id = str(current["id"])
            conn.commit()
            return workspace_id, False

        legacy = conn.execute(
            """SELECT id,name FROM tradesight_workspaces
               WHERE user_id=%s AND id='legacy' FOR UPDATE""",
            (user_id,),
        ).fetchone()
        if legacy and str(legacy.get("name") or "") == "Personal Trading":
            conn.execute(
                """UPDATE tradesight_workspaces
                   SET name='Imported V1 account'
                   WHERE user_id=%s AND id='legacy'""",
                (user_id,),
            )

        workspace_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc)
        conn.execute(
            """INSERT INTO tradesight_workspaces
               (id,user_id,name,broker,account_type,symbols,created_at)
               VALUES (%s,%s,'Personal Trading','Not connected','Demo',
                       '["XAUUSD","BTCUSD"]'::jsonb,%s)""",
            (workspace_id, user_id, now),
        )
        conn.commit()
    return workspace_id, True

def login_user(name: str, pin: str) -> dict[str, Any]:
    initialize_auth_store()
    _, normalized = _normalize_name(name)
    pin = _validate_pin(pin)
    now = datetime.now(timezone.utc)
    with _connect() as conn:
        user = conn.execute(
            "SELECT * FROM tradesight_users WHERE normalized_name=%s FOR UPDATE",
            (normalized,),
        ).fetchone()
        # Keep the response identical for unknown names, wrong PINs and locked accounts.
        if not user:
            _verify_pin(pin, _hash_pin("0000"))
            raise ValueError("Name or PIN is incorrect, or this account is temporarily locked.")
        locked_until = user.get("locked_until")
        if locked_until and locked_until > now:
            raise ValueError("Name or PIN is incorrect, or this account is temporarily locked.")
        if not _verify_pin(pin, user["pin_hash"]):
            failures = int(user.get("failed_pin_attempts") or 0) + 1
            lock_until = now + timedelta(minutes=PIN_LOCK_MINUTES) if failures >= MAX_PIN_FAILURES else None
            conn.execute(
                "UPDATE tradesight_users SET failed_pin_attempts=%s,locked_until=%s WHERE id=%s",
                (0 if lock_until else failures, lock_until, user["id"]),
            )
            conn.commit()
            raise ValueError("Name or PIN is incorrect, or this account is temporarily locked.")
        conn.execute(
            "UPDATE tradesight_users SET failed_pin_attempts=0,locked_until=NULL WHERE id=%s",
            (user["id"],),
        )
        token = _issue_session(conn, user["id"])
        conn.commit()
    return {"token": token, "user": {"id": str(user["id"]), "name": user["display_name"]},
            "workspaces": list_workspaces(user["id"])}


def authenticate_session(token: str | None) -> dict[str, Any]:
    initialize_auth_store()
    if not isinstance(token, str) or len(token) < 32 or len(token) > 512:
        raise PermissionError("Sign in to continue.")
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with _connect() as conn:
        row = conn.execute(
            """SELECT u.id,u.display_name
               FROM tradesight_sessions s
               JOIN tradesight_users u ON u.id=s.user_id
               WHERE s.token_hash=%s AND s.expires_at>%s""",
            (token_hash, datetime.now(timezone.utc)),
        ).fetchone()
    if not row:
        raise PermissionError("Your session has expired. Sign in again.")
    return {"id": str(row["id"]), "name": row["display_name"]}


def logout_session(token: str | None) -> None:
    initialize_auth_store()
    if not isinstance(token, str) or not token:
        return
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with _connect() as conn:
        conn.execute("DELETE FROM tradesight_sessions WHERE token_hash=%s", (token_hash,))
        conn.commit()


def list_workspaces(user_id: str | uuid.UUID) -> list[dict[str, Any]]:
    initialize_auth_store()
    with _connect() as conn:
        rows = conn.execute(
            """SELECT id,name,broker,account_type,symbols,created_at
               FROM tradesight_workspaces WHERE user_id=%s ORDER BY created_at,id""",
            (user_id,),
        ).fetchall()
    result = []
    for row in rows:
        result.append({
            "id": row["id"], "name": row["name"], "broker": row["broker"],
            "accountType": row["account_type"], "symbols": row["symbols"],
            "createdAt": row["created_at"].isoformat(),
        })
    return result


def get_workspace(user_id: str | uuid.UUID, workspace_id: str) -> dict[str, Any] | None:
    initialize_auth_store()
    with _connect() as conn:
        return conn.execute(
            """SELECT id,name,broker,account_type,symbols,created_at
               FROM tradesight_workspaces WHERE user_id=%s AND id=%s""",
            (user_id, workspace_id),
        ).fetchone()


def create_workspace(user_id: str | uuid.UUID, name: str) -> dict[str, Any]:
    initialize_auth_store()
    clean = " ".join(str(name or "").strip().split())
    if not 2 <= len(clean) <= 48:
        raise ValueError("Workspace name must contain 2–48 characters.")
    workspace_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    try:
        with _connect() as conn:
            conn.execute(
                """INSERT INTO tradesight_workspaces
                   (id,user_id,name,broker,account_type,symbols,created_at)
                   VALUES (%s,%s,%s,'Not connected','Demo',
                           '[\"XAUUSD\"]'::jsonb,%s)""",
                (workspace_id, user_id, clean, now),
            )
            conn.commit()
    except psycopg.errors.UniqueViolation as exc:
        raise ValueError("A workspace with that name already exists.") from exc
    return {"id": workspace_id, "name": clean, "broker": "Not connected",
            "accountType": "Demo", "symbols": ["XAUUSD"], "createdAt": now.isoformat()}



def update_workspace(user_id: str | uuid.UUID, workspace_id: str, patch: dict[str, Any]) -> dict[str, Any] | None:
    initialize_auth_store()
    allowed = {}
    if "name" in patch and patch["name"] is not None:
        clean = " ".join(str(patch["name"]).strip().split())
        if not 2 <= len(clean) <= 48:
            raise ValueError("Workspace name must contain 2–48 characters.")
        allowed["name"] = clean
    if "broker" in patch and patch["broker"] is not None:
        broker = str(patch["broker"]).strip()
        if broker not in {"Not connected", "Exness", "Headway", "Other"}:
            raise ValueError("Choose a supported broker option.")
        allowed["broker"] = broker
    if "accountType" in patch and patch["accountType"] is not None:
        account_type = str(patch["accountType"])
        if account_type not in {"Demo", "Live"}:
            raise ValueError("Choose a supported account type.")
        allowed["account_type"] = account_type
    if "symbols" in patch and patch["symbols"] is not None:
        supported = {"XAUUSD","BTCUSD","EURUSD","GBPUSD","USDJPY","AUDUSD","USDCAD","USDCHF","NZDUSD","USDNGN","EURGBP"}
        symbols = patch["symbols"]
        if not isinstance(symbols, list) or not symbols or any(item not in supported for item in symbols):
            raise ValueError("Choose at least one supported market.")
        allowed["symbols"] = symbols
    if not allowed:
        current = get_workspace(user_id, workspace_id)
        if not current:
            return None
        allowed = {}
    with _connect() as conn:
        if allowed:
            assignments = []
            values = []
            for key, value in allowed.items():
                assignments.append(f"{key}=%s")
                values.append(psycopg.types.json.Jsonb(value) if key == "symbols" else value)
            values.extend([user_id, workspace_id])
            try:
                conn.execute(
                    f"UPDATE tradesight_workspaces SET {', '.join(assignments)} WHERE user_id=%s AND id=%s",
                    values,
                )
            except psycopg.errors.UniqueViolation as exc:
                raise ValueError("A workspace with that name already exists.") from exc
            conn.commit()
    return get_workspace(user_id, workspace_id)


def delete_workspace(user_id: str | uuid.UUID, workspace_id: str) -> bool:
    initialize_auth_store()
    with _connect() as conn:
        count = int(conn.execute(
            "SELECT COUNT(*) AS n FROM tradesight_workspaces WHERE user_id=%s",
            (user_id,),
        ).fetchone()["n"])
        if count <= 1:
            raise ValueError("Keep at least one workspace.")
        deleted = conn.execute(
            "DELETE FROM tradesight_workspaces WHERE user_id=%s AND id=%s",
            (user_id, workspace_id),
        ).rowcount
        conn.commit()
    return bool(deleted)


def list_workspace_ids() -> list[str]:
    initialize_auth_store()
    """Workspace IDs for the backend's account-management worker."""
    with _connect() as conn:
        rows = conn.execute("SELECT id FROM tradesight_workspaces ORDER BY created_at,id").fetchall()
    return [str(row["id"]) for row in rows]
