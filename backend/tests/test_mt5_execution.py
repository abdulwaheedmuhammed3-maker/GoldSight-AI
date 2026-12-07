import pytest

from app.mt5_execution import (
    _validate_open_payload,
    execution_server_enabled,
    live_trading_server_enabled,
    validate_mt5_risk_percent,
    validate_mt5_max_open_positions,
)


def valid_order(**overrides):
    payload = {
        "symbol": "XAUUSD",
        "side": "BUY",
        "timeframe": "5m",
        "entry": 2300.0,
        "stop_loss": 2290.0,
        "take_profits": [2310.0, 2320.0, 2330.0, 2340.0],
        "setup_id": "setup-123",
        "confidence": 80,
        "idempotency_key": "test-order-001",
    }
    payload.update(overrides)
    return payload


def test_valid_buy_order_is_normalized():
    order = _validate_open_payload(valid_order())

    assert order["symbol"] == "XAUUSD"
    assert order["side"] == "BUY"
    assert order["entry"] == 2300.0
    assert order["take_profits"] == [2310.0, 2320.0, 2330.0, 2340.0]


def test_valid_sell_order_is_normalized():
    order = _validate_open_payload(valid_order(
        side="SELL",
        stop_loss=2310.0,
        take_profits=[2290.0, 2280.0, 2270.0],
    ))

    assert order["side"] == "SELL"
    assert len(order["take_profits"]) == 3


@pytest.mark.parametrize("overrides", [
    {"side": "HOLD"},
    {"symbol": "../XAUUSD"},
    {"entry": float("nan")},
    {"stop_loss": True},
    {"take_profits": [2310.0, 2320.0]},
    {"take_profits": [2310.0, 2305.0, 2330.0]},
    {"stop_loss": 2301.0},
    {"idempotency_key": "bad key with spaces"},
])
def test_invalid_live_order_is_rejected(overrides):
    with pytest.raises(ValueError):
        _validate_open_payload(valid_order(**overrides))


def test_mt5_trade_risk_setting_allows_up_to_five_percent(monkeypatch):
    monkeypatch.delenv("MT5_MAX_RISK_PERCENT", raising=False)
    assert validate_mt5_risk_percent(0.5) == 0.5
    assert validate_mt5_risk_percent(5.0) == 5.0
    with pytest.raises(ValueError, match="between 0.1% and 5%"):
        validate_mt5_risk_percent(5.01)

    monkeypatch.setenv("MT5_MAX_RISK_PERCENT", "3")
    with pytest.raises(ValueError, match="server risk cap is 3%"):
        validate_mt5_risk_percent(4.0)


@pytest.mark.parametrize("limit", [1, 2, 3])
def test_mt5_max_open_positions_accepts_only_one_to_three(limit):
    assert validate_mt5_max_open_positions(limit) == limit


@pytest.mark.parametrize("limit", [0, 4, 1.5, float("nan"), float("inf"), True, "invalid"])
def test_mt5_max_open_positions_rejects_out_of_range_values(limit):
    with pytest.raises(ValueError):
        validate_mt5_max_open_positions(limit)


def test_live_order_is_blocked_when_exness_account_is_at_saved_position_limit(monkeypatch):
    from unittest.mock import patch
    from app import mt5_execution

    device = {"device_id": "device-1"}
    state = {
        "execution_enabled": True,
        "auto_trade_enabled": False,
        "risk_percent": 0.5,
        "max_open_positions": 1,
        "snapshot": {
            "open_positions": 1,
            "position_items": [{"ticket": "123456", "symbol": "EURUSD"}],
        },
    }
    with (
        patch.object(mt5_execution, "_authorized_device", return_value=device),
        patch.object(mt5_execution, "database_configured", return_value=True),
        patch.object(mt5_execution, "_database_url", return_value="postgresql://test:test@localhost/test"),
        patch.object(mt5_execution, "execution_server_enabled", return_value=True),
        patch.object(mt5_execution, "_device_state", return_value=state) as device_state,
        patch.object(mt5_execution, "_terminal_ready"),
        patch.object(mt5_execution.psycopg, "connect") as connect,
    ):
        conn = connect.return_value.__enter__.return_value
        conn.execute.return_value.fetchone.return_value = {"n": 0}

        with pytest.raises(PermissionError, match="Maximum open positions reached"):
            mt5_execution.queue_open_order("paired-token", valid_order())

    device_state.assert_called_once()
    assert device_state.call_args.kwargs == {"for_update": True}


def test_live_execution_switches_are_off_by_default(monkeypatch):
    monkeypatch.delenv("MT5_EXECUTION_ENABLED", raising=False)
    monkeypatch.delenv("MT5_ALLOW_LIVE_TRADING", raising=False)

    assert execution_server_enabled() is False
    assert live_trading_server_enabled() is False


def test_live_execution_switches_require_explicit_environment_opt_in(monkeypatch):
    monkeypatch.setenv("MT5_EXECUTION_ENABLED", "true")
    monkeypatch.setenv("MT5_ALLOW_LIVE_TRADING", "1")

    assert execution_server_enabled() is True
    assert live_trading_server_enabled() is True



