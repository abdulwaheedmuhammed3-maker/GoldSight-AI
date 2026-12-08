from datetime import datetime, timedelta, timezone

from app import market_data_manager as manager


def _live_quote(updated_at):
    return {
        "symbol": "XAUUSD", "status": "LIVE", "price": 2300.0,
        "bid": 2299.9, "ask": 2300.1, "spread": 0.2,
        "updated_at": updated_at, "provider": "test provider",
    }


def test_fresh_live_quote_is_returned_with_age(monkeypatch):
    stamp = datetime.now(timezone.utc).isoformat()
    monkeypatch.setitem(manager._quotes, "XAUUSD", _live_quote(stamp))

    result = manager.get_tracked_quote("XAUUSD")

    assert result["status"] == "LIVE"
    assert 0 <= result["quote_age_seconds"] <= 2


def test_missing_timestamp_never_reports_live(monkeypatch):
    monkeypatch.setitem(manager._quotes, "XAUUSD", _live_quote(None))

    result = manager.get_tracked_quote("XAUUSD")

    assert result["status"] == "OFFLINE"
    assert "no provider timestamp" in result["detail"]


def test_stale_quote_never_reports_live(monkeypatch):
    stamp = (datetime.now(timezone.utc) - timedelta(seconds=manager.STALE_AFTER_SECONDS + 1)).isoformat()
    monkeypatch.setitem(manager._quotes, "XAUUSD", _live_quote(stamp))

    result = manager.get_tracked_quote("XAUUSD")

    assert result["status"] == "OFFLINE"
    assert "stale" in result["detail"]


