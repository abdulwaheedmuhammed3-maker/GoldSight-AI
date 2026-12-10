from datetime import datetime, timezone

from app.setup_history import (
    SUPPORTED_SETUP_TIMEFRAMES,
    normalize_setup_timeframe,
    record_setup,
    _target_reached_before_entry,
)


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


def test_fourth_setup_is_preserved_as_capacity_blocked_without_using_active_slot(monkeypatch):
    import app.setup_history as history

    monkeypatch.setenv("DATABASE_URL", "postgresql://test")
    statements = []
    inserted_ids = iter([(101,), (102,), (103,), (104,), (105,)])
    saved_symbols = []
    saved_keys = set()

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
            if "pg_advisory_xact_lock" in sql:
                return FakeResult((None,))
            if "SELECT 1 FROM goldsight_setup_history WHERE signal_key" in sql:
                return FakeResult((1,) if params[0] in saved_keys else None)
            if "SELECT COUNT(*) FROM goldsight_setup_history" in sql:
                active_statuses = {"DETECTED", "ACTIVE", "TP1_HIT", "TP2_HIT"}
                return FakeResult((sum(
                    saved_symbol == params[0] and status in active_statuses
                    for saved_symbol, status in saved_symbols
                ),))
            if "INSERT INTO goldsight_setup_history" in sql:
                saved_keys.add(params[0])
                saved_symbols.append((params[1], params[-1]))
                return FakeResult(next(inserted_ids))
            return FakeResult(None)

        def commit(self):
            statements.append(("COMMIT", None))

    class FakePool:
        def connection(self):
            return FakeConnection()

    monkeypatch.setattr(history, "_get_pool", lambda: FakePool())
    sent_events = []
    monkeypatch.setattr(
        "app.push_notifications.send_trade_outcome_notification",
        lambda event: sent_events.append(dict(event)) or 1,
    )

    five_minute = _valid_market()
    fifteen_minute = _valid_market()
    # Same instrument and side, but independent timeframe setups.
    fifteen_minute["signal"]["signal_time"] = five_minute["signal"]["signal_time"]

    assert history.MAX_ACTIVE_SETUPS_PER_SYMBOL == 3
    assert record_setup("XAUUSD", "5m", five_minute) is True
    assert record_setup("XAUUSD", "15m", fifteen_minute) is True

    # A third unresolved setup is allowed for Gold on a new timeframe/candle.
    third_gold = _valid_market()
    from datetime import timedelta
    third_gold["signal"]["signal_time"] = (
        datetime.fromisoformat(five_minute["signal"]["signal_time"]) + timedelta(minutes=5)
    ).isoformat()
    assert record_setup("XAUUSD", "1h", third_gold) is True

    # The fourth generated signal is retained for audit but capacity-blocked.
    fourth_gold = _valid_market()
    fourth_gold["signal"]["signal_time"] = (
        datetime.fromisoformat(five_minute["signal"]["signal_time"]) + timedelta(minutes=10)
    ).isoformat()
    assert record_setup("XAUUSD", "4h", fourth_gold) is True

    # Another symbol can still use its own three slots independently.
    first_eurusd = _valid_market()
    assert record_setup("EURUSD", "5m", first_eurusd) is True

    inserts = [item for item in statements if "INSERT INTO goldsight_setup_history" in item[0]]
    assert len(inserts) == 5
    assert all("ON CONFLICT (signal_key) DO NOTHING" in sql for sql, _ in inserts)
    signal_keys = [params[0] for _, params in inserts]
    assert signal_keys[0] != signal_keys[1]
    assert ":5m:" in signal_keys[0]
    assert ":15m:" in signal_keys[1]

    # Saving a validated setup emits one SETUP_SENT alert. Entry-trigger
    # alerts remain a separate event emitted only when live price reaches entry.
    # Capacity-blocked signals remain searchable but do not emit a setup alert.
    assert inserts[3][1][-1] == "CAPACITY_BLOCKED"
    outbox_inserts = [item for item in statements if "INSERT INTO goldsight_notifications" in item[0]]
    assert len(outbox_inserts) == 4
    assert [params[0] for _, params in outbox_inserts] == [
        "trade-outcome:101:SETUP_SENT",
        "trade-outcome:102:SETUP_SENT",
        "trade-outcome:103:SETUP_SENT",
        "trade-outcome:105:SETUP_SENT",
    ]
    assert [event["event_type"] for event in sent_events] == ["SETUP_SENT"] * 4
    assert [event["setup_id"] for event in sent_events] == [101, 102, 103, 105]
    notified_insert_indexes = [
        index for index, statement in enumerate(statements)
        if "INSERT INTO goldsight_setup_history" in statement[0]
        and statement[1][-1] != "CAPACITY_BLOCKED"
    ]
    assert all(
        "INSERT INTO goldsight_notifications" in statements[index + 1][0]
        and statements[index + 2][0] == "COMMIT"
        for index in notified_insert_indexes
    )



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



