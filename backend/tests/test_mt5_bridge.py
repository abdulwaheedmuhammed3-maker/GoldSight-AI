import math

import pytest

from app.mt5_bridge import _safe_snapshot


def base_payload():
    return {
        "broker": "Example Broker",
        "server": "Example-Server",
        "account_type": "DEMO",
        "account_login": "123456",
        "account_currency": "USD",
        "leverage": 500,
        "terminal": "MetaTrader 5",
        "terminal_build": "5000",
        "connected": True,
        "open_positions": 1,
    }


def test_snapshot_accepts_and_preserves_position_and_closing_deal_records():
    payload = base_payload()
    payload["position_items"] = [{
        "ticket": "1001", "symbol": "XAUUSD", "type": "BUY",
        "volume": 0.1, "price_open": 2300.0, "price_current": 2305.0,
        "stop_loss": 2290.0, "take_profit": 2320.0,
        "profit": 50.0, "swap": -1.0, "time": 1760000000,
    }]
    payload["recent_closed_trades"] = [{
        "ticket": "2001", "symbol": "EURUSD", "type": "SELL",
        "volume": 0.2, "price": 1.08, "profit": 12.0,
        "swap": -0.5, "commission": -1.0, "time": 1760000100,
    }]

    snapshot = _safe_snapshot(payload)

    assert snapshot["position_items"][0]["ticket"] == "1001"
    assert snapshot["position_items"][0]["profit"] == 50.0
    assert snapshot["recent_closed_trades"][0]["commission"] == -1.0
    assert "balance" not in snapshot


@pytest.mark.parametrize("field,value", [
    ("open_positions", True),
    ("open_positions", -1),
    ("open_positions", 100001),
    ("connected", "true"),
])
def test_snapshot_rejects_invalid_top_level_fields(field, value):
    payload = base_payload()
    payload[field] = value
    with pytest.raises(ValueError):
        _safe_snapshot(payload)


@pytest.mark.parametrize("field,value", [
    ("position_items", {}),
    ("position_items", "not-a-list"),
    ("recent_closed_trades", [None]),
    ("position_items", [{"volume": True}]),
    ("position_items", [{"price_open": "2300"}]),
    ("recent_closed_trades", [{"profit": float("nan")}]),
    ("recent_closed_trades", [{"commission": float("inf")}]),
    ("position_items", [{"time": 1e16}]),
])
def test_snapshot_rejects_malformed_trade_records(field, value):
    payload = base_payload()
    payload[field] = value
    with pytest.raises(ValueError):
        _safe_snapshot(payload)


@pytest.mark.parametrize("field", ["position_items", "recent_closed_trades"])
def test_snapshot_caps_each_record_collection_at_50(field):
    payload = base_payload()
    payload[field] = [{} for _ in range(51)]
    with pytest.raises(ValueError, match="at most 50"):
        _safe_snapshot(payload)


def test_snapshot_defaults_missing_record_collections_to_empty_lists():
    snapshot = _safe_snapshot(base_payload())
    assert snapshot["position_items"] == []
    assert snapshot["recent_closed_trades"] == []


def test_snapshot_preserves_explicit_disconnected_terminal_state():
    payload = base_payload()
    payload["connected"] = False

    snapshot = _safe_snapshot(payload)

    assert snapshot["connected"] is False


def test_snapshot_rejects_boolean_and_non_finite_account_totals():
    for value in (True, math.nan, math.inf, -math.inf):
        payload = base_payload()
        payload["balance"] = value
        with pytest.raises(ValueError):
            _safe_snapshot(payload)


def test_pair_device_rejects_non_text_device_name_before_database_access(monkeypatch):
    from app.mt5_bridge import pair_device

    admin_key = "a" * 32
    monkeypatch.setenv("MT5_BRIDGE_ADMIN_KEY", admin_key)
    with pytest.raises(ValueError, match="Device name must be text"):
        pair_device(admin_key, 123)



@pytest.mark.parametrize("account_type", ["CONTEST", ""])
def test_snapshot_rejects_unsupported_account_types(account_type):
    payload = base_payload()
    payload["account_type"] = account_type

    with pytest.raises(ValueError, match="DEMO or REAL"):
        _safe_snapshot(payload)


def test_snapshot_requires_account_type_text():
    payload = base_payload()
    payload.pop("account_type")

    with pytest.raises(ValueError, match="DEMO or REAL"):
        _safe_snapshot(payload)



def test_snapshot_accepts_real_exness_account_for_telemetry_without_arming_orders(monkeypatch):
    from app.mt5_bridge import _safe_snapshot

    monkeypatch.delenv("MT5_ALLOW_LIVE_TRADING", raising=False)
    payload = base_payload()
    payload.update({
        "account_type": "REAL",
        "broker": "Exness",
        "server": "Exness-MT5Real",
        "allow_live_trading": False,
        "order_execution_enabled": False,
    })

    snapshot = _safe_snapshot(payload)

    assert snapshot["account_type"] == "REAL"
    assert snapshot["allow_live_trading"] is False
    assert snapshot["order_execution_enabled"] is False


def test_snapshot_rejects_real_account_from_non_exness_broker():
    payload = base_payload()
    payload.update({
        "account_type": "REAL",
        "broker": "Other Broker",
        "server": "Other-Real",
    })

    with pytest.raises(ValueError, match="Exness"):
        _safe_snapshot(payload)


@pytest.mark.parametrize("execution_enabled", [False, True])
def test_record_heartbeat_returns_validated_execution_state(
    monkeypatch, execution_enabled
):
    from unittest.mock import patch

    from app import mt5_bridge

    payload = base_payload()
    payload.update({
        "order_execution_enabled": execution_enabled,
        "position_items": [],
        "recent_closed_trades": [],
    })

    monkeypatch.setattr(
        mt5_bridge,
        "_device_for_token",
        lambda token: {"device_id": "device-1", "device_name": "Exness MT5"},
    )
    monkeypatch.setattr(
        mt5_bridge,
        "_database_url",
        lambda: "postgresql://test:test@localhost/test",
    )

    with (
        patch.object(mt5_bridge.psycopg, "connect") as connect,
        patch("app.mt5_execution.record_position_samples") as record_samples,
    ):
        connection = connect.return_value.__enter__.return_value
        connection.execute.return_value.rowcount = 1

        result = mt5_bridge.record_heartbeat("paired-token", payload)

    assert result == {
        "status": "received",
        "device_id": "device-1",
        "read_only": not execution_enabled,
        "order_execution_enabled": execution_enabled,
    }
    record_samples.assert_called_once()
    connection.commit.assert_called_once()