def test_open_command_uses_saved_mt5_risk_and_position_limits(monkeypatch):
    from unittest.mock import patch
    from app import mt5_execution

    device = {"device_id": "device-1"}
    state = {
        "execution_enabled": True,
        "auto_trade_enabled": False,
        "risk_percent": 2.5,
        "max_open_positions": 2,
        "snapshot": {"open_positions": 0, "position_items": []},
    }
    queued = {
        "command_id": "command-1",
        "action": "OPEN",
        "payload": {},
        "status": "PENDING",
        "result": None,
        "created_at": None,
    }
    with (
        patch.object(mt5_execution, "_authorized_device", return_value=device),
        patch.object(mt5_execution, "database_configured", return_value=True),
        patch.object(mt5_execution, "_database_url", return_value="postgresql://test:test@localhost/test"),
        patch.object(mt5_execution, "execution_server_enabled", return_value=True),
        patch.object(mt5_execution, "_device_state", return_value=state),
        patch.object(mt5_execution, "_terminal_ready"),
        patch.object(mt5_execution, "_enqueue", return_value=queued) as enqueue,
        patch.object(mt5_execution.psycopg, "connect") as connect,
    ):
        conn = connect.return_value.__enter__.return_value
        conn.execute.return_value.fetchone.side_effect = [{"n": 0}, None]

        result = mt5_execution.queue_open_order("paired-token", valid_order())

    assert result["accepted"] is True
    command_payload = enqueue.call_args.args[4]
    assert command_payload["risk_percent"] == 2.5
    assert command_payload["max_open_positions"] == 2


def test_close_request_remains_available_when_new_entries_are_disabled(monkeypatch):
    from datetime import datetime, timezone
    from unittest.mock import patch
    import uuid

    from app import mt5_execution

    device = {"device_id": "device-1"}
    state = {
        "execution_enabled": False,
        "snapshot": {
            "position_items": [{"ticket": "123456", "symbol": "XAUUSD"}],
        },
    }
    command_id = uuid.uuid4()
    returned = {
        "command_id": command_id,
        "action": "CLOSE",
        "payload": {"action": "CLOSE", "ticket": "123456", "symbol": "XAUUSD"},
        "status": "PENDING",
        "result": None,
        "created_at": datetime.now(timezone.utc),
    }

    with (
        patch.object(mt5_execution, "_authorized_device", return_value=device),
        patch.object(mt5_execution, "database_configured", return_value=True),
        patch.object(mt5_execution, "_database_url", return_value="postgresql://test:test@localhost/test"),
        patch.object(mt5_execution, "execution_server_enabled", return_value=True),
        patch.object(mt5_execution, "_device_state", return_value=state),
        patch.object(mt5_execution, "_terminal_ready"),
        patch.object(mt5_execution.psycopg, "connect") as connect,
    ):
        conn = connect.return_value.__enter__.return_value
        conn.execute.return_value.fetchone.return_value = returned

        result = mt5_execution.queue_close_order(
            "paired-token",
            "123456",
            "XAUUSD",
            "close-order-123",
        )

    assert result["accepted"] is True
    assert result["action"] == "CLOSE"
    assert result["status"] == "PENDING"


def test_real_account_requires_both_server_and_terminal_live_gates(monkeypatch):
    from datetime import datetime, timezone

    from app.mt5_execution import _terminal_ready

    state = {
        "last_seen_at": datetime.now(timezone.utc),
        "revoked_at": None,
        "snapshot": {
            "connected": True,
            "broker": "Exness",
            "server": "Exness-MT5Real",
            "account_type": "REAL",
            "order_execution_enabled": True,
            "allow_live_trading": True,
        },
    }
    monkeypatch.delenv("MT5_ALLOW_LIVE_TRADING", raising=False)
    with pytest.raises(PermissionError, match="disabled by the TradeSight server"):
        _terminal_ready(state)

    monkeypatch.setenv("MT5_ALLOW_LIVE_TRADING", "true")
    _terminal_ready(state)

def test_position_samples_use_psycopg_cursor_executemany(monkeypatch):
    from unittest.mock import patch

    from app import mt5_execution

    snapshot = {
        "position_items": [{
            "ticket": "123456",
            "symbol": "XAUUSDm",
            "type": "BUY",
            "price_current": 2320.25,
            "profit": 12.5,
            "swap": -0.5,
        }],
    }

    with (
        patch.object(mt5_execution, "database_configured", return_value=True),
        patch.object(mt5_execution, "_database_url", return_value="postgresql://test:test@localhost/test"),
        patch.object(mt5_execution.psycopg, "connect") as connect,
    ):
        connection = connect.return_value.__enter__.return_value
        cursor = connection.cursor.return_value.__enter__.return_value

        mt5_execution.record_position_samples("device-1", snapshot)

    cursor.executemany.assert_called_once()
    query, rows = cursor.executemany.call_args.args
    assert "INSERT INTO tradesight_mt5_position_samples" in query
    assert len(rows) == 1
    assert rows[0][:4] == ("device-1", "123456", "XAUUSDM", "BUY")
    assert rows[0][5:] == (2320.25, 12.5, -0.5)
    connection.execute.assert_called_once()
    connection.commit.assert_called_once()
