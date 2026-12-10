import pytest

from app import siftingio_stream as stream


def test_provider_application_keepalive_runs_well_before_upstream_idle_timeout():
    assert stream.APPLICATION_PING_INTERVAL_SECONDS == 15.0
    assert stream.APPLICATION_PING_INTERVAL_SECONDS < 60.0
    assert stream.APPLICATION_PONG_TIMEOUT_SECONDS == 8.0
    assert (
        stream.APPLICATION_PING_INTERVAL_SECONDS + stream.APPLICATION_PONG_TIMEOUT_SECONDS
        < 60.0
    )
    assert stream.APPLICATION_FRAME_GRACE_SECONDS == 60.0


def test_valid_siftingio_xau_tick_is_normalized(monkeypatch):
    monkeypatch.setattr(stream, "_last_tick_ms", 0)
    tick = stream._valid_tick({
        "f": "tick", "s": "XAUUSD", "p": 4050.5,
        "b": 4050.4, "a": 4050.6, "t": 1_800_000_000_000,
    }, now_ms=1_800_000_000_000)
    assert tick is not None
    assert tick["symbol"] == "XAUUSD"
    assert tick["price"] == 4050.5
    assert tick["timestamp_ms"] == 1_800_000_000_000


def test_rejects_wrong_symbol_and_stale_tick(monkeypatch):
    monkeypatch.setattr(stream, "_last_tick_ms", 0)
    base = {"f": "tick", "s": "XAUUSD", "p": 4050.5,
            "b": 4050.4, "a": 4050.6, "t": 1_800_000_000_000}
    wrong = dict(base, s="BTCUSD")
    assert stream._valid_tick(wrong, now_ms=1_800_000_000_000) is None
    assert stream._valid_tick(base, now_ms=1_800_000_100_000) is None


def test_rejects_future_and_out_of_order_ticks(monkeypatch):
    monkeypatch.setattr(stream, "_last_tick_ms", 0)
    base = {"f": "tick", "s": "XAUUSD", "p": 4050.5,
            "b": 4050.4, "a": 4050.6, "t": 1_800_000_000_000}
    assert stream._valid_tick(base, now_ms=1_799_999_990_000) is None
    assert stream._valid_tick(base, now_ms=1_800_000_000_000) is not None
    older = dict(base, t=1_799_999_999_000)
    assert stream._valid_tick(older, now_ms=1_800_000_000_000) is None


def test_rejects_invalid_price_geometry(monkeypatch):
    monkeypatch.setattr(stream, "_last_tick_ms", 0)
    bad = {"f": "tick", "s": "XAUUSD", "p": 4050.5,
           "b": 4051.0, "a": 4050.0, "t": 1_800_000_000_000}
    assert stream._valid_tick(bad, now_ms=1_800_000_000_000) is None


def test_valid_tick_rejection_reason_is_counted(monkeypatch):
    monkeypatch.setattr(stream, "_last_tick_ms", 0)
    monkeypatch.setattr(stream, "_state", {"rejected_ticks": 0, "validation_rejections_by_reason": {}})
    bad = {"f": "tick", "s": "XAUUSD", "p": 4050.5, "b": 4051.0, "a": 4050.0, "t": 1_800_000_000_000}
    assert stream._valid_tick(bad, now_ms=1_800_000_000_000) is None
    status = stream.get_xau_stream_status()
    assert status["validation_rejections_by_reason"] == {"invalid_bid_ask_geometry": 1}
    assert status["rejected_ticks"] == 1


def test_tick_feed_telemetry_tracks_arrival_and_provider_gaps(monkeypatch):
    monkeypatch.setattr(stream, "_last_arrival_monotonic", None)
    monkeypatch.setattr(stream, "_last_provider_tick_ms", None)
    monkeypatch.setattr(stream, "_state", {"rejected_ticks": 0, "ticks_received": 0, "validation_rejections_by_reason": {}, "max_arrival_gap_seconds": 0.0, "max_provider_timestamp_gap_seconds": 0.0, "provider_timestamp_gap_events": 0})
    times = iter([10.0, 25.0])
    monkeypatch.setattr(stream.time, "monotonic", lambda: next(times))
    monkeypatch.setattr(stream, "_valid_tick", lambda message: {"timestamp_ms": message["t"], "timestamp": "2026-11-10T00:00:00+00:00", "age_seconds": 0.0, "symbol": "XAUUSD", "price": 4050.0, "bid": 4049.9, "ask": 4050.1})
    monkeypatch.setattr(stream, "_record_tick_as_candles", lambda tick: None)
    class FakeWS: pass
    stream._on_message(FakeWS(), '{"f":"tick","s":"XAUUSD","t":1000000}')
    stream._on_message(FakeWS(), '{"f":"tick","s":"XAUUSD","t":1015000}')
    status=stream.get_xau_stream_status()
    assert status["last_arrival_gap_seconds"] == 15.0
    assert status["last_provider_timestamp_gap_seconds"] == 15.0
    assert status["provider_timestamp_gap_events"] == 1



