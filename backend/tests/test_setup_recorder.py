import asyncio

from fastapi.responses import JSONResponse


def test_recorder_reports_non_dict_market_responses(monkeypatch):
    from app import setup_recorder

    monkeypatch.setattr(setup_recorder, "SYMBOLS", ("XAUUSD", "EURUSD"))
    monkeypatch.setattr(setup_recorder, "_instrument_session_open", lambda symbol: True)
    monkeypatch.setattr("app.demo_trading.get_demo_management_symbols", lambda: [])
    monkeypatch.setattr(setup_recorder, "record_setup", lambda *args, **kwargs: False)
    monkeypatch.setattr(setup_recorder, "refresh_setup_outcomes", lambda *args, **kwargs: None)
    demo_batch_seen = []

    def fake_demo_batch(items):
        demo_batch_seen.extend(items)
        for symbol, timeframe, market_data, allow_new_entries in items:
            if market_data.get("status") == "OFFLINE":
                # Failed candle scans may only run management on existing
                # positions. They must never be used for new entries.
                assert allow_new_entries is False
                market_data["demo_entry_diagnostics"] = {
                    "status": "WAITING_FOR_SOURCE_MATCH",
                    "reason": "No fresh source-matched tick was available in this test.",
                }
            else:
                market_data["demo_entry_diagnostics"] = {
                    "status": "NO_NEW_SETUP",
                    "reason": "No setup was supplied.",
                }
        return {"duration_seconds": 0.0, "item_durations_seconds": [0.0] * len(items)}

    monkeypatch.setattr("app.demo_trading.process_demo_market_batch", fake_demo_batch)

    unavailable = JSONResponse(
        status_code=503,
        content={
            "symbol": "XAUUSD",
            "status": "OFFLINE",
            "detail": "Configured provider timed out.",
            "signal": {"status": "NO SETUP", "reasons": ["Live provider data is unavailable."]},
        },
    )
    normal = {
        "symbol": "EURUSD",
        "provider": "test provider",
        "status": "LIVE",
        "signal": {"status": "NO SETUP", "reasons": ["No confirmed structure."]},
        "candles": [],
    }

    async def completed(result):
        return result, 0.25, None

    def fake_start_scan_batch(requests, market_fn):
        return {
            request: asyncio.create_task(completed(unavailable if request[0] == "XAUUSD" else normal))
            for request in requests
        }

    monkeypatch.setattr(setup_recorder, "_start_scan_batch", fake_start_scan_batch)

    asyncio.run(setup_recorder._poll_once())

    status = setup_recorder.recorder_status()
    diagnostics = {row["symbol"]: row for row in status["scan_diagnostics_last_poll"]}

    assert set(diagnostics) == {"XAUUSD", "EURUSD"}
    assert diagnostics["XAUUSD"]["market_status"] == "OFFLINE"
    assert diagnostics["XAUUSD"]["demo_status"] == "SKIPPED_SCAN_UNAVAILABLE"
    assert demo_batch_seen == []
    assert "HTTP 503" in status["last_error"]
    assert "Configured provider timed out" in status["last_error"]



def test_latest_completed_weekly_candle_is_available_for_selected_weekly_setup():
    from app import setup_recorder
    from app.market import TIMEFRAME_SECONDS

    weekly_open = 1_797_379_200  # 2026-12-07 00:00 UTC
    weekly_close = weekly_open + TIMEFRAME_SECONDS["1w"]
    market_data = {"candles": [{"time": weekly_open, "closed": True}]}

    assert setup_recorder._latest_completed_candle_time(
        market_data, "1w", now_ts=weekly_close + 1,
    ) == weekly_open


