import asyncio
from contextlib import contextmanager


def test_shared_database_pool_is_singleton_and_bounded(monkeypatch):
    import app.setup_history as history

    created = []

    class FakePool:
        def __init__(self, **kwargs):
            self.options = kwargs
            created.append(self)

    monkeypatch.setenv("DATABASE_URL", "postgresql://example.invalid/tradesight")
    monkeypatch.setattr(history, "_pool", None)
    monkeypatch.setattr(history, "ConnectionPool", FakePool)

    first = history._get_pool()
    second = history._get_pool()

    assert first is second
    assert len(created) == 1
    assert first.options["min_size"] == 1
    assert first.options["max_size"] == 6
    assert first.options["timeout"] == 20.0
    assert first.options["kwargs"]["connect_timeout"] == 8
    assert first.options["reconnect_timeout"] == 30


def test_recorder_starts_even_when_database_is_temporarily_unconfigured(monkeypatch):
    import app.setup_recorder as recorder

    async def wait_until_stopped():
        await asyncio.Event().wait()

    monkeypatch.setattr(recorder, "_run", wait_until_stopped)
    monkeypatch.setattr(recorder, "_task", None)
    monkeypatch.setattr(recorder, "database_configured", lambda: False)

    async def scenario():
        await recorder.start_recorder()
        assert recorder.recorder_status()["running"] is True
        await recorder.stop_recorder()
        assert recorder.recorder_status()["running"] is False

    asyncio.run(scenario())


def test_active_xau_snapshots_use_shared_pool(monkeypatch):
    import app.xau_candle_store as store

    writes = []

    class FakeCursor:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def executemany(self, sql, rows):
            writes.append((sql, list(rows)))

    class FakeConnection:
        def cursor(self):
            return FakeCursor()

    class FakePool:
        @contextmanager
        def connection(self):
            yield FakeConnection()

    monkeypatch.setenv("DATABASE_URL", "postgresql://example.invalid/tradesight")
    monkeypatch.setattr(store, "_get_pool", lambda: FakePool())

    saved = store.save_active_candles({
        "5m": {
            "time": 1_800_000_000,
            "open": 4050.0,
            "high": 4052.0,
            "low": 4049.0,
            "close": 4051.0,
            "tick_count": 5,
            "last_tick_ms": 1_800_000_055_000,
            "source": "test",
        }
    })

    assert saved == 1
    assert len(writes) == 1
    assert "INSERT INTO goldsight_xau_active_candles" in writes[0][0]
    assert writes[0][1][0][0] == "5m"