def test_websocket_waits_for_auth_ack_before_subscribing(monkeypatch):
    monkeypatch.setattr(stream, "_internal_xau_required", True)
    monkeypatch.setattr(stream, "_relay_sessions", {})
    monkeypatch.setattr(stream, "_provider_subscribed_symbols", set())
    monkeypatch.setattr(stream, "_provider_pending_symbols", set())
    monkeypatch.setattr(stream, "_provider_initial_ticks_pending", set())
    sent = []
    started_threads = []
    state = {}
    monkeypatch.setattr(stream, "_state", state)

    class FakeWS:
        def send(self, message):
            sent.append(message)

    class FakeThread:
        def __init__(self, *args, **kwargs):
            started_threads.append(kwargs)

        def start(self):
            return None

    monkeypatch.setattr(stream.threading, "Thread", FakeThread)
    ws = FakeWS()
    monkeypatch.setattr(stream, "_ws", ws)

    stream._on_open(ws)
    assert sent == []
    assert state["connected"] is True
    assert state["authenticated"] is False
    assert state["status"] == "AUTHENTICATING"

    stream._on_message(ws, '{"f":"ack","op":"auth","tier":"free","max_conn":1,"max_subs":5,"active_conn":1}')
    assert len(sent) == 1
    assert __import__("json").loads(sent[0]) == {
        "op": "subscribe", "product": "com", "symbols": ["XAUUSD"]
    }
    assert state["application_pings_sent"] == 0
    assert state["authenticated"] is True
    assert state["max_connections"] == 1
    assert state["active_connections"] == 1
    assert state["max_subscriptions"] == 5
    assert len(started_threads) == 1

    # A duplicate auth acknowledgement must not duplicate subscriptions or pingers.
    stream._on_message(ws, '{"f":"ack","op":"auth","tier":"free","max_conn":1,"max_subs":5}')
    assert len(sent) == 1
    assert len(started_threads) == 1

    stream._on_message(ws, '{"f":"ack","op":"subscribe","symbols":["XAUUSD"]}')
    assert state["subscribed"] is True
    assert state["status"] == "SUBSCRIBED"


def test_websocket_provider_errors_preserve_code_and_message(monkeypatch):
    state = {}
    monkeypatch.setattr(stream, "_state", state)
    stream._on_message(
        object(),
        '{"f":"error","code":"max_connections","message":"connection limit reached"}',
    )
    assert state["status"] == "ERROR"
    assert state["authenticated"] is False
    assert state["last_error"] == "max_connections: connection limit reached"


def test_websocket_close_records_code_and_reason(monkeypatch):
    state = {"authenticated": False}
    monkeypatch.setattr(stream, "_state", state)
    stream._on_close(object(), 1008, "authentication required")
    assert state["status"] == "DISCONNECTED"
    assert state["last_close_code"] == 1008
    assert state["last_close_reason"] == "authentication required"
    assert state["last_error"] == "1008: authentication required"


def test_stream_url_encodes_reserved_api_key_characters():
    assert stream._stream_url_for_key("sft_ab+c/d==") == (
        "wss://stream.sifting.io/ws/v1?key=sft_ab%2Bc%2Fd%3D%3D"
    )


def test_websocket_control_ping_and_pong_are_recorded(monkeypatch):
    state = {}
    monkeypatch.setattr(stream, "_state", state)

    stream._on_ping(object(), b"provider-ping")
    stream._on_pong(object(), b"provider-pong")

    assert state["control_ping_frames_received"] == 1
    assert state["control_pong_frames_received"] == 1
    assert state["last_control_ping_at"]
    assert state["last_control_pong_at"]


