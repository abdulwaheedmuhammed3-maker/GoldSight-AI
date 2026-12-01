import asyncio
import threading
import time

from app import setup_recorder


def test_fetch_scan_batch_respects_configured_concurrency(monkeypatch):
    monkeypatch.setattr(setup_recorder, "SCAN_CONCURRENCY", 2)
    lock = threading.Lock()
    active = 0
    max_active = 0

    def fake_market(symbol, timeframe, scan_setups):
        nonlocal active, max_active
        assert scan_setups is True
        with lock:
            active += 1
            max_active = max(max_active, active)
        try:
            time.sleep(0.03)
            if symbol == "BAD":
                raise RuntimeError("provider unavailable")
            return {"symbol": symbol, "timeframe": timeframe}
        finally:
            with lock:
                active -= 1

    requests = [
        ("EURUSD", "5m"),
        ("GBPUSD", "5m"),
        ("USDJPY", "5m"),
        ("BAD", "5m"),
    ]
    async def run_batch():
        tasks = setup_recorder._start_scan_batch(requests, fake_market)
        return {key: await tasks[key] for key in requests}

    results = asyncio.run(run_batch())

    assert max_active == 2
    assert set(results) == set(requests)
    assert results[("EURUSD", "5m")][0] == {"symbol": "EURUSD", "timeframe": "5m"}
    assert results[("BAD", "5m")][0] is None
    assert isinstance(results[("BAD", "5m")][2], RuntimeError)
    assert all(result[1] >= 0 for result in results.values())