def test_scan_batch_uses_dedicated_market_executor(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from app import setup_recorder

    class RecordingExecutor(ThreadPoolExecutor):
        def __init__(self):
            super().__init__(max_workers=2)
            self.submissions = 0

        def submit(self, fn, /, *args, **kwargs):
            self.submissions += 1
            return super().submit(fn, *args, **kwargs)

    executor = RecordingExecutor()
    monkeypatch.setattr(setup_recorder, "_SCAN_EXECUTOR", executor)

    def fake_market(symbol, timeframe, scan_setups):
        return {"symbol": symbol, "timeframe": timeframe, "scan_setups": scan_setups}

    async def run_scans():
        tasks = setup_recorder._start_scan_batch(
            [("EURUSD", "5m"), ("GBPUSD", "5m")],
            fake_market,
        )
        return await asyncio.gather(*tasks.values())

    try:
        results = asyncio.run(run_scans())
        assert executor.submissions == 2
        assert all(result[0]["scan_setups"] is True for result in results)
    finally:
        executor.shutdown(wait=True)



def test_latest_completed_candle_time_ignores_forming_and_not_yet_closed_bars():
    from app.setup_recorder import _latest_completed_candle_time

    market = {
        "candles": [
            {"time": 1000, "closed": True},
            {"time": 1300, "closed": False},
            {"time": 1600, "closed": True},
        ]
    }
    assert _latest_completed_candle_time(market, "5m", now_ts=1850) == 1000
    assert _latest_completed_candle_time(market, "5m", now_ts=1900) == 1600
    assert _latest_completed_candle_time({"candles": [{"time": 1000, "closed": False}]}, "5m", now_ts=9999) is None




def test_due_scan_timeframes_runs_only_when_candle_buckets_advance(monkeypatch):
    from app import setup_recorder

    monkeypatch.setattr(setup_recorder, "_scan_scheduler_initialized", False)
    monkeypatch.setattr(setup_recorder, "_last_scan_bucket_by_timeframe", {})

    assert setup_recorder._due_scan_timeframes(now_ts=900) == ["5m"]
    assert setup_recorder._due_scan_timeframes(now_ts=930) == ["5m", "15m"]
    assert setup_recorder._due_scan_timeframes(now_ts=950) == []
    assert setup_recorder._due_scan_timeframes(now_ts=1230) == ["5m"]


def test_outcome_history_refresh_skips_unchanged_completed_candle(monkeypatch):
    from app import setup_recorder

    monkeypatch.setattr(setup_recorder, "SYMBOLS", ("EURUSD",))
    monkeypatch.setattr(setup_recorder, "_instrument_session_open", lambda symbol: True)
    monkeypatch.setattr("app.demo_trading.get_demo_management_symbols", lambda: [])
    monkeypatch.setattr(setup_recorder, "_last_outcome_refresh_candle", {})
    monkeypatch.setattr(setup_recorder, "refresh_setup_outcomes", lambda *args, **kwargs: None)
    was_recorded_values = iter([False, False, True])
    monkeypatch.setattr(setup_recorder, "record_setup", lambda *args, **kwargs: next(was_recorded_values))
    monkeypatch.setattr(
        "app.demo_trading.process_demo_market_batch",
        lambda items: {"duration_seconds": 0.0, "item_durations_seconds": [0.0] * len(items)},
    )
    candle_time = 1_700_000_000
    market = {
        "symbol": "EURUSD",
        "provider": "test provider",
        "status": "LIVE",
        "timeframe": "1h",
        "signal": {"status": "NO SETUP", "signal_fresh": False},
        "candles": [{"time": candle_time, "closed": True}],
    }
    refresh_calls = []
    monkeypatch.setattr(
        setup_recorder,
        "_refresh_outcomes_bounded",
        lambda *args, **kwargs: asyncio.sleep(0, result=(0.01, refresh_calls.append(args[1]) is None)),
    )

    async def completed():
        return market, 0.01, None

    def fake_start_scan_batch(requests, market_fn):
        return {request: asyncio.create_task(completed()) for request in requests}

    monkeypatch.setattr(setup_recorder, "_start_scan_batch", fake_start_scan_batch)

    asyncio.run(setup_recorder._poll_once())
    asyncio.run(setup_recorder._poll_once())
    # A newly persisted setup must still be evaluated even when its signal candle
    # matches the last candle already checked earlier in this process.
    asyncio.run(setup_recorder._poll_once())

    assert refresh_calls == ["1h", "1h"]


def test_persist_scan_result_uses_selected_trade_timeframe(monkeypatch):
    from app import setup_recorder

    recorded = []
    monkeypatch.setattr(
        setup_recorder,
        "record_setup",
        lambda symbol, timeframe, result: recorded.append((symbol, timeframe, result)) or True,
    )

    async def completed():
        return {
            "symbol": "XAUUSD",
            "timeframe": "4h",
            "signal": {"status": "BUY", "trade_timeframe": "4h"},
        }, 0.01, None

    async def run():
        task = asyncio.create_task(completed())
        return await setup_recorder._persist_scan_result(
            "XAUUSD", "5m", task, asyncio.Semaphore(1),
        )

    result = asyncio.run(run())

    assert result[3] is True
    assert recorded[0][0] == "XAUUSD"
    assert recorded[0][1] == "4h"
    assert recorded[0][2]["signal"]["trade_timeframe"] == "4h"



def test_persist_scan_result_preserves_selected_weekly_trade_timeframe(monkeypatch):
    from app import setup_recorder

    recorded = []
    monkeypatch.setattr(
        setup_recorder,
        "record_setup",
        lambda symbol, timeframe, result: recorded.append((symbol, timeframe, result)) or True,
    )

    async def completed():
        return {
            "symbol": "XAUUSD",
            "timeframe": "5m",
            "signal": {"status": "BUY", "trade_timeframe": "1w"},
        }, 0.01, None

    async def run():
        task = asyncio.create_task(completed())
        return await setup_recorder._persist_scan_result(
            "XAUUSD", "5m", task, asyncio.Semaphore(1),
        )

    result = asyncio.run(run())

    assert result[3] is True
    assert recorded[0][1] == "1w"
    assert recorded[0][2]["signal"]["trade_timeframe"] == "1w"


def test_scan_batch_times_out_one_slow_instrument_without_stopping_other_scans(monkeypatch):
    import time
    from concurrent.futures import ThreadPoolExecutor
    from app import setup_recorder

    executor = ThreadPoolExecutor(max_workers=2)
    monkeypatch.setattr(setup_recorder, "_SCAN_EXECUTOR", executor)
    monkeypatch.setattr(setup_recorder, "SCAN_TIMEOUT_SECONDS", 0.02)

    def market(symbol, timeframe, scan_setups):
        if symbol == "AUDUSD":
            time.sleep(0.08)
        return {"symbol": symbol, "timeframe": timeframe, "signal": {"status": "NO SETUP"}}

    async def run():
        tasks = setup_recorder._start_scan_batch(
            [("AUDUSD", "5m"), ("EURUSD", "5m")],
            market,
        )
        return await asyncio.gather(*tasks.values())

    try:
        results = asyncio.run(run())
        slow = next(result for result in results if isinstance(result[2], TimeoutError))
        fast = next(result for result in results if result[2] is None)
        assert "timed out after 0.02s" in str(slow[2])
        assert fast[0]["symbol"] == "EURUSD"
    finally:
        executor.shutdown(wait=True)


def test_scan_exception_is_reported_and_existing_demo_positions_remain_manageable(monkeypatch):
    from app import setup_recorder

    monkeypatch.setattr(setup_recorder, "SYMBOLS", ("AUDUSD",))
    monkeypatch.setattr(setup_recorder, "_instrument_session_open", lambda symbol: True)
    monkeypatch.setattr("app.demo_trading.get_demo_management_symbols", lambda: [])
    monkeypatch.setattr(setup_recorder, "record_setup", lambda *args, **kwargs: False)
    diagnostic_items = []

    def fake_demo_batch(items):
        diagnostic_items.extend(items)
        for _, _, market_data, allow_new_entries in items:
            assert market_data["status"] == "OFFLINE"
            assert allow_new_entries is False
            market_data["demo_entry_diagnostics"] = {
                "status": "WAITING_FOR_SOURCE_MATCH",
                "reason": "No new entry while candle scan is unavailable.",
            }
        return {"duration_seconds": 0.0, "item_durations_seconds": [0.0] * len(items)}

    monkeypatch.setattr("app.demo_trading.process_demo_market_batch", fake_demo_batch)

    async def failed():
        return None, 0.5, TimeoutError("Market scan timed out after 35s.")

    def fake_start_scan_batch(requests, market_fn):
        return {request: asyncio.create_task(failed()) for request in requests}

    monkeypatch.setattr(setup_recorder, "_start_scan_batch", fake_start_scan_batch)
    asyncio.run(setup_recorder._poll_once())

    status = setup_recorder.recorder_status()
    assert status["scan_diagnostics_last_poll"][0]["signal_status"] == "SCAN ERROR"
    assert "timed out" in status["scan_diagnostics_last_poll"][0]["error"]
    assert status["scan_diagnostics_last_poll"][0]["demo_status"] == "SKIPPED_SCAN_UNAVAILABLE"
    assert diagnostic_items == []


def test_recorder_scan_concurrency_is_bounded_for_small_render_instance():
    from app import setup_recorder

    assert 1 <= setup_recorder.SCAN_CONCURRENCY <= 2
    assert setup_recorder.POLL_SECONDS == 30
