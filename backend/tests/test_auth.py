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


@pytest.mark.parametrize("name", ["", "AB", "A" * 41, " Bright\nTrader ", "💹💹💹"])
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
