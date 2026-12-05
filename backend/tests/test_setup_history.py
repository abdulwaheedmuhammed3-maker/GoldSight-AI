from datetime import datetime, timedelta, timezone

from app.setup_history import record_setup, _target_reached_before_entry


def _valid_market():
    return {
        "status": "LIVE",
        "provider": "Test provider",
        "signal": {
            "status": "BUY",
            "signal_fresh": True,
            "signal_time": datetime.now(timezone.utc).isoformat(),
            "entry": 4000.0,
            "stop_loss": 3990.0,
            "take_profits": [4010.0, 4020.0, 4030.0],
            "rr": [1.0, 2.0, 3.0],
            "confidence": 76,
            "trend": "BULLISH",
            "reasons": ["Confirmed candle and trend alignment."],
            "invalidation": "Close below structure.",
        },
    }


def test_no_setup_is_not_recorded(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://invalid")
    market = _valid_market()
    market["signal"]["status"] = "NO SETUP"
    assert record_setup("XAUUSD", "15m", market) is False


def test_stale_setup_is_not_recorded(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://invalid")
    market = _valid_market()
    market["signal"]["signal_fresh"] = False
    assert record_setup("XAUUSD", "15m", market) is False


def test_offline_market_is_not_recorded(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://invalid")
    market = _valid_market()
    market["status"] = "OFFLINE"
    assert record_setup("XAUUSD", "15m", market) is False


def test_distinct_timeframe_setups_are_not_blocked_by_symbol_cooldown(monkeypatch):
    import app.setup_history as history
    import app.push_notifications as notifications

    monkeypatch.setenv("DATABASE_URL", "postgresql://test")
    statements = []
    inserted_ids = iter([(101,), (102,)])

    class FakeResult:
        def __init__(self, row):
            self.row = row

        def fetchone(self):
            return self.row

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            statements.append((sql, params))
            if "INSERT INTO goldsight_setup_history" in sql:
                return FakeResult(next(inserted_ids))
            return FakeResult(None)

        def commit(self):
            statements.append(("COMMIT", None))

    class FakePool:
        def connection(self):
            return FakeConnection()

    monkeypatch.setattr(history, "_get_pool", lambda: FakePool())
    monkeypatch.setattr(notifications, "classify_order_type", lambda *args: "MARKET")
    monkeypatch.setattr(notifications, "send_setup_notification", lambda *args, **kwargs: None)

    five_minute = _valid_market()
    fifteen_minute = _valid_market()
    # Same instrument and side, but independent timeframe setups.
    fifteen_minute["signal"]["signal_time"] = five_minute["signal"]["signal_time"]

    assert record_setup("XAUUSD", "5m", five_minute) is True
    assert record_setup("XAUUSD", "15m", fifteen_minute) is True

    inserts = [item for item in statements if "INSERT INTO goldsight_setup_history" in item[0]]
    assert len(inserts) == 2
    assert all("ON CONFLICT (signal_key) DO NOTHING" in sql for sql, _ in inserts)
    signal_keys = [params[0] for _, params in inserts]
    assert signal_keys[0] != signal_keys[1]
    assert ":5m:" in signal_keys[0]
    assert ":15m:" in signal_keys[1]

    # Each confirmed setup and its retryable notification outbox row are
    # written on the same connection before that transaction commits.
    outbox_inserts = [item for item in statements if "INSERT INTO goldsight_notifications" in item[0]]
    assert len(outbox_inserts) == 2
    assert [params[0] for _, params in outbox_inserts] == [
        f"XAUUSD:5m:BUY:MARKET:{five_minute['signal']['signal_time']}",
        f"XAUUSD:15m:BUY:MARKET:{fifteen_minute['signal']['signal_time']}",
    ]
    for index, statement in enumerate(statements):
        if "INSERT INTO goldsight_setup_history" in statement[0]:
            assert "INSERT INTO goldsight_notifications" in statements[index + 1][0]
            assert statements[index + 2][0] == "COMMIT"


def test_buy_target_before_entry_voids_missed_setup():
    assert _target_reached_before_entry("BUY", 4010.0, 4035.0, 4000.0, [4020.0, 4030.0])


def test_sell_target_before_entry_voids_missed_setup():
    assert _target_reached_before_entry("SELL", 3965.0, 3990.0, 4000.0, [3980.0, 3970.0])


def test_target_touch_in_candle_that_also_touches_entry_is_not_pre_entry():
    assert not _target_reached_before_entry("BUY", 3995.0, 4025.0, 4000.0, [4020.0])
    assert not _target_reached_before_entry("SELL", 3975.0, 4005.0, 4000.0, [3980.0])


def test_no_target_touch_before_entry():
    assert not _target_reached_before_entry("BUY", 4005.0, 4015.0, 4000.0, [4020.0])
    assert not _target_reached_before_entry("SELL", 3985.0, 3995.0, 4000.0, [3980.0])



def test_buy_same_candle_target_and_stop_keeps_sl_and_target_touches():
    from app.setup_history import _same_candle_outcome

    status, price, touched = _same_candle_outcome(
        "BUY", low=3988.0, high=4025.0, stop=3990.0,
        targets=[4010.0, 4020.0, 4030.0],
    )
    assert status == "SL_HIT"
    assert price == 3990.0
    assert touched == [0, 1]


def test_sell_same_candle_target_and_stop_keeps_sl_and_target_touches():
    from app.setup_history import _same_candle_outcome

    status, price, touched = _same_candle_outcome(
        "SELL", low=3975.0, high=4012.0, stop=4010.0,
        targets=[3990.0, 3980.0, 3970.0],
    )
    assert status == "SL_HIT"
    assert price == 4010.0
    assert touched == [0, 1]


def test_stop_without_target_still_records_sl():
    from app.setup_history import _same_candle_outcome

    status, price, touched = _same_candle_outcome(
        "BUY", low=3988.0, high=4005.0, stop=3990.0,
        targets=[4010.0, 4020.0, 4030.0],
    )
    assert status == "SL_HIT"
    assert price == 3990.0
    assert touched == []



def test_buy_partial_target_and_stop_collision_records_tp_and_sl():
    from app.setup_history import _same_candle_outcome

    status, price, touched = _same_candle_outcome(
        "BUY", low=3988.0, high=4015.0, stop=3990.0,
        targets=[4010.0, 4020.0, 4030.0],
    )
    assert status == "SL_HIT"
    assert price == 3990.0
    assert touched == [0]


def test_sell_partial_target_and_stop_collision_records_tp_and_sl():
    from app.setup_history import _same_candle_outcome

    status, price, touched = _same_candle_outcome(
        "SELL", low=3985.0, high=4012.0, stop=4010.0,
        targets=[3990.0, 3980.0, 3970.0],
    )
    assert status == "SL_HIT"
    assert price == 4010.0
    assert touched == [0]


def test_all_targets_touched_records_final_target_and_complete_progression():
    from app.setup_history import _same_candle_outcome

    status, price, touched = _same_candle_outcome(
        "BUY", low=3995.0, high=4045.0, stop=3990.0,
        targets=[4010.0, 4020.0, 4030.0, 4040.0],
    )
    assert status == "TP4_HIT"
    assert price == 4040.0
    assert touched == [0, 1, 2, 3]



def test_prior_tp1_then_later_sl_keeps_tp1_outcome():
    from app.setup_history import _preserve_tp_outcome_after_stop

    stop_stamp = datetime(2026, 11, 5, 10, 0, tzinfo=timezone.utc)
    tp_stamp = datetime(2026, 11, 5, 9, 0, tzinfo=timezone.utc)
    assert _preserve_tp_outcome_after_stop(
        "SL_HIT", 3990.0, stop_stamp, {0}, [4010.0, 4020.0, 4030.0], tp_stamp
    ) == ("TP1_HIT", 4010.0, tp_stamp)


def test_prior_tp2_then_later_sl_keeps_tp2_outcome():
    from app.setup_history import _preserve_tp_outcome_after_stop

    stop_stamp = datetime(2026, 11, 5, 10, 0, tzinfo=timezone.utc)
    tp_stamp = datetime(2026, 11, 5, 9, 30, tzinfo=timezone.utc)
    assert _preserve_tp_outcome_after_stop(
        "SL_HIT", 3990.0, stop_stamp, {0, 1}, [4010.0, 4020.0, 4030.0], tp_stamp
    ) == ("TP2_HIT", 4020.0, tp_stamp)


def test_sl_without_any_tp_keeps_sl_outcome():
    from app.setup_history import _preserve_tp_outcome_after_stop

    stop_stamp = datetime(2026, 11, 5, 10, 0, tzinfo=timezone.utc)
    assert _preserve_tp_outcome_after_stop(
        "SL_HIT", 3990.0, stop_stamp, set(), [4010.0, 4020.0, 4030.0], None
    ) == ("SL_HIT", 3990.0, stop_stamp)



def test_new_outcome_events_only_emit_each_target_once_and_keep_sl_independent():
    from app.setup_history import _new_outcome_events

    assert _new_outcome_events(set(), [0, 1], False) == [("TP", 1), ("TP", 2)]
    assert _new_outcome_events({0, 1}, [0, 1, 2], False) == [("TP", 3)]
    assert _new_outcome_events({0}, [], True) == [("SL", None)]
    # A same-candle collision emits each touched TP and the independent SL event.
    assert _new_outcome_events(set(), [0, 1], True) == [
        ("TP", 1), ("TP", 2), ("SL", None)
    ]

def test_same_candle_tp_then_sl_records_highest_tp_and_keeps_sl_event():
    from app.setup_history import _same_candle_outcome, _preserve_tp_outcome_after_stop, _new_outcome_events

    targets = [4010.0, 4020.0, 4030.0]
    stamp = datetime(2026, 11, 5, 10, 0, tzinfo=timezone.utc)
    status, price, touched = _same_candle_outcome(
        "BUY", low=3988.0, high=4025.0, stop=3990.0, targets=targets,
    )
    assert status == "SL_HIT"
    assert touched == [0, 1]
    assert _new_outcome_events(set(), touched, status == "SL_HIT") == [
        ("TP", 1), ("TP", 2), ("SL", None)
    ]
    assert _preserve_tp_outcome_after_stop(
        status, price, stamp, set(touched), targets, stamp,
    ) == ("TP2_HIT", 4020.0, stamp)


def test_same_candle_sl_without_target_remains_sl_and_emits_no_tp():
    from app.setup_history import _same_candle_outcome, _preserve_tp_outcome_after_stop

    stamp = datetime(2026, 11, 5, 10, 0, tzinfo=timezone.utc)
    targets = [4010.0, 4020.0, 4030.0]
    status, price, touched = _same_candle_outcome(
        "BUY", low=3988.0, high=4005.0, stop=3990.0, targets=targets,
    )
    assert touched == []
    assert _preserve_tp_outcome_after_stop(
        status, price, stamp, set(touched), targets, None,
    ) == ("SL_HIT", 3990.0, stamp)

def test_import_local_setup_snapshot_is_deduplicated_and_preserves_outcome_progress(monkeypatch):
    import app.setup_history as history

    monkeypatch.setenv("DATABASE_URL", "postgresql://test")
    statements = []

    class FakeResult:
        def fetchone(self):
            return (501,)

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            statements.append((sql, params))
            return FakeResult()

        def commit(self):
            statements.append(("COMMIT", None))

    monkeypatch.setattr(history.psycopg, "connect", lambda *args, **kwargs: FakeConnection())
    record = {
        "symbol": "XAUUSD",
        "tf": "5m",
        "side": "BUY",
        "time": "2026-11-27T12:10:00+01:00",
        "candleTime": "2026-11-27T11:55:00Z",
        "entry": 4000.0,
        "stop_loss": 3990.0,
        "take_profits": [4010.0, 4020.0, 4030.0],
        "rr": [1.0, 2.0, 3.0],
        "confidence": 82,
        "trend": "BULLISH",
        "reasons": ["Confirmed structure break."],
        "invalidation": "Close below support.",
        "provider": "Test provider",
        "status": "TP2_HIT",
        "outcomeAt": "2026-11-27T12:05:00Z",
        "outcomePrice": 4020.0,
        "enteredAt": "2026-11-27T12:00:00Z",
        "reachedTarget": 2,
        "targetsHit": [0, 1],
    }

    result = history.import_local_setups([record, {"symbol": "bad symbol"}])

    assert result == {"received": 2, "saved_or_updated": 1, "skipped": 1}
    insert = next(item for item in statements if "INSERT INTO goldsight_setup_history" in item[0])
    sql, params = insert
    assert "ON CONFLICT (signal_key) DO UPDATE" in sql
    assert "targets_hit =" in sql
    assert params[0] == "XAUUSD:5m:BUY:2026-11-27T11:55:00+00:00"
    assert params[15] == "TP2_HIT"
    assert params[21] == 2
    assert params[22] == "[0, 1]"
    assert statements[-1][0] == "COMMIT"


def test_import_local_setup_snapshot_requires_persistent_database(monkeypatch):
    import pytest
    from app.setup_history import import_local_setups

    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="Persistent setup history is not configured"):
        import_local_setups([])



def test_tp_touch_before_or_with_sl_keeps_tp_history_and_records_sl_event():
    from app.setup_history import (
        _new_outcome_events,
        _preserve_tp_outcome_after_stop,
        _same_candle_outcome,
    )

    stamp = datetime(2026, 12, 3, 10, 0, tzinfo=timezone.utc)
    cases = [
        ("BUY", 3988.0, 4025.0, 3990.0, [4010.0, 4020.0, 4030.0], "TP2_HIT", 4020.0),
        ("SELL", 3975.0, 4012.0, 4010.0, [3990.0, 3980.0, 3970.0], "TP2_HIT", 3980.0),
    ]

    for side, low, high, stop, targets, expected_status, expected_price in cases:
        candle_status, candle_price, touched = _same_candle_outcome(
            side, low=low, high=high, stop=stop, targets=targets,
        )
        stop_was_hit = candle_status == "SL_HIT"
        events = _new_outcome_events(set(), touched, stop_was_hit)
        final_status, final_price, final_stamp = _preserve_tp_outcome_after_stop(
            candle_status, candle_price, stamp, set(touched), targets, stamp,
        )

        assert final_status == expected_status
        assert final_price == expected_price
        assert final_stamp == stamp
        assert events == [("TP", 1), ("TP", 2), ("SL", None)]


def test_database_pool_capacity_is_configurable_but_bounded(monkeypatch):
    from app.setup_history import _database_pool_settings

    monkeypatch.delenv("TRADESIGHT_DB_POOL_MAX_SIZE", raising=False)
    monkeypatch.delenv("TRADESIGHT_DB_POOL_TIMEOUT_SECONDS", raising=False)
    assert _database_pool_settings() == (6, 20.0)

    monkeypatch.setenv("TRADESIGHT_DB_POOL_MAX_SIZE", "99")
    monkeypatch.setenv("TRADESIGHT_DB_POOL_TIMEOUT_SECONDS", "90")
    assert _database_pool_settings() == (10, 30.0)

    monkeypatch.setenv("TRADESIGHT_DB_POOL_MAX_SIZE", "1")
    monkeypatch.setenv("TRADESIGHT_DB_POOL_TIMEOUT_SECONDS", "1")
    assert _database_pool_settings() == (4, 10.0)



def test_setup_activation_event_only_emits_on_detected_to_active_transition():
    from app.setup_history import _setup_activation_notification_event

    entered_at = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
    row = {
        "id": 42,
        "side": "BUY",
        "signal_time": datetime(2026, 12, 4, 11, 0, tzinfo=timezone.utc),
        "entry": 4000.0,
        "stop_loss": 3990.0,
        "take_profits": [4010.0, 4020.0],
        "status": "DETECTED",
    }

    event = _setup_activation_notification_event(row, "XAUUSD", "15m", entered_at)
    assert event is not None
    assert event["event_type"] == "ACTIVE"
    assert event["setup_id"] == 42
    assert event["entry"] == 4000.0
    assert event["outcome_at"] == entered_at.isoformat()

    assert _setup_activation_notification_event(row, "XAUUSD", "15m", None) is None
    already_active = {**row, "status": "ACTIVE"}
    assert _setup_activation_notification_event(already_active, "XAUUSD", "15m", entered_at) is None


def _quote_outcome_row(**overrides):
    base = {
        "id": 701,
        "symbol": "XAUUSD",
        "timeframe": "5m",
        "side": "BUY",
        "signal_time": datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc),
        "entry": 4000.0,
        "stop_loss": 3990.0,
        "take_profits": [4010.0, 4020.0, 4030.0, 4040.0],
        "provider": "Exness Trader API",
        "status": "DETECTED",
        "outcome_at": None,
        "outcome_price": None,
        "entered_at": None,
        "reached_target": None,
        "targets_hit": [],
        "last_quote_at": None,
    }
    base.update(overrides)
    return base


def _outcome_quote(stamp, bid, ask, **overrides):
    quote = {
        "symbol": "XAUUSD",
        "provider": "Exness Trader API · tick feed",
        "status": "LIVE",
        "quote_type": "broker_quote",
        "bid": bid,
        "ask": ask,
        "price": (bid + ask) / 2,
        "updated_at": stamp.isoformat(),
    }
    quote.update(overrides)
    return quote


def test_live_quote_activates_buy_setup_only_after_executable_entry_crossing():
    from app.setup_history import _evaluate_setup_quote_row, _validated_outcome_quote

    now = datetime.now(timezone.utc)
    signal_time = now - timedelta(minutes=2)
    previous_time = now - timedelta(seconds=20)
    current_time = now - timedelta(seconds=10)
    row = _quote_outcome_row(signal_time=signal_time)
    previous = _outcome_quote(previous_time, 4000.2, 4000.4)
    current = _outcome_quote(current_time, 3999.8, 3999.9)
    validated = _validated_outcome_quote("XAUUSD", current)

    result = _evaluate_setup_quote_row(row, validated, previous)

    assert result is not None
    assert result["status"] == "ACTIVE"
    assert result["entered_at"] == current_time
    assert [event["event_type"] for event in result["events"]] == ["ACTIVE"]


def test_live_quote_uses_bid_for_buy_take_profit_and_emits_each_crossed_target():
    from app.setup_history import _evaluate_setup_quote_row, _validated_outcome_quote

    now = datetime.now(timezone.utc)
    signal_time = now - timedelta(minutes=2)
    quote_time = now - timedelta(seconds=10)
    row = _quote_outcome_row(
        signal_time=signal_time,
        status="ACTIVE",
        entered_at=now - timedelta(minutes=1),
        last_quote_at=now - timedelta(minutes=1),
    )
    quote = _validated_outcome_quote(
        "XAUUSD", _outcome_quote(quote_time, 4020.2, 4020.4)
    )

    result = _evaluate_setup_quote_row(row, quote)

    assert result is not None
    assert result["status"] == "TP2_HIT"
    assert result["targets_hit"] == [0, 1]
    assert [event["event_type"] for event in result["events"]] == ["TP1", "TP2"]
    assert all(event["observed_price"] == 4020.2 for event in result["events"])


def test_live_quote_uses_ask_for_sell_take_profit_and_bid_for_entry():
    from app.setup_history import _evaluate_setup_quote_row, _validated_outcome_quote

    now = datetime.now(timezone.utc)
    signal_time = now - timedelta(minutes=2)
    previous_time = now - timedelta(seconds=20)
    entry_time = now - timedelta(seconds=10)
    row = _quote_outcome_row(
        side="SELL",
        entry=4000.0,
        stop_loss=4010.0,
        take_profits=[3990.0, 3980.0, 3970.0, 3960.0],
        signal_time=signal_time,
        provider="OANDA v20 API",
    )
    previous = {
        **_outcome_quote(previous_time, 3999.0, 3999.2),
        "provider": "OANDA v20 API · pricing feed",
    }
    current = _validated_outcome_quote(
        "XAUUSD",
        {
            **_outcome_quote(entry_time, 4000.1, 4000.3),
            "provider": "OANDA v20 API · pricing feed",
        },
    )

    result = _evaluate_setup_quote_row(row, current, previous)

    assert result is not None
    assert result["status"] == "ACTIVE"
    assert [event["event_type"] for event in result["events"]] == ["ACTIVE"]


def test_live_quote_sell_tp_uses_ask_not_bid():
    from app.setup_history import _evaluate_setup_quote_row, _validated_outcome_quote

    now = datetime.now(timezone.utc)
    signal_time = now - timedelta(minutes=2)
    quote_time = now - timedelta(seconds=10)
    row = _quote_outcome_row(
        side="SELL",
        entry=4000.0,
        stop_loss=4010.0,
        take_profits=[3990.0, 3980.0, 3970.0, 3960.0],
        signal_time=signal_time,
        status="ACTIVE",
        entered_at=now - timedelta(minutes=1),
        last_quote_at=now - timedelta(minutes=1),
        provider="OANDA v20 API",
    )
    quote = _validated_outcome_quote(
        "XAUUSD",
        {
            **_outcome_quote(quote_time, 3989.7, 3989.9),
            "provider": "OANDA v20 API · pricing feed",
        },
    )

    result = _evaluate_setup_quote_row(row, quote)

    assert result is not None
    assert result["status"] == "TP1_HIT"
    assert result["targets_hit"] == [0]
    assert result["events"][0]["event_type"] == "TP1"
    assert result["events"][0]["observed_price"] == 3989.9


def test_live_quote_stop_loss_event_is_once_only_and_preserves_prior_tp_history():
    from app.setup_history import _evaluate_setup_quote_row, _validated_outcome_quote

    now = datetime.now(timezone.utc)
    signal_time = now - timedelta(minutes=2)
    prior_tp_time = now - timedelta(seconds=20)
    stop_time = now - timedelta(seconds=10)
    row = _quote_outcome_row(
        signal_time=signal_time,
        status="TP1_HIT",
        entered_at=signal_time + timedelta(minutes=1),
        reached_target=1,
        targets_hit=[0],
        outcome_at=prior_tp_time,
        outcome_price=4010.0,
        last_quote_at=prior_tp_time,
    )
    quote = _validated_outcome_quote(
        "XAUUSD", _outcome_quote(stop_time, 3989.8, 3990.0)
    )

    result = _evaluate_setup_quote_row(row, quote)

    assert result is not None
    assert result["status"] == "TP1_HIT"
    assert result["outcome_at"] == prior_tp_time
    assert result["outcome_price"] == 4010.0
    assert [event["event_type"] for event in result["events"]] == ["SL"]


def test_live_quote_rejects_stale_snapshot_and_cross_provider_data():
    from app.setup_history import (
        _evaluate_setup_quote_row,
        _validated_outcome_quote,
    )

    signal_time = datetime.now(timezone.utc) - timedelta(minutes=5)
    row = _quote_outcome_row(signal_time=signal_time)
    stale = _outcome_quote(datetime.now(timezone.utc) - timedelta(minutes=3), 4000, 4000.2)
    snapshot = _outcome_quote(datetime.now(timezone.utc), 4000, 4000.2, quote_type="REST_SNAPSHOT")
    assert _validated_outcome_quote("XAUUSD", stale) is None
    assert _validated_outcome_quote("XAUUSD", snapshot) is None

    current_time = datetime.now(timezone.utc)
    quote = _validated_outcome_quote(
        "XAUUSD",
        _outcome_quote(current_time, 3999.8, 4000.0, provider="OANDA v20 API"),
    )
    previous = _outcome_quote(current_time - timedelta(seconds=10), 4000.2, 4000.4)
    assert _evaluate_setup_quote_row(row, quote, previous) is None


def test_live_quote_marks_target_reached_before_entry_as_void():
    from app.setup_history import _evaluate_setup_quote_row, _validated_outcome_quote

    now = datetime.now(timezone.utc)
    signal_time = now - timedelta(minutes=2)
    quote_time = now - timedelta(seconds=10)
    row = _quote_outcome_row(signal_time=signal_time)
    quote = _validated_outcome_quote(
        "XAUUSD", _outcome_quote(quote_time, 4011.0, 4011.2)
    )

    result = _evaluate_setup_quote_row(row, quote)

    assert result is not None
    assert result["status"] == "VOID"
    assert result["outcome_price"] == 4010.0
    assert result["events"] == []


def test_live_quote_monitor_persists_state_and_dispatches_outcome_outbox(monkeypatch):
    import app.push_notifications as notifications
    import app.setup_history as history

    monkeypatch.setenv("DATABASE_URL", "postgresql://test")
    now = datetime.now(timezone.utc)
    row = _quote_outcome_row(
        signal_time=now - timedelta(minutes=2),
        status="ACTIVE",
        entered_at=now - timedelta(minutes=1),
        last_quote_at=now - timedelta(seconds=20),
    )
    quote = _outcome_quote(now - timedelta(seconds=5), 4010.2, 4010.4)
    statements = []
    queued = []
    sent = []

    class FakeCursor:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            statements.append((sql, params))

        def fetchall(self):
            return [row]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def cursor(self, **kwargs):
            return FakeCursor()

        def execute(self, sql, params=None):
            statements.append((sql, params))

        def commit(self):
            statements.append(("COMMIT", None))

    class FakePool:
        def connection(self):
            return FakeConnection()

    monkeypatch.setattr(history, "_get_pool", lambda: FakePool())
    monkeypatch.setattr(
        notifications,
        "queue_trade_outcome_notification",
        lambda connection, event: queued.append(dict(event)),
    )
    monkeypatch.setattr(
        notifications,
        "send_trade_outcome_notification",
        lambda event: sent.append(dict(event)) or 1,
    )

    updated = history.refresh_setup_outcomes_from_quote("XAUUSD", quote)

    assert updated == 1
    update = next(item for item in statements if "UPDATE goldsight_setup_history" in item[0])
    assert update[1][0] == "TP1_HIT"
    assert update[1][4] == 1
    assert update[1][5] == "[0]"
    assert update[1][7] == row["id"]
    assert "last_quote_at" in update[0]
    assert [event["event_type"] for event in queued] == ["TP1"]
    assert [event["event_type"] for event in sent] == ["TP1"]
    assert statements[-1][0] == "COMMIT"
