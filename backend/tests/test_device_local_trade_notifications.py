from pathlib import Path
import inspect


def test_setup_and_trade_alert_senders_do_not_use_remote_push():
    from app import push_notifications

    setup_source = inspect.getsource(push_notifications._send_setup_notification_once)
    trade_source = inspect.getsource(push_notifications._send_trade_outcome_notification_once)

    for source in (setup_source, trade_source):
        assert "_mark_notification_device_local_only" in source
        assert "send_to_devices" not in source
        assert "webpush(" not in source
        assert "DEVICE_LOCAL_ONLY" in source or "_mark_notification_device_local_only" in source


def test_device_local_only_marker_persists_terminal_delivery_state():
    from app.push_notifications import _mark_notification_device_local_only
    import json

    class FakeConnection:
        def __init__(self):
            self.calls = []

        def execute(self, sql, params):
            self.calls.append((sql, params))

    conn = FakeConnection()
    payload = {"type": "TRADE_OUTCOME", "event_type": "TP1"}
    _mark_notification_device_local_only(conn, "trade-outcome:501:TP1", payload)

    assert len(conn.calls) == 1
    sql, params = conn.calls[0]
    assert "remote_delivery_disabled_at=%s" in sql
    assert "WHERE event_key=%s AND remote_delivery_disabled_at IS NULL" in sql
    saved = json.loads(params[0])
    assert saved["delivery_mode"] == "DEVICE_LOCAL_ONLY"
    assert saved["remote_push"] == "DISABLED"
    assert payload.get("remote_push") is None
    assert params[2] == "trade-outcome:501:TP1"


def test_trade_outcome_retry_ignores_device_local_only_events():
    source = (Path(__file__).parents[1] / "app" / "push_notifications.py").read_text(encoding="utf-8")
    retry = source[source.index("def retry_pending_trade_outcome_notifications"):source.index("\ndef is_news_notification_eligible")]
    assert "remote_delivery_disabled_at IS NULL" in retry


def test_notification_store_migrates_remote_delivery_disabled_timestamp():
    source = (Path(__file__).parents[1] / "app" / "setup_history.py").read_text(encoding="utf-8")
    assert 'ALTER TABLE goldsight_notifications ADD COLUMN IF NOT EXISTS remote_delivery_disabled_at TIMESTAMPTZ' in source