def test_application_heartbeat_sends_json_ping_and_closes_when_provider_is_silent(monkeypatch):
    state = {}
    monkeypatch.setattr(stream, "_state", state)

    class FakeStopEvent:
        def __init__(self):
            self.intervals = []
        def wait(self, interval):
            self.intervals.append(interval)
            return False
        def is_set(self):
            return False

    class FakePongEvent:
        def __init__(self):
            self.waited = []
        def clear(self):
            pass
        def wait(self, interval):
            self.waited.append(interval)
            return False
        def set(self):
            pass

    class FakeWS:
        def __init__(self):
            self.sent = []
            self.closed = False
        def send(self, message):
            self.sent.append(message)
        def close(self):
            self.closed = True

    stop_event = FakeStopEvent()
    pong_event = FakePongEvent()
    ws = FakeWS()
    monkeypatch.setattr(stream, "_ws", ws)
    monkeypatch.setattr(stream, "_stop_event", stop_event)
    monkeypatch.setattr(stream, "_application_pong_event", pong_event)
    monkeypatch.setattr(stream, "_broadcast_relay_event", lambda event, **kwargs: None)

    stream._send_application_pings(ws)

    assert stop_event.intervals == pytest.approx([15.0], abs=1e-5)
    assert pong_event.waited == [8.0]
    assert ws.sent == ['{"op": "ping"}']
    assert ws.closed is True
    assert state["application_pings_sent"] == 1
    assert state["last_application_ping_at"]


def test_application_heartbeat_keeps_fixed_ping_deadline_when_pong_is_missing(monkeypatch):
    state = {
        "last_provider_frame_at": stream.datetime.now(stream.timezone.utc).isoformat(),
    }
    monkeypatch.setattr(stream, "_state", state)
    clock = {"now": 100.0}
    monkeypatch.setattr(stream.time, "monotonic", lambda: clock["now"])

    class FakeStopEvent:
        def __init__(self):
            self.intervals = []
        def wait(self, interval):
            self.intervals.append(interval)
            clock["now"] += interval
            return len(self.intervals) > 2
        def is_set(self):
            return False

    class FakePongEvent:
        def __init__(self):
            self.waited = []
        def clear(self):
            pass
        def wait(self, interval):
            self.waited.append(interval)
            clock["now"] += interval
            return False
        def set(self):
            pass

    class FakeWS:
        def __init__(self):
            self.sent = []
            self.closed = False
        def send(self, message):
            self.sent.append(message)
        def close(self):
            self.closed = True

    stop_event = FakeStopEvent()
    pong_event = FakePongEvent()
    ws = FakeWS()
    monkeypatch.setattr(stream, "_ws", ws)
    monkeypatch.setattr(stream, "_stop_event", stop_event)
    monkeypatch.setattr(stream, "_application_pong_event", pong_event)
    monkeypatch.setattr(stream, "_broadcast_relay_event", lambda event, **kwargs: None)

    stream._send_application_pings(ws)

    # First ping at t=115; after an 8s missed-pong wait, the next send is
    # only 7s away (t=130), not another full 15s or 23s away.
    assert stop_event.intervals == [15.0, 7.0, 7.0]
    assert pong_event.waited == [8.0, 8.0]
    assert ws.sent == ['{"op": "ping"}', '{"op": "ping"}']
    assert ws.closed is False


def test_application_pong_wakes_the_heartbeat_monitor(monkeypatch):
    state = {"application_pongs_received": 0}
    class FakeEvent:
        def __init__(self): self.was_set = False
        def set(self): self.was_set = True
    event = FakeEvent()
    monkeypatch.setattr(stream, "_state", state)
    monkeypatch.setattr(stream, "_application_pong_event", event)

    stream._on_message(object(), '{"f":"pong"}')

    assert event.was_set is True
    assert state["application_pongs_received"] == 1


def test_websocket_error_preserves_auth_state_for_close_logging(monkeypatch):
    state = {"authenticated": True, "subscribed": True, "ticks_received": 242}
    monkeypatch.setattr(stream, "_state", state)

    stream._on_error(object(), TimeoutError("provider timeout"))

    assert state["connected"] is False
    assert state["authenticated"] is True
    assert state["subscribed"] is True
    assert state["status"] == "ERROR"
    assert state["last_error"] == "TimeoutError: provider timeout"


