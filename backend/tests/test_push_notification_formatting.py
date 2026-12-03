from app.push_notifications import (
    _format_notification_price,
    _format_setup_notification_content,
    classify_order_type,
    is_high_quality_setup,
)


def test_notification_price_precision_matches_instrument():
    assert _format_notification_price("XAUUSD", 3972.256035714286) == "3,972.26"
    assert _format_notification_price("BTCUSD", 67234.987654) == "67,234.99"
    assert _format_notification_price("EURUSD", 1.08456789) == "1.08457"
    assert _format_notification_price("GBPUSD", 1.27123456) == "1.27123"
    assert _format_notification_price("USDJPY", 150.123456) == "150.123"
    assert _format_notification_price("GBPJPY", 190.123456) == "190.123"


def test_missing_or_invalid_notification_price_is_safe():
    assert _format_notification_price("XAUUSD", None) == "—"
    assert _format_notification_price("XAUUSD", "not-a-price") == "—"


def test_setup_notification_hides_internal_confidence_percentage():
    title, body = _format_setup_notification_content(
        "XAUUSD", "SELL LIMIT", "4H", 4200.0, 4210.0, [4190.0, 4180.0, 4170.0],
    )

    assert title == "XAU · SELL LIMIT · 4H"
    assert "Entry 4,200.00" in body
    assert "SL 4,210.00" in body
    assert "TP1 4,190.00" in body
    assert "%" not in title + body
    assert "CONFIDENCE" not in (title + body).upper()


def test_tp4_outcome_notification_is_supported():
    from app.push_notifications import _trade_outcome_notification_content

    event = {
        "setup_id": 42, "symbol": "XAUUSD", "timeframe": "4h", "side": "SELL",
        "event_type": "TP4", "target_number": 4, "target_price": 3900.0,
        "entry": 4000.0, "stop_loss": 4025.0,
    }
    event_key, title, body, payload = _trade_outcome_notification_content(event)

    assert event_key == "trade-outcome:42:TP4"
    assert "TP4 HIT" in title
    assert "reached TP4" in body
    assert payload["target_price"] == 3900.0


def test_order_type_classifies_limit_and_stop_from_quote():
    assert classify_order_type("BUY", 100.0, 101.0) == "BUY LIMIT"
    assert classify_order_type("BUY", 102.0, 101.0) == "BUY STOP"
    assert classify_order_type("SELL", 102.0, 101.0) == "SELL LIMIT"
    assert classify_order_type("SELL", 100.0, 101.0) == "SELL STOP"
    assert classify_order_type("BUY", 101.0, 101.0) == "BUY MARKET"


def test_order_type_handles_missing_or_nonfinite_quote_safely():
    assert classify_order_type("SELL", 100.0, None) == "SELL MARKET"
    assert classify_order_type("BUY", 100.0, float("nan")) == "BUY MARKET"


def test_high_quality_setup_filter_reduces_push_volume():
    assert is_high_quality_setup({"confidence": 80, "rr": [1.5, 2.0, 3.0]})
    assert not is_high_quality_setup({"confidence": 79, "rr": [2.0, 3.0]})
    assert not is_high_quality_setup({"confidence": 90, "rr": [1.4, 2.0]})
    assert not is_high_quality_setup({"confidence": None, "rr": [2.0]})


def test_setup_push_delivery_uses_event_scoped_session_lock(monkeypatch):
    import app.push_notifications as notifications

    calls = []

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, query, params):
            calls.append((query, params))

        def commit(self):
            calls.append(("commit", None))

    monkeypatch.setattr(notifications, "database_configured", lambda: True)
    monkeypatch.setattr(notifications, "_database_url", lambda: "postgresql://test")
    monkeypatch.setattr(notifications.psycopg, "connect", lambda *args, **kwargs: FakeConnection())
    monkeypatch.setattr(notifications, "_send_setup_notification_once", lambda *args: 3)

    result = notifications.send_setup_notification(
        "XAUUSD", "15M", {"status": "BUY", "signal_time": "2026-11-02T10:00:00Z"}
    )

    assert result == 3
    assert "pg_advisory_lock" in calls[0][0]
    assert "pg_advisory_unlock" in calls[-2][0]
    assert calls[0][1] == calls[-2][1]