def test_quote_crossing_detection_is_directional():
    from app.setup_history import _quote_crosses_level

    assert _quote_crosses_level(4010.0, 4000.0, 4005.0, "BUY", "ENTRY")
    assert not _quote_crosses_level(4000.0, 4010.0, 4005.0, "BUY", "ENTRY")
    assert _quote_crosses_level(4000.0, 4010.0, 4005.0, "BUY", "TP")
    assert _quote_crosses_level(4010.0, 4000.0, 4005.0, "BUY", "SL")
    assert _quote_crosses_level(3990.0, 4000.0, 3995.0, "SELL", "ENTRY")
    assert _quote_crosses_level(4010.0, 4000.0, 4005.0, "SELL", "TP")
    assert _quote_crosses_level(3990.0, 4000.0, 3995.0, "SELL", "SL")
    assert not _quote_crosses_level(4000.0, 4000.0, 4000.0, "BUY", "TP")


def test_live_quote_outcome_monitor_ignores_unverified_quotes(monkeypatch):
    from app import setup_history

    monkeypatch.setattr(setup_history, "database_configured", lambda: True)
    assert setup_history.refresh_setup_outcomes_from_quote(
        "XAUUSD", {"status": "STALE", "price": 4000.0}, 4010.0
    ) == 0
    assert setup_history.refresh_setup_outcomes_from_quote(
        "XAUUSD", {"status": "LIVE", "price": float("nan"), "updated_at": "2026-12-05T00:00:00Z"}, 4010.0
    ) == 0





def test_live_quote_entry_touch_emits_trigger_once_and_not_on_detection(monkeypatch):
    from datetime import datetime, timedelta, timezone
    import app.setup_history as history
    import app.push_notifications as notifications

    monkeypatch.setattr(history, "database_configured", lambda: True)
    now = datetime.now(timezone.utc)
    row = {
        "id": 404,
        "timeframe": "5m",
        "side": "BUY",
        "signal_time": now - timedelta(minutes=2),
        "entry": 4000.0,
        "stop_loss": 3980.0,
        "take_profits": [4010.0, 4020.0, 4030.0, 4040.0],
        "status": "DETECTED",
        "entered_at": None,
        "targets_hit": [],
        "reached_target": None,
        "provider": "Test provider",
    }
    statements = []
    queued = []
    sent = []

    class FakeCursor:
        def __init__(self, connection):
            self.connection = connection

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            self.connection.statements.append((sql, params))

        def fetchall(self):
            return [row]

    class FakeConnection:
        def __init__(self):
            self.statements = statements

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def cursor(self, row_factory=None):
            return FakeCursor(self)

        def execute(self, sql, params=None):
            self.statements.append((sql, params))
            if "SET status='ACTIVE', entered_at=%s" in sql:
                row["status"] = "ACTIVE"
                row["entered_at"] = params[0]

        def commit(self):
            self.statements.append(("COMMIT", None))

    class FakePool:
        def connection(self):
            return FakeConnection()

    monkeypatch.setattr(history, "_get_pool", lambda: FakePool())
    monkeypatch.setattr(
        notifications, "queue_trade_outcome_notification",
        lambda _conn, event: queued.append(event),
    )
    monkeypatch.setattr(
        notifications, "send_trade_outcome_notification",
        lambda event: sent.append(event),
    )

    quote = {
        "status": "LIVE",
        "provider": "Test provider",
        "price": 3999.0,
        "updated_at": now.isoformat(),
    }
    # BUY LIMIT: price crosses down through the saved entry.
    assert history.refresh_setup_outcomes_from_quote("XAUUSD", quote, 4001.0) == 1
    assert [event["event_type"] for event in queued] == ["TRIGGERED"]
    assert [event["event_type"] for event in sent] == ["TRIGGERED"]
    assert queued[0]["target_price"] == 4000.0

    # The persisted ACTIVE state prevents a second trigger notification.
    assert history.refresh_setup_outcomes_from_quote("XAUUSD", quote, 4001.0) == 0
    assert len(queued) == 1
    assert len(sent) == 1

