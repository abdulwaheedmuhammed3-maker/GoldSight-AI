import pytest

from app.main import _signal_freshness_grace_seconds, _signal_freshness_window_seconds


@pytest.mark.parametrize(
    ("timeframe", "expected_seconds"),
    [
        ("1m", 180),
        ("5m", 300),
        ("15m", 600),
        ("30m", 600),
        ("45m", 600),
        ("1h", 900),
        ("2h", 1200),
        ("4h", 1800),
        ("1d", 3600),
        ("1w", 172800),
        ("1M", 604800),
    ],
)
def test_signal_freshness_grace_windows_are_bounded(timeframe, expected_seconds):
    assert _signal_freshness_grace_seconds(timeframe) == expected_seconds


@pytest.mark.parametrize("timeframe", ["3m", "unknown", ""])
def test_unsupported_timeframes_have_no_freshness_grace(timeframe):
    assert _signal_freshness_grace_seconds(timeframe) == 0


@pytest.mark.parametrize(
    ("timeframe", "expected_seconds"),
    [
        ("1m", 240),
        ("5m", 600),
        ("15m", 1500),
        ("30m", 2400),
        ("45m", 3300),
        ("1h", 4500),
        ("2h", 8400),
        ("4h", 16200),
        ("1d", 90000),
        ("1w", 777600),
        ("1M", 3283200),
    ],
)
def test_signal_freshness_window_includes_current_candle_duration(timeframe, expected_seconds):
    assert _signal_freshness_window_seconds(timeframe) == expected_seconds


@pytest.mark.parametrize("timeframe", ["3m", "unknown", ""])
def test_unsupported_timeframes_have_no_freshness_window(timeframe):
    assert _signal_freshness_window_seconds(timeframe) == 0
