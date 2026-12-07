import pytest

from app.mt5_execution import _validate_open_payload


def valid_order(side="BUY"):
    if side == "BUY":
        entry, stop, targets = 3000.0, 2990.0, [3010.0, 3020.0, 3030.0, 3040.0]
    else:
        entry, stop, targets = 3000.0, 3010.0, [2990.0, 2980.0, 2970.0, 2960.0]
    return {
        "symbol": "XAUUSD",
        "side": side,
        "volume": 0.01,
        "entry": entry,
        "stop_loss": stop,
        "take_profits": targets,
        "timeframe": "15m",
        "signal_id": "V2:XAUUSD:15m:setup-123",
        "risk_percent": 0.5,
    }


@pytest.mark.parametrize("side", ["BUY", "SELL"])
def test_mt5_order_payload_accepts_valid_buy_and_sell_geometry(side):
    result = _validate_open_payload(valid_order(side))
    assert result["symbol"] == "XAUUSD"
    assert result["side"] == side
    assert result["volume"] == 0.01
    assert result["risk_percent"] == 0.5
    assert len(result["take_profits"]) == 4


def test_mt5_order_payload_accepts_three_target_legacy_signal():
    payload = valid_order()
    payload["take_profits"] = payload["take_profits"][:3]
    assert len(_validate_open_payload(payload)["take_profits"]) == 3


@pytest.mark.parametrize(
    "changes",
    [
        {"side": "HOLD"},
        {"symbol": "XAUUSD;DROP TABLE"},
        {"volume": 0},
        {"volume": True},
        {"entry": float("nan")},
        {"stop_loss": 3001.0},
        {"take_profits": [3010.0, 3009.0, 3030.0]},
        {"take_profits": [3010.0, 3020.0]},
        {"risk_percent": 5.01},
        {"risk_percent": True},
        {"signal_id": ""},
    ],
)
def test_mt5_order_payload_rejects_invalid_or_unsafe_values(changes):
    payload = valid_order()
    payload.update(changes)
    with pytest.raises(ValueError):
        _validate_open_payload(payload)


def test_mt5_sell_target_geometry_must_descend():
    payload = valid_order("SELL")
    payload["take_profits"] = [2990.0, 2980.0, 2995.0, 2960.0]
    with pytest.raises(ValueError, match="SELL levels"):
        _validate_open_payload(payload)
