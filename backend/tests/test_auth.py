from pathlib import Path

import pytest

from app.auth import (
    MAX_PIN_FAILURES,
    PIN_LOCK_MINUTES,
    _hash_pin,
    _normalize_name,
    _validate_pin,
    _verify_pin,
)


def test_names_are_trimmed_and_normalized_case_insensitively() -> None:
    display, normalized = _normalize_name("  Bright   Trader  ")
    assert display == "Bright Trader"
    assert normalized == "bright trader"


@pytest.mark.parametrize("name", ["", "AB", "A" * 41, "💹💹💹"])
def test_invalid_names_are_rejected(name: str) -> None:
    with pytest.raises(ValueError):
        _normalize_name(name)


def test_pin_must_be_exactly_four_numeric_digits() -> None:
    assert _validate_pin("0123") == "0123"
    for value in ("123", "12345", "12a4", "", 1234, None):
        with pytest.raises(ValueError):
            _validate_pin(value)  # type: ignore[arg-type]


def test_pin_hash_is_salted_and_verified_with_scrypt() -> None:
    first = _hash_pin("4821")
    second = _hash_pin("4821")
    assert first.startswith("scrypt$16384$8$1$")
    assert first != second
    assert _verify_pin("4821", first)
    assert not _verify_pin("1111", first)
    assert not _verify_pin("4821", "not-a-valid-hash")


def test_pin_attempt_limit_is_bounded() -> None:
    assert MAX_PIN_FAILURES == 5
    assert PIN_LOCK_MINUTES == 15


def test_demo_workspace_scope_is_nested_and_restored() -> None:
    from app.demo_trading import _CURRENT_WORKSPACE_ID, demo_workspace_scope

    assert _CURRENT_WORKSPACE_ID.get() == "legacy"
    with demo_workspace_scope("workspace-1"):
        assert _CURRENT_WORKSPACE_ID.get() == "workspace-1"
        with demo_workspace_scope("workspace-2"):
            assert _CURRENT_WORKSPACE_ID.get() == "workspace-2"
        assert _CURRENT_WORKSPACE_ID.get() == "workspace-1"
    assert _CURRENT_WORKSPACE_ID.get() == "legacy"


def test_demo_workspace_scope_rejects_invalid_identifiers() -> None:
    from app.demo_trading import demo_workspace_scope

    for value in ("", " ", "../other", "user workspace"):
        with pytest.raises(ValueError):
            with demo_workspace_scope(value):
                pass


def test_demo_ledgers_use_workspace_row_level_security() -> None:
    source = Path(__file__).parents[1] / "app" / "demo_trading.py"
    code = source.read_text(encoding="utf-8")
    assert "ADD COLUMN IF NOT EXISTS workspace_id TEXT NOT NULL DEFAULT 'legacy'" in code
    assert "FORCE ROW LEVEL SECURITY" in code
    assert "CREATE POLICY tradesight_workspace_isolation" in code
    assert "current_setting('tradesight.workspace_id', true)" in code
    assert "ON CONFLICT (workspace_id,signal_key)" in code


def test_demo_scanner_dispatches_across_authenticated_workspaces() -> None:
    source = Path(__file__).parents[1] / "app" / "demo_trading.py"
    code = source.read_text(encoding="utf-8")
    assert "def process_demo_market_batch(" in code
    assert "from app.auth import list_workspace_ids" in code
    assert "with demo_workspace_scope(workspace_id)" in code
    assert "workspaces_processed" in code



def test_first_registration_gets_new_personal_workspace_and_preserves_legacy_ledger(monkeypatch) -> None:
    import app.auth as auth

    class Result:
        def __init__(self, row=None, rows=None):
            self.row = row
            self.rows = rows or []

        def fetchone(self):
            return self.row

        def fetchall(self):
            return self.rows

    class Connection:
        def __init__(self):
            self.calls = []
            self.committed = False

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, query, params=None):
            self.calls.append((query, params))
            if "SELECT COUNT(*) AS n FROM tradesight_users" in query:
                return Result(row={"n": 0})
            if "AS has_account" in query:
                return Result(row={"has_account": True, "has_trades": True, "has_pending": False})
            if "to_regclass('public.goldsight_demo_devices')" in query:
                return Result(row={"table_name": None})
            return Result()

        def commit(self):
            self.committed = True

    connection = Connection()
    monkeypatch.setattr(auth, "initialize_auth_store", lambda: None)
    monkeypatch.setattr(auth, "_connect", lambda: connection)
    monkeypatch.setattr(auth, "_hash_pin", lambda pin: "test-pin-hash")
    monkeypatch.setattr(auth, "list_workspaces", lambda user_id: [])

    result = auth.register_user("Ade", "1234")

    personal_inserts = [
        (query, params) for query, params in connection.calls
        if "INSERT INTO tradesight_workspaces" in query and "'Personal Trading'" in query
    ]
    imported_inserts = [
        (query, params) for query, params in connection.calls
        if "INSERT INTO tradesight_workspaces" in query and "'Imported V1 account'" in query
    ]

    assert result["user"]["name"] == "Ade"
    assert result["active_workspace_id"] != "legacy"
    assert len(personal_inserts) == 1
    assert personal_inserts[0][1][0] == result["active_workspace_id"]
    assert len(imported_inserts) == 1
    assert str(imported_inserts[0][1][0]) == result["user"]["id"]
    assert connection.committed is True


def test_existing_legacy_personal_workspace_is_preserved_as_imported_and_gets_new_primary(monkeypatch) -> None:
    import app.auth as auth

    class Result:
        def __init__(self, row=None):
            self.row = row

        def fetchone(self):
            return self.row

    class Connection:
        def __init__(self):
            self.calls = []
            self.committed = False

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, query, params=None):
            self.calls.append((query, params))
            if "name='Personal Trading'" in query:
                return Result(row=None)
            if "id='legacy' FOR UPDATE" in query:
                return Result(row={"id": "legacy", "name": "Personal Trading"})
            return Result()

        def commit(self):
            self.committed = True

    connection = Connection()
    monkeypatch.setattr(auth, "initialize_auth_store", lambda: None)
    monkeypatch.setattr(auth, "_connect", lambda: connection)

    workspace_id, migrated = auth.ensure_primary_personal_workspace("user-123")

    assert workspace_id != "legacy"
    assert migrated is True
    assert any(
        "SET name='Imported V1 account'" in query and params == ("user-123",)
        for query, params in connection.calls
    )
    assert any(
        "VALUES (%s,%s,'Personal Trading'" in query and params[0] == workspace_id
        for query, params in connection.calls
    )
    assert connection.committed is True


def test_primary_workspace_migration_is_idempotent(monkeypatch) -> None:
    import app.auth as auth

    class Result:
        def fetchone(self):
            return {"id": "personal-workspace-123"}

    class Connection:
        def __init__(self):
            self.calls = []

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, query, params=None):
            self.calls.append(query)
            return Result()

        def commit(self):
            pass

    connection = Connection()
    monkeypatch.setattr(auth, "initialize_auth_store", lambda: None)
    monkeypatch.setattr(auth, "_connect", lambda: connection)

    workspace_id, migrated = auth.ensure_primary_personal_workspace("user-123")

    assert workspace_id == "personal-workspace-123"
    assert migrated is False
    assert not any("INSERT INTO tradesight_workspaces" in query for query in connection.calls)