def test_websocket_application_pong_is_recorded(monkeypatch):
    state = {"application_pongs_received": 0}
    monkeypatch.setattr(stream, "_state", state)

    stream._on_message(object(), '{"f":"pong"}')

    assert state["application_pongs_received"] == 1
    assert state["last_application_pong_at"]
    assert state["last_provider_frame_type"] == "pong"


def test_max_connections_uses_longer_bounded_retry_backoff():
    assert stream._next_retry_delay(1.0, "max connections") == 15.0
    assert stream._next_retry_delay(15.0, "1000: max connections") == 30.0
    assert stream._next_retry_delay(30.0, "max_connections") == 60.0
    assert stream._next_retry_delay(60.0, "max connections") == 60.0


def test_stable_connection_resets_retry_backoff_after_remote_drop():
    assert stream._next_retry_delay(
        30.0,
        "Connection closed by SiftingIO",
        connection_uptime_seconds=95.0,
    ) == 2.0
    assert stream._next_retry_delay(
        30.0,
        "Connection closed by SiftingIO",
        connection_uptime_seconds=29.9,
    ) == 30.0


def test_connection_uptime_seconds_uses_current_open_close_pair():
    state = {
        "last_connected_at": "2026-12-09T20:00:00+00:00",
        "last_disconnected_at": "2026-12-09T20:01:35+00:00",
    }
    assert stream._connection_uptime_seconds(state) == 95.0
    assert stream._connection_uptime_seconds({
        "last_connected_at": None,
        "last_disconnected_at": None,
    }) == 0.0


def test_other_disconnects_keep_standard_retry_backoff():
    assert stream._next_retry_delay(1.0, "ping timeout") == 2.0
    assert stream._next_retry_delay(15.0, "server closed") == 30.0


def test_missing_siftingio_api_key_logs_and_keeps_stream_offline(monkeypatch, caplog):
    import logging

    monkeypatch.delenv("SIFTING_API_KEY", raising=False)
    state = {}
    monkeypatch.setattr(stream, "_state", state)
    monkeypatch.setattr(stream, "_start_active_persistence_worker", lambda: None)

    with caplog.at_level(logging.INFO):
        stream.start_xau_stream()

    assert state["status"] == "OFFLINE"
    assert state["connected"] is False
    assert state["authenticated"] is False
    assert state["subscribed"] is False
    assert "reason=missing_api_key" in caplog.text
    assert "SIFTING_API_KEY" in caplog.text


def test_first_siftingio_tick_logs_frame_and_validated_tick(monkeypatch, caplog):
    import logging

    state = {"ticks_received": 0, "tick_frames_received": 0}
    monkeypatch.setattr(stream, "_state", state)
    monkeypatch.setattr(stream, "_last_arrival_monotonic", None)
    monkeypatch.setattr(stream, "_last_provider_tick_ms", None)
    monkeypatch.setattr(stream.time, "monotonic", lambda: 1.0)
    monkeypatch.setattr(stream, "_valid_tick", lambda message: {
        "timestamp_ms": 1_800_000_000_000,
        "timestamp": "2027-01-15T08:00:00+00:00",
        "age_seconds": 0.2,
        "symbol": "XAUUSD",
        "price": 4050.0,
        "bid": 4049.9,
        "ask": 4050.1,
    })
    monkeypatch.setattr(stream, "_record_tick_as_candles", lambda tick: None)

    with caplog.at_level(logging.WARNING):
        stream._on_message(object(), '{"f":"tick","s":"XAUUSD"}')

    assert state["tick_frames_received"] == 1
    assert state["ticks_received"] == 1
    assert state["first_tick_frame_at"]
    assert state["first_valid_tick_at"]
    assert "SIFTING_DIAGNOSTIC first_tick_frame_received symbol=XAUUSD" in caplog.text
    assert "SIFTING_DIAGNOSTIC first_valid_tick_received" in caplog.text


def test_first_tick_validation_rejection_is_logged(monkeypatch, caplog):
    import logging

    state = {"rejected_ticks": 0, "validation_rejections_by_reason": {}}
    monkeypatch.setattr(stream, "_state", state)

    with caplog.at_level(logging.WARNING):
        stream._reject_tick("stale_provider_timestamp")
        stream._reject_tick("stale_provider_timestamp")

    assert state["rejected_ticks"] == 2
    assert "SIFTING_DIAGNOSTIC first_tick_rejected reason=stale_provider_timestamp" in caplog.text
    assert caplog.text.count("first_tick_rejected") == 1



