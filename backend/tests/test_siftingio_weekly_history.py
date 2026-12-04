from datetime import datetime, timedelta, timezone

from app import market


def test_siftingio_weekly_history_covers_the_gci_forward_validation_window(monkeypatch):
    now = datetime.now(timezone.utc)
    current_week = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=now.weekday())
    rows = []
    # Supply 80 completed weekly buckets using real-shaped hourly OHLC rows.
    for index in range(80):
        week_start = current_week - timedelta(weeks=80 - index)
        stamp = int((week_start + timedelta(hours=1)).timestamp() * 1000)
        close = 2_000.0 + index
        rows.append({
            "t": stamp, "o": close - 1, "h": close + 2,
            "l": close - 2, "c": close, "v": 1,
        })

    captured = {}

    def fake_history_pages(params, max_pages=None):
        captured["params"] = dict(params)
        captured["max_pages"] = max_pages
        return rows, {"as_of": "test", "next_cursor": "more-history"}, 16

    monkeypatch.setattr(market, "_siftingio_history_pages", fake_history_pages)
    result = market._siftingio_market("1w", limit=240)

    start = datetime.fromisoformat(captured["params"]["start"].replace("Z", "+00:00"))
    end = datetime.fromisoformat(captured["params"]["end"].replace("Z", "+00:00"))
    diagnostics = result["history_diagnostics"]

    assert (end - start).days == market.SIFTINGIO_WEEKLY_HISTORY_LOOKBACK_DAYS == 1600
    assert captured["max_pages"] == market.SIFTINGIO_WEEKLY_HISTORY_MAX_PAGES == 16
    assert result["timeframe"] == "1w"
    assert len(result["candles"]) == 80
    assert diagnostics["completed_weekly_candles"] == 80
    assert diagnostics["weeks_covered"] == 80
    assert diagnostics["history_pages_fetched"] == 16
    assert diagnostics["history_truncated"] is True
