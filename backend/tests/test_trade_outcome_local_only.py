import json


def test_trade_outcome_events_are_persisted_without_remote_push(monkeypatch):
    from app import push_notifications

    statements = []

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            statements.append((sql, params))

        def commit(self):
            statements.append(("COMMIT", None))

    monkeypatch.setattr(push_notifications, "database_configured", lambda: True)
    monkeypatch.setattr(push_notifications, "_database_url", lambda: "postgresql://test")
    monkeypatch.setattr(
        push_notifications.psycopg,
        "connect",
        lambda *args, **kwargs: FakeConnection(),
    )

    sent = push_notifications._send_trade_outcome_notification_once({
        "setup_id": 501,
        "signal_key": "XAUUSD:15m:BUY:2026-12-11T14:00:00+00:00",
        "symbol": "XAUUSD",
        "timeframe": "15m",
        "side": "BUY",
        "event_type": "TP1",
        "entry": 4000.0,
        "stop_loss": 3990.0,
        "target_price": 4010.0,
    })

    assert sent == 0
    inserts = [(sql, params) for sql, params in statements if "INSERT INTO goldsight_notifications" in sql]
    assert len(inserts) == 1
    payload = json.loads(inserts[0][1][3])
    assert payload["delivery_mode"] == "DEVICE_LOCAL_ONLY"
    assert payload["remote_push_suppressed"] is True
    assert payload["event_type"] == "TP1"


def test_legacy_trade_outcome_retry_queue_is_disabled(monkeypatch):
    from app import push_notifications

    monkeypatch.setattr(push_notifications, "database_configured", lambda: True)

    def unexpected_database_access(*args, **kwargs):
        raise AssertionError("Disabled remote trade retries must not read or send old server alerts.")

    monkeypatch.setattr(push_notifications.psycopg, "connect", unexpected_database_access)
    assert push_notifications.retry_pending_trade_outcome_notifications() == 0
    assert push_notifications.retry_pending_trade_outcome_notifications(limit=100) == 0


def test_trade_outcome_content_is_still_persistable_for_history():
    from app.push_notifications import _trade_outcome_notification_content

    event_key, title, body, payload = _trade_outcome_notification_content({
        "setup_id": 905,
        "symbol": "EURUSD",
        "timeframe": "1h",
        "side": "SELL",
        "event_type": "SL",
        "entry": 1.1,
        "stop_loss": 1.11,
    })

    assert event_key == "trade-outcome:905:SL"
    assert "EURUSD" in title
    assert "Stop" not in title
    assert "EURUSD" in body
    assert payload["type"] == "TRADE_OUTCOME"