def test_valid_siftingio_forex_tick_is_normalized(monkeypatch):
    monkeypatch.setattr(stream, "_last_tick_ms_by_symbol", {})
    tick = stream._valid_tick({
        "f": "tick", "s": "EURUSD", "p": "1.08425",
        "b": "1.08420", "a": "1.08430", "t": 1_800_000_000_000,
    }, now_ms=1_800_000_000_000)
    assert tick is not None
    assert tick["symbol"] == "EURUSD"
    assert tick["price"] == 1.08425
    assert tick["source"].endswith("fx tick")


def test_backend_one_connection_subscribes_gold_and_fx_after_auth_ack(monkeypatch):
    import json

    state = {}
    sent = []
    monkeypatch.setattr(stream, "_state", state)
    monkeypatch.setattr(stream, "_internal_xau_required", True)
    monkeypatch.setattr(stream, "_relay_sessions", {
        "session": {
            "symbols": ["XAUUSD", "EURUSD", "GBPUSD", "USDJPY", "EURGBP"],
            "expires_at_ms": 9_999_999_999_999,
            "claimed": True,
        },
    })
    monkeypatch.setattr(stream, "_provider_subscribed_symbols", set())
    monkeypatch.setattr(stream, "_provider_pending_symbols", set())
    monkeypatch.setattr(stream, "_provider_initial_ticks_pending", set())
    started_threads = []

    class FakeWS:
        def send(self, message):
            sent.append(json.loads(message))

    class FakeThread:
        def __init__(self, *args, **kwargs):
            started_threads.append(kwargs)
        def start(self):
            return None

    monkeypatch.setattr(stream.threading, "Thread", FakeThread)
    ws = FakeWS()
    monkeypatch.setattr(stream, "_ws", ws)
    stream._on_open(ws)
    stream._on_message(
        ws,
        '{"f":"ack","op":"auth","tier":"free","max_conn":1,"max_subs":5,"active_conn":1}',
    )

    assert sent == [
        {"op": "subscribe", "product": "com", "symbols": ["XAUUSD"]},
        {"op": "subscribe", "product": "fx", "symbols": ["EURUSD", "GBPUSD", "USDJPY", "EURGBP"]},
    ]
    assert state["application_pings_sent"] == 0
    assert state["authenticated"] is True
    assert state["max_connections"] == 1
    assert state["active_connections"] == 1
    assert len(started_threads) == 1


def test_relay_session_requires_same_backend_key_and_never_stores_it(monkeypatch):
    import asyncio

    monkeypatch.setenv("SIFTING_API_KEY", "configured-server-key")
    monkeypatch.setattr(stream, "_internal_xau_required", False)
    monkeypatch.setattr(stream, "_relay_sessions", {})
    monkeypatch.setattr(stream, "start_xau_stream", lambda: None)
    monkeypatch.setattr(stream, "_send_provider_subscription_diff", lambda: None)
    loop = asyncio.new_event_loop()
    try:
        with pytest.raises(PermissionError):
            stream.create_v2_relay_session("different-device-key", ["EURUSD"], loop)
        ticket = stream.create_v2_relay_session("configured-server-key", ["EURUSD"], loop)
        session = stream.claim_v2_relay_session(ticket)
        assert session is not None
        assert session["symbols"] == ["EURUSD"]
        assert "configured-server-key" not in repr(stream._relay_sessions)
        stream.release_v2_relay_session(ticket)
        assert ticket not in stream._relay_sessions
    finally:
        loop.close()


