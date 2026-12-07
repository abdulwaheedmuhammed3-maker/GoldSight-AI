import pytest

from app.mt5_execution import (
    _validate_open_payload,
    execution_server_enabled,
    live_trading_server_enabled,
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
