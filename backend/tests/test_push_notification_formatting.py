from app.push_notifications import (
    _format_notification_price,
    _format_setup_notification_content,
    _trade_outcome_notification_content,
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


def test_setup_sent_notification_is_distinct_from_entry_triggered_notification():
    event = {
        "setup_id": 902,
        "signal_key": "EURUSD:15m:BUY:2026-12-08T12:00:00+00:00",
        "symbol": "EURUSD",
        "timeframe": "15m",
        "side": "BUY",
        "entry": 1.08500,
        "stop_loss": 1.08400,
        "event_type": "SETUP_SENT",
        "outcome_at": "2026-12-08T12:01:00+00:00",
    }

    event_key, title, body, payload = _trade_outcome_notification_content(event)

    assert event_key == "trade-outcome:902:SETUP_SENT"
    assert title == "EURUSD · BUY SETUP SENT · 15m"
    assert "saved to Setup History" in body
    assert "Entry 1.08500" in body
    assert payload["event_type"] == "SETUP_SENT"

    triggered = {
        **event,
        "event_type": "TRIGGERED",
        "trigger_price": 1.08500,
    }
    trigger_key, trigger_title, trigger_body, _ = _trade_outcome_notification_content(triggered)
    assert trigger_key == "trade-outcome:902:TRIGGERED"
    assert trigger_title == "EURUSD · BUY SETUP TRIGGERED · 15m"
    assert "entry triggered" in trigger_body


def test_vapid_service_status_detects_a_mismatched_public_private_key_pair(monkeypatch):
    import app.push_notifications as notifications

    monkeypatch.setenv("VAPID_PUBLIC_KEY", "public-test-key")
    monkeypatch.setenv("VAPID_PRIVATE_KEY", "private-test-key")
    monkeypatch.setenv("VAPID_CLAIMS_EMAIL", "mailto:alerts@example.com")
    monkeypatch.setattr(notifications, "database_configured", lambda: True)

    def mismatch():
        raise RuntimeError("VAPID_PUBLIC_KEY does not match VAPID_PRIVATE_KEY.")

    monkeypatch.setattr(notifications, "_load_vapid_key", mismatch)
    status = notifications.service_status()

    assert status["checks"]["public_key"] is True
    assert status["checks"]["private_key"] is True
    assert status["checks"]["private_public_key_match"] is False
    assert status["enabled"] is False
    assert "private-test-key" not in str(status)
    assert "alerts@example.com" not in str(status)


def test_vapid_service_status_accepts_only_a_matching_key_pair(monkeypatch):
    import app.push_notifications as notifications

    monkeypatch.setenv("VAPID_PUBLIC_KEY", "public-test-key")
    monkeypatch.setenv("VAPID_PRIVATE_KEY", "private-test-key")
    monkeypatch.setenv("VAPID_CLAIMS_EMAIL", "mailto:alerts@example.com")
    monkeypatch.setattr(notifications, "database_configured", lambda: True)
    monkeypatch.setattr(notifications, "_load_vapid_key", lambda: object())

    status = notifications.service_status()

    assert status["checks"]["private_public_key_match"] is True
    assert status["checks"]["claims_email"] is True
    assert status["enabled"] is status["checks"]["delivery_library"]
