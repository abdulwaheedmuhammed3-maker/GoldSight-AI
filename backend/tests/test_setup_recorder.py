import asyncio

from fastapi.responses import JSONResponse


def test_recorder_reports_non_dict_market_responses(monkeypatch):
    from app import setup_recorder

    monkeypatch.setattr(setup_recorder, "SYMBOLS", ("XAUUSD", "EURUSD"))
    monkeypatch.setattr(setup_recorder, "record_setup", lambda *args, **kwargs: False)
    monkeypatch.setattr(setup_recorder, "refresh_setup_outcomes", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        "app.demo_trading.process_demo_market_batch",
        lambda items: {"duration_seconds": 0.0, "item_durations_seconds": [0.0] * len(items)},
    )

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

    async def fake_start_scan_batch(requests, market_fn):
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
    assert diagnostics["XAUUSD"]["demo_status"] == "NOT_EVALUATED"
    assert "HTTP 503" in status["last_error"]
    assert "Configured provider timed out" in status["last_error"]