def test_future_dated_quote_never_reports_live(monkeypatch):
    stamp = (datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat()
    monkeypatch.setitem(manager._quotes, "XAUUSD", _live_quote(stamp))

    result = manager.get_tracked_quote("XAUUSD")

    assert result["status"] == "OFFLINE"
    assert "future-dated" in result["detail"]


def test_invalid_bid_ask_never_reports_live(monkeypatch):
    quote = _live_quote(datetime.now(timezone.utc).isoformat())
    quote["ask"] = quote["bid"] - 1
    monkeypatch.setitem(manager._quotes, "XAUUSD", quote)

    result = manager.get_tracked_quote("XAUUSD")

    assert result["status"] == "OFFLINE"
    assert "ask below bid" in result["detail"]


def test_boolean_spread_never_reports_live(monkeypatch):
    quote = _live_quote(datetime.now(timezone.utc).isoformat())
    quote["spread"] = True
    monkeypatch.setitem(manager._quotes, "XAUUSD", quote)

    result = manager.get_tracked_quote("XAUUSD")

    assert result["status"] == "OFFLINE"
    assert "invalid spread" in result["detail"]


def test_negative_spread_never_reports_live(monkeypatch):
    quote = _live_quote(datetime.now(timezone.utc).isoformat())
    quote["spread"] = -0.1
    monkeypatch.setitem(manager._quotes, "XAUUSD", quote)

    result = manager.get_tracked_quote("XAUUSD")

    assert result["status"] == "OFFLINE"
    assert "invalid spread" in result["detail"]


def test_spread_must_match_bid_ask_difference(monkeypatch):
    quote = _live_quote(datetime.now(timezone.utc).isoformat())
    quote["spread"] = 0.5
    monkeypatch.setitem(manager._quotes, "XAUUSD", quote)

    result = manager.get_tracked_quote("XAUUSD")

    assert result["status"] == "OFFLINE"
    assert "does not match ask minus bid" in result["detail"]


def test_small_float_rounding_difference_in_spread_is_accepted(monkeypatch):
    quote = _live_quote(datetime.now(timezone.utc).isoformat())
    quote["spread"] = 0.200000001
    monkeypatch.setitem(manager._quotes, "XAUUSD", quote)

    result = manager.get_tracked_quote("XAUUSD")

    assert result["status"] == "LIVE"


import pytest


@pytest.mark.parametrize("field", ["price", "bid", "ask"])
def test_numeric_string_price_field_never_reports_live(monkeypatch, field):
    quote = _live_quote(datetime.now(timezone.utc).isoformat())
    quote[field] = str(quote[field])
    monkeypatch.setitem(manager._quotes, "XAUUSD", quote)

    result = manager.get_tracked_quote("XAUUSD")

    assert result["status"] == "OFFLINE"
    assert f"invalid {field}" in result["detail"]


def test_numeric_string_spread_never_reports_live(monkeypatch):
    quote = _live_quote(datetime.now(timezone.utc).isoformat())
    quote["spread"] = "0.2"
    monkeypatch.setitem(manager._quotes, "XAUUSD", quote)

    result = manager.get_tracked_quote("XAUUSD")

    assert result["status"] == "OFFLINE"
    assert "invalid spread" in result["detail"]


def test_quote_with_small_but_excessive_future_skew_never_reports_live(monkeypatch):
    stamp = (datetime.now(timezone.utc) + timedelta(seconds=8)).isoformat()
    monkeypatch.setitem(manager._quotes, "XAUUSD", _live_quote(stamp))

    result = manager.get_tracked_quote("XAUUSD")

    assert result["status"] == "OFFLINE"
    assert "future-dated" in result["detail"]


def test_offline_tracker_retains_last_quote_for_cached_display(monkeypatch):
    stamp = (datetime.now(timezone.utc) - timedelta(seconds=45)).isoformat()
    last_quote = _live_quote(stamp)
    monkeypatch.setitem(manager._quotes, "XAUUSD", manager._offline("XAUUSD", "Provider timeout", last_quote))

    result = manager.get_tracked_quote("XAUUSD")

    assert result["status"] == "OFFLINE"
    assert result["price"] == last_quote["price"]
    assert result["bid"] == last_quote["bid"]
    assert result["updated_at"] == stamp
    assert result["quote_age_seconds"] >= 45



def test_invalid_live_quote_retains_snapshot_for_offline_display(monkeypatch):
    stamp = datetime.now(timezone.utc).isoformat()
    quote = _live_quote(stamp)
    quote["ask"] = quote["bid"] - 1
    monkeypatch.setitem(manager._quotes, "XAUUSD", quote)

    result = manager.get_tracked_quote("XAUUSD")

    assert result["status"] == "OFFLINE"
    assert result["price"] == quote["price"]
    assert result["bid"] == quote["bid"]
    assert result["updated_at"] == stamp
    assert "ask below bid" in result["detail"]



def test_restored_persisted_quote_is_available_but_never_marked_live(monkeypatch):
    stamp = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
    payload = _live_quote(stamp)
    monkeypatch.setitem(
        manager._quotes,
        "XAUUSD",
        {
            "symbol": "XAUUSD", "status": "OFFLINE", "price": None,
            "bid": None, "ask": None, "spread": None, "updated_at": None,
            "provider": None,
        },
    )

    restored = manager._restore_persisted_quote("XAUUSD", payload)
    result = manager.get_tracked_quote("XAUUSD")

    assert restored is True
    assert result["status"] == "OFFLINE"
    assert result["last_known"] is True
    assert result["restored_from_persistent_cache"] is True
    assert result["price"] == payload["price"]
    assert result["bid"] == payload["bid"]
    assert result["ask"] == payload["ask"]
    assert result["updated_at"] == stamp
    assert result["quote_age_seconds"] >= 3 * 60 * 60


def test_invalid_persisted_quote_is_not_restored():
    payload = _live_quote(datetime.now(timezone.utc).isoformat())
    payload["bid"] = 0

    assert manager._restore_persisted_quote("XAUUSD", payload) is False


def test_persisted_quote_restoration_is_symbol_scoped():
    payload = _live_quote(datetime.now(timezone.utc).isoformat())

    assert manager._restore_persisted_quote("NOTREAL", payload) is False


def test_quote_tracker_interval_matches_scanner_cadence():
    assert manager.POLL_SECONDS == 30
    assert manager.STALE_AFTER_SECONDS >= manager.POLL_SECONDS * 2



def test_quote_tracker_initial_delays_spread_symbols_across_poll_window():
    delays = [manager.quote_tracker_initial_delay(symbol) for symbol in manager.SYMBOLS]

    assert delays[0] == 0.0
    assert delays == sorted(delays)
    assert delays[-1] < manager.POLL_SECONDS
    assert delays[-1] - delays[0] >= manager.POLL_SECONDS * 0.8
    assert manager.QUOTE_TRACKER_MAX_CONCURRENCY == 2


def test_quote_tracker_unknown_symbol_has_no_initial_delay():
    assert manager.quote_tracker_initial_delay("UNKNOWN") == 0.0