def test_relay_session_applies_one_shared_five_symbol_limit(monkeypatch):
    import asyncio

    monkeypatch.setenv("SIFTING_API_KEY", "configured-server-key")
    monkeypatch.setattr(stream, "_internal_xau_required", True)
    monkeypatch.setattr(stream, "_relay_sessions", {})
    monkeypatch.setattr(stream, "start_xau_stream", lambda: None)
    monkeypatch.setattr(stream, "_send_provider_subscription_diff", lambda: None)
    loop = asyncio.new_event_loop()
    try:
        with pytest.raises(ValueError, match="five-symbol subscription limit"):
            stream.create_v2_relay_session(
                "configured-server-key",
                ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "EURGBP"],
                loop,
            )
        ticket = stream.create_v2_relay_session(
            "configured-server-key",
            ["XAUUSD", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD"],
            loop,
        )
        stream.release_v2_relay_session(ticket)
    finally:
        loop.close()


def test_unclaimed_relay_ticket_does_not_reserve_upstream_symbols(monkeypatch):
    monkeypatch.setattr(stream, "_internal_xau_required", False)
    monkeypatch.setattr(stream, "_relay_sessions", {
        "pending-ticket": {"symbols": ["EURUSD"], "claimed": False, "expires_at_ms": 9_999_999_999_999}
    })
    assert stream._desired_stream_symbols() == []


def test_last_relay_disconnect_keeps_upstream_warm_during_idle_grace(monkeypatch):
    created = []
    stopped = []
    class FakeTimer:
        def __init__(self, interval, function):
            self.interval = interval
            self.function = function
            self.daemon = False
            self.cancelled = False
            created.append(self)
        def start(self):
            pass
        def cancel(self):
            self.cancelled = True
        def fire(self):
            self.function()

    monkeypatch.setattr(stream.threading, "Timer", FakeTimer)
    monkeypatch.setattr(stream, "_relay_idle_shutdown_timer", None)
    monkeypatch.setattr(stream, "_internal_xau_required", False)
    monkeypatch.setattr(stream, "_relay_sessions", {
        "active": {"symbols": ["EURUSD"], "claimed": True, "expires_at_ms": 9_999_999_999_999}
    })
    monkeypatch.setattr(stream, "stop_xau_stream", lambda: stopped.append(True))
    monkeypatch.setattr(stream, "_send_provider_subscription_diff", lambda: None)

    stream.release_v2_relay_session("active")

    assert "active" not in stream._relay_sessions
    assert stopped == []
    assert created[-1].interval == stream.RELAY_IDLE_SHUTDOWN_GRACE_SECONDS
    assert stream._relay_idle_shutdown_timer is created[-1]

    created[-1].fire()
    assert stopped == [True]
    assert stream._relay_idle_shutdown_timer is None


def test_new_relay_claim_cancels_pending_idle_shutdown(monkeypatch):
    import asyncio

    created = []
    class FakeTimer:
        def __init__(self, interval, function):
            self.interval = interval
            self.function = function
            self.daemon = False
            self.cancelled = False
            created.append(self)
        def start(self):
            pass
        def cancel(self):
            self.cancelled = True

    monkeypatch.setattr(stream.threading, "Timer", FakeTimer)
    monkeypatch.setenv("SIFTING_API_KEY", "configured-server-key")
    monkeypatch.setattr(stream, "_internal_xau_required", False)
    monkeypatch.setattr(stream, "_relay_sessions", {})
    monkeypatch.setattr(stream, "_relay_idle_shutdown_timer", None)
    monkeypatch.setattr(stream, "start_xau_stream", lambda: None)
    monkeypatch.setattr(stream, "_send_provider_subscription_diff", lambda: None)

    stream._schedule_relay_idle_shutdown()
    idle_timer = stream._relay_idle_shutdown_timer
    loop = asyncio.new_event_loop()
    try:
        ticket = stream.create_v2_relay_session("configured-server-key", ["EURUSD"], loop)
        assert stream.claim_v2_relay_session(ticket) is not None
        assert idle_timer.cancelled is True
        assert stream._relay_idle_shutdown_timer is None
    finally:
        loop.close()


def test_subscription_write_failure_closes_unhealthy_upstream_socket(monkeypatch):
    class BrokenSocket:
        def __init__(self):
            self.closed = False
        def send(self, payload):
            raise OSError("TLS transport is closed")
        def close(self):
            self.closed = True

    socket = BrokenSocket()
    state = {"authenticated": True}
    monkeypatch.setattr(stream, "_state", state)
    monkeypatch.setattr(stream, "_ws", socket)
    monkeypatch.setattr(stream, "_stop_event", stream.threading.Event())
    monkeypatch.setattr(stream, "_desired_stream_symbols", lambda: ["XAUUSD"])
    monkeypatch.setattr(stream, "_provider_subscribed_symbols", set())
    monkeypatch.setattr(stream, "_provider_pending_symbols", set())
    monkeypatch.setattr(stream, "_provider_pending_unsubscribe", set())
    monkeypatch.setattr(stream, "_provider_initial_ticks_pending", set())
    monkeypatch.setattr(stream, "_broadcast_relay_event", lambda event, **kwargs: None)
    monkeypatch.setattr(stream, "_group_symbols", lambda symbols: {"com": symbols, "fx": []})

    stream._send_provider_subscription_diff(socket)

    assert socket.closed is True
    assert state["connected"] is False
    assert state["status"] == "ERROR"
    assert state["last_error"] == "Subscription write failed: OSError"
    assert stream._provider_pending_symbols == set()
    assert stream._provider_pending_unsubscribe == set()
    assert stream._provider_initial_ticks_pending == set()


def test_relay_disconnect_keeps_gold_upstream_when_backend_scanner_needs_it(monkeypatch):
    stopped = []
    diffs = []
    monkeypatch.setattr(stream, "_internal_xau_required", True)
    monkeypatch.setattr(stream, "_relay_sessions", {
        "active": {"symbols": ["XAUUSD", "EURUSD"], "claimed": True, "expires_at_ms": 9_999_999_999_999}
    })
    monkeypatch.setattr(stream, "stop_xau_stream", lambda: stopped.append(True))
    monkeypatch.setattr(stream, "_send_provider_subscription_diff", lambda: diffs.append(True))

    stream.release_v2_relay_session("active")

    assert "active" not in stream._relay_sessions
    assert stopped == []
    assert diffs == [True]


def test_symbol_selected_again_during_unsubscribe_is_resubscribed_after_ack(monkeypatch):
    import json

    sent = []
    state = {"authenticated": True}
    monkeypatch.setattr(stream, "_state", state)
    monkeypatch.setattr(stream, "_internal_xau_required", False)
    monkeypatch.setattr(stream, "_relay_sessions", {})
    monkeypatch.setattr(stream, "_provider_subscribed_symbols", {"EURUSD"})
    monkeypatch.setattr(stream, "_provider_pending_symbols", set())
    monkeypatch.setattr(stream, "_provider_pending_unsubscribe", set())
    monkeypatch.setattr(stream, "_provider_initial_ticks_pending", set())

    class FakeWS:
        def send(self, payload):
            sent.append(json.loads(payload))

    ws = FakeWS()
    monkeypatch.setattr(stream, "_ws", ws)
    # The previous session has just gone away, so an unsubscribe is issued.
    stream._send_provider_subscription_diff(ws)
    assert sent == [{"op": "unsubscribe", "product": "fx", "symbols": ["EURUSD"]}]
    assert stream._provider_pending_unsubscribe == {"EURUSD"}

    # A new claimed session requests the same symbol while that unsubscribe is in flight.
    monkeypatch.setattr(stream, "_relay_sessions", {
        "new-session": {"symbols": ["EURUSD"], "claimed": True, "expires_at_ms": 9_999_999_999_999}
    })
    stream._send_provider_subscription_diff(ws)
    assert len(sent) == 1

    # Once SiftingIO confirms the unsubscribe, the backend must subscribe again.
    stream._on_message(
        ws,
        '{"f":"ack","op":"unsubscribe","symbols":["EURUSD"]}',
    )
    assert sent[-1] == {"op": "subscribe", "product": "fx", "symbols": ["EURUSD"]}
    assert stream._provider_pending_symbols == {"EURUSD"}
    assert stream._provider_pending_unsubscribe == set()


def test_transient_symbol_rejection_retries_only_failed_pair_without_restarting_shared_socket(monkeypatch):
    import json
    import threading

    scheduled = []
    sent = []

    class FakeTimer:
        def __init__(self, interval, function, args=None, kwargs=None):
            self.interval = interval
            self.function = function
            self.args = args or ()
            self.kwargs = kwargs or {}
            self.daemon = False
            self.cancelled = False
            scheduled.append(self)

        def start(self):
            return None

        def cancel(self):
            self.cancelled = True

        def fire(self):
            if not self.cancelled:
                self.function(*self.args, **self.kwargs)

    class FakeWS:
        def send(self, payload):
            sent.append(json.loads(payload))

    ws = FakeWS()
    monkeypatch.setattr(stream, "_ws", ws)
    monkeypatch.setattr(stream, "_state", {"authenticated": True, "subscribed": True})
    monkeypatch.setattr(stream, "_stop_event", threading.Event())
    monkeypatch.setattr(stream, "_internal_xau_required", False)
    monkeypatch.setattr(stream, "_desired_stream_symbols", lambda: ["EURUSD", "GBPUSD"])
    monkeypatch.setattr(stream, "_relay_sessions", {})
    monkeypatch.setattr(stream, "_provider_subscribed_symbols", {"GBPUSD"})
    monkeypatch.setattr(stream, "_provider_pending_symbols", set())
    monkeypatch.setattr(stream, "_provider_pending_unsubscribe", set())
    monkeypatch.setattr(stream, "_provider_initial_ticks_pending", set())
    monkeypatch.setattr(stream, "_subscription_retry_counts", {})
    monkeypatch.setattr(stream, "_subscription_retry_timers", {})
    monkeypatch.setattr(stream.threading, "Timer", FakeTimer)

    stream._on_message(
        ws,
        '{"f":"error","code":"subscription_temporarily_unavailable",'
        '"message":"Pair subscription is temporarily unavailable",'
        '"product":"fx","symbols":["EURUSD"]}',
    )

    assert len(scheduled) == 1
    assert scheduled[0].interval == stream.SUBSCRIPTION_RETRY_BASE_SECONDS
    assert "GBPUSD" in stream._provider_subscribed_symbols
    assert sent == []

    scheduled[0].fire()

    assert sent == [{"op": "subscribe", "product": "fx", "symbols": ["EURUSD"]}]
    assert stream._provider_pending_symbols == {"EURUSD"}
    assert stream._provider_subscribed_symbols == {"GBPUSD"}


def test_permanent_symbol_rejection_is_not_retried(monkeypatch):
    import threading

    scheduled = []

    class FakeTimer:
        def __init__(self, interval, function, args=None, kwargs=None):
            scheduled.append((interval, function, args, kwargs))
            self.daemon = False

        def start(self):
            return None

        def cancel(self):
            return None

    class FakeWS:
        def send(self, payload):
            raise AssertionError("A permanent provider rejection must not trigger a resubscribe.")

    ws = FakeWS()
    monkeypatch.setattr(stream, "_ws", ws)
    monkeypatch.setattr(stream, "_state", {"authenticated": True})
    monkeypatch.setattr(stream, "_stop_event", threading.Event())
    monkeypatch.setattr(stream, "_internal_xau_required", False)
    monkeypatch.setattr(stream, "_desired_stream_symbols", lambda: ["EURUSD"])
    monkeypatch.setattr(stream, "_relay_sessions", {})
    monkeypatch.setattr(stream, "_provider_subscribed_symbols", set())
    monkeypatch.setattr(stream, "_provider_pending_symbols", {"EURUSD"})
    monkeypatch.setattr(stream, "_provider_pending_unsubscribe", set())
    monkeypatch.setattr(stream, "_provider_initial_ticks_pending", {"EURUSD"})
    monkeypatch.setattr(stream, "_subscription_retry_counts", {})
    monkeypatch.setattr(stream, "_subscription_retry_timers", {})
    monkeypatch.setattr(stream.threading, "Timer", FakeTimer)

    stream._on_message(
        ws,
        '{"f":"error","code":"invalid_symbol","message":"Symbol is not supported",'
        '"product":"fx","symbols":["EURUSD"]}',
    )

    assert scheduled == []
    assert stream._subscription_retry_counts == {}



def test_websocket_callback_guard_logs_original_callback_traceback(caplog):
    import logging

    def callback(_ws):
        raise AttributeError("'NoneType' object has no attribute 'send'")

    guarded = stream._guard_websocket_callback("on_open", callback)
    with caplog.at_level(logging.ERROR):
        with pytest.raises(AttributeError):
            guarded(object())

    assert "SIFTING_DIAGNOSTIC websocket_callback_failed callback=on_open" in caplog.text
    assert "AttributeError" in caplog.text


def test_websocket_error_detail_redacts_configured_api_key(monkeypatch):
    monkeypatch.setenv("SIFTING_API_KEY", "secret+sifting-key")
    detail = stream._safe_websocket_error_detail(
        RuntimeError("failed connecting to wss://stream.sifting.io/ws/v1?key=secret%2Bsifting-key")
    )

    assert "secret+sifting-key" not in detail
    assert "secret%2Bsifting-key" not in detail
    assert "[REDACTED]" in detail
