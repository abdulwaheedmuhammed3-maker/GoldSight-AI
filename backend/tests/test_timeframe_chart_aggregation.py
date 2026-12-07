from datetime import datetime, timezone

import pytest

from app.timeframes import aggregate_aligned_timeframe


def _bar(stamp: int, offset: float = 0.0) -> dict:
    opening = 100.0 + offset
    return {
        "time": stamp,
        "open": opening,
        "high": opening + 2.0,
        "low": opening - 1.0,
        "close": opening + 1.0,
        "volume": 10.0,
    }


def test_aggregate_15m_bars_into_aligned_30m_without_filling_gaps() -> None:
    bars = [_bar(0, 0), _bar(900, 1), _bar(3600, 2)]
    result = aggregate_aligned_timeframe(bars, "15m", "30m")
    assert len(result) == 1
    assert result[0]["time"] == 0
    assert result[0]["open"] == 100.0
    assert result[0]["high"] == 103.0
    assert result[0]["low"] == 99.0
    assert result[0]["close"] == 102.0
    assert result[0]["volume"] == 20.0


def test_aggregate_hourly_bars_into_aligned_two_hour_candles() -> None:
    result = aggregate_aligned_timeframe(
        [_bar(0, 0), _bar(3600, 2), _bar(7200, 4)],
        "1h",
        "2h",
    )
    assert [bar["time"] for bar in result] == [0]
    assert result[0]["volume"] == 20.0


def test_monthly_aggregation_uses_only_completed_real_daily_bars() -> None:
    may = datetime(2026, 5, 1, tzinfo=timezone.utc)
    june = datetime(2026, 6, 1, tzinfo=timezone.utc)
    july = datetime(2026, 7, 1, tzinfo=timezone.utc)
    bars = [
        _bar(int(may.timestamp()), 0),
        _bar(int(datetime(2026, 5, 4, tzinfo=timezone.utc).timestamp()), 1),
        _bar(int(june.timestamp()), 2),
        _bar(int(datetime(2026, 6, 4, tzinfo=timezone.utc).timestamp()), 3),
        _bar(int(july.timestamp()), 4),
    ]
    result = aggregate_aligned_timeframe(
        bars,
        "1d",
        "1M",
        now_ts=int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp()),
    )
    assert [bar["time"] for bar in result] == [int(may.timestamp()), int(june.timestamp())]
    assert result[0]["volume"] == 20.0
    assert result[1]["volume"] == 20.0


def test_aggregation_does_not_create_a_bar_when_source_intervals_are_missing() -> None:
    result = aggregate_aligned_timeframe(
        [_bar(0), _bar(1800)],
        "15m",
        "30m",
    )
    assert result == []


@pytest.mark.parametrize(
    ("source", "target"),
    [("5m", "1M"), ("1h", "30m"), ("3m", "2h")],
)
def test_unsupported_aggregation_pairs_are_rejected(source: str, target: str) -> None:
    with pytest.raises(ValueError):
        aggregate_aligned_timeframe([], source, target)
