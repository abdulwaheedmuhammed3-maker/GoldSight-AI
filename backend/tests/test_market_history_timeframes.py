import pytest
from fastapi.testclient import TestClient

from app import main as main_module
from app.market import TIMEFRAME_SECONDS

client = TestClient(main_module.app)


@pytest.mark.parametrize(
    "timeframe",
    ["1m", "5m", "15m", "30m", "45m", "1h", "2h", "4h", "1d", "1w", "1M"],
)
def test_market_history_route_accepts_every_v1_chart_timeframe(monkeypatch, timeframe: str) -> None:
    start = 1_700_000_000
    step = TIMEFRAME_SECONDS[timeframe]
    candles = [
        {
            "time": start + index * step,
            "open": 100.0 + index,
            "high": 102.0 + index,
            "low": 99.0 + index,
            "close": 101.0 + index,
            "volume": 10,
        }
        for index in range(50)
    ]

    def fake_fetch(symbol: str, requested_timeframe: str, limit: int = 240):
        assert symbol == "EURUSD"
        assert requested_timeframe == timeframe
        return {
            "symbol": symbol,
            "timeframe": requested_timeframe,
            "provider": "test history provider",
            "candles": candles[-limit:],
        }

    monkeypatch.setattr(main_module, "fetch_market", fake_fetch)
    response = client.get(
        f"/api/v1/market/EURUSD/history?timeframe={timeframe}&limit=50"
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["timeframe"] == timeframe
    assert payload["count"] == 50
    assert payload["candles"][0]["time"] == candles[0]["time"]
    assert payload["provider"] == "test history provider"


def test_market_history_route_still_rejects_unknown_chart_timeframes() -> None:
    response = client.get("/api/v1/market/EURUSD/history?timeframe=3h")
    assert response.status_code == 422
