from app.push_notifications import _trade_outcome_notification_content


def test_setup_entry_activation_is_not_a_notification_event():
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

    try:
        _trade_outcome_notification_content(event)
    except ValueError as exc:
        assert "TP/SL" in str(exc)
    else:
        raise AssertionError("Entry activation must not create a push notification.")



def test_tp3_and_stop_loss_outcomes_remain_the_only_trade_outcome_alerts():
    base = {
        "setup_id": 42,
        "symbol": "XAUUSD",
        "timeframe": "15m",
        "side": "BUY",
        "entry": 4000.0,
        "stop_loss": 3990.0,
        "take_profits": [4010.0, 4020.0, 4030.0, 4040.0],
    }
    tp3 = {
        **base,
        "event_type": "TP3",
        "target_price": 4030.0,
    }
    stop = {
        **base,
        "event_type": "SL",
    }

    _, tp3_title, tp3_body, _ = _trade_outcome_notification_content(tp3)
    _, sl_title, sl_body, _ = _trade_outcome_notification_content(stop)

    assert "TP3 HIT" in tp3_title
    assert "4,030.00" in tp3_body
    assert "STOP" not in tp3_body.upper()
    assert "SL HIT" in sl_title
    assert "3,990.00" in sl_body
    assert "observed" not in (tp3_title + tp3_body + sl_title + sl_body).lower()
