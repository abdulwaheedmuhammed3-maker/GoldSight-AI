from app.push_notifications import _trade_outcome_notification_content


def test_setup_active_notification_is_distinct_from_detected_and_tp_events():
    event = {
        "setup_id": 42,
        "signal_key": "XAUUSD:15m:BUY:2026-12-04T11:00:00+00:00",
        "symbol": "XAUUSD",
        "timeframe": "15m",
        "side": "BUY",
        "entry": 4000.0,
        "stop_loss": 3990.0,
        "take_profits": [4010.0, 4020.0, 4030.0, 4040.0],
        "event_type": "ACTIVE",
        "outcome_at": "2026-12-04T12:00:00+00:00",
    }

    event_key, title, body, payload = _trade_outcome_notification_content(event)

    assert event_key == "trade-outcome:42:ACTIVE"
    assert "SETUP ACTIVE" in title
    assert "entry reached at 4,000.00" in body
    assert "SL 3,990.00" in body
    assert payload["event_type"] == "ACTIVE"