def test_setup_history_accepts_all_chart_and_scanner_timeframes():
    expected = {"1m", "5m", "15m", "30m", "45m", "1h", "2h", "4h", "1d", "1w", "1M"}
    assert SUPPORTED_SETUP_TIMEFRAMES == expected


def test_monthly_timeframe_is_not_normalized_to_one_minute():
    assert normalize_setup_timeframe("1M") == "1M"
    assert normalize_setup_timeframe("1m") == "1m"
    assert normalize_setup_timeframe(" 15M ") == "15m"


def test_provider_source_matching_normalizes_feed_labels_without_crossing_sources():
    from app.setup_history import same_provider_source

    assert same_provider_source(
        "Binance public spot API (Vision fallback)",
        "Binance public spot API · book ticker",
    )
    assert same_provider_source("Exness Trader API", "Exness Trader API · tick feed")
    assert same_provider_source("Test provider", "Test provider")
    assert not same_provider_source("Binance public spot API", "Exness Trader API")
    assert not same_provider_source(None, "Exness Trader API")
    assert not same_provider_source("OANDA v20 API", None)


def test_history_startup_reopens_ambiguous_same_entry_candle_outcomes():
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "setup_history.py"
    code = source.read_text(encoding="utf-8")
    startup = code[code.index("def initialize_history_store"):code.index("\ndef is_symbol_in_setup_cooldown")]
    assert "SET status='ACTIVE', outcome_at=NULL, outcome_price=NULL" in startup
    assert "AND entered_at IS NOT NULL AND outcome_at=entered_at" in startup
    assert "'SL_HIT','TP1_HIT','TP2_HIT','TP3_HIT','TP4_HIT'" in startup


def test_candle_entry_touch_notifies_trigger_without_same_candle_tp_or_sl(monkeypatch):
    from datetime import datetime, timezone
    import app.setup_history as history
    import app.push_notifications as notifications

    monkeypatch.setattr(history, "database_configured", lambda: True)
    queued_outcomes = []
    sent_outcomes = []
    monkeypatch.setattr(
        notifications, "queue_trade_outcome_notification",
        lambda _conn, event: queued_outcomes.append(event),
    )
    monkeypatch.setattr(
        notifications, "send_trade_outcome_notification",
        lambda event: sent_outcomes.append(event),
    )

    now_ts = int(datetime.now(timezone.utc).timestamp())
    four_hours = 4 * 60 * 60
    candle_time = (now_ts // four_hours) * four_hours - four_hours
    signal_time = datetime.fromtimestamp(candle_time - four_hours, timezone.utc)
    row = {
        "id": 73,
        "side": "SELL",
        "signal_time": signal_time,
        "entry": 43212.93,
        "stop_loss": 43545.69,
        "take_profits": [42880.17, 42547.40, 42214.64, 41881.87],
        "status": "DETECTED",
        "entered_at": None,
        "reached_target": None,
        "targets_hit": [],
        "outcome_at": None,
        "outcome_price": None,
        "provider": "Binance public spot API (Vision fallback)",
    }
    statements = []

    class FakeCursor:
        def __init__(self, connection):
            self.connection = connection

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            self.connection.statements.append((sql, params))

        def fetchall(self):
            return [row]

    class FakeConnection:
        def __init__(self):
            self.statements = statements

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def cursor(self, row_factory=None):
            return FakeCursor(self)

        def execute(self, sql, params=None):
            self.statements.append((sql, params))

        def commit(self):
            self.statements.append(("COMMIT", None))

    class FakePool:
        def connection(self):
            return FakeConnection()

    monkeypatch.setattr(history, "_get_pool", lambda: FakePool())
    market_data = {
        "status": "LIVE",
        "provider": "Binance public spot API (Vision fallback)",
        "candles": [{
            "time": candle_time,
            "open": 43300.0,
            "high": 43600.0,  # SL was touched somewhere in this candle.
            "low": 43100.0,   # Entry was also touched; OHLC cannot establish order.
            "close": 43250.0,
            "closed": True,
        }],
    }

    assert history.refresh_setup_outcomes("BTCUSD", "4h", market_data) == 1
    updates = [sql for sql, _ in statements if "UPDATE goldsight_setup_history" in sql]
    assert any("SET status='ACTIVE'" in sql for sql in updates)
    assert not any("SET status=%s" in sql and "outcome_price" in sql for sql in updates)
    assert len(queued_outcomes) == 1
    assert queued_outcomes[0]["event_type"] == "TRIGGERED"
    assert queued_outcomes[0]["target_price"] == row["entry"]
    assert len(sent_outcomes) == 1
    assert sent_outcomes[0]["event_type"] == "TRIGGERED"
