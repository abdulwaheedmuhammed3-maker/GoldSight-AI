import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_root_identifies_service() -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert response.json()["name"] == "GoldSight AI API"


def test_health_endpoint_reports_provider_expectations() -> None:
    from app.main import health
    import inspect

    assert inspect.iscoroutinefunction(health)
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert "XAUUSD" in payload["providers"]
    assert "BTCUSD" in payload["providers"]



def test_gold_cycle_endpoint_uses_completed_weekly_xauusd_data(monkeypatch) -> None:
    from app import main as main_module
    from app.main import app
    from fastapi.testclient import TestClient
    import math

    start = 1_700_000_000
    bars = []
    for index in range(120):
        center = 2_000 + 2 * index - 80 * math.cos(2 * math.pi * index / 26)
        bars.append({
            "time": start + index * 7 * 24 * 60 * 60,
            "open": center - 1,
            "high": center + 4,
            "low": center - 4,
            "close": center,
        })
    monkeypatch.setattr(main_module, "_fetch_cached_context_market", lambda symbol, timeframe: {
        "status": "LIVE", "provider": "test-fixture", "updated_at": "2026-12-04T00:00:00Z",
        "history_diagnostics": {"requested_lookback_days": 1600, "completed_weekly_candles": 120},
        "candles": bars,
    })
    response = TestClient(app).get("/api/v1/gci/xauusd")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "READY"
    assert payload["symbol"] == "XAUUSD"
    assert payload["timeframe"] == "1w"
    assert payload["provider"] == "test-fixture"
    assert payload["source_diagnostics"]["requested_lookback_days"] == 1600
    assert payload["source_diagnostics"]["completed_weekly_candles"] == 120
    assert payload["research_only"] is True
    assert payload["trade_signal"] is False
    assert 0 <= payload["score"] <= 450
    assert payload["validation"]["status"] == "READY"
    assert payload["validation"]["forward_weeks"] == 13
    assert payload["validation"]["research_only"] is True
    assert payload["validation"]["trade_signal"] is False



def test_gis_gci_shadow_report_endpoint_is_separate_from_trade_history(monkeypatch) -> None:
    from app import main as main_module
    from app.main import app
    from fastapi.testclient import TestClient

    expected = {
        "status": "COLLECTING",
        "records": 0,
        "matched_gci_records": 0,
    }
    monkeypatch.setattr(main_module, "database_configured", lambda: True)
    monkeypatch.setattr(
        "app.gis_gci_shadow.get_gis_gci_shadow_summary",
        lambda: expected,
    )
    response = TestClient(app).get("/api/v1/research/gis-gci/xauusd")
    assert response.status_code == 200
    assert response.json() == expected


def test_zone_confirmed_signal_survives_missing_or_conflicting_weekly_and_four_hour_context() -> None:
    from app.main import _apply_batch_timeframe_context

    signal = {
        "status": "BUY", "side": "BUY", "entry": 4050.0,
        "stop_loss": 4040.0, "take_profits": [4060.0, 4070.0, 4080.0],
        "rr": [1.0, 2.0, 3.0], "confidence": 72,
        "reasons": ["Completed demand/support rejection."],
    }
    result = _apply_batch_timeframe_context(
        signal, "15m",
        {"1M": "BULLISH", "1w": "BULLISH", "1d": "BEARISH", "4h": "UNKNOWN"},
    )

    assert result["status"] == "BUY"
    assert result["side"] == "BUY"
    assert result["entry"] == 4050.0
    assert result["stop_loss"] == 4040.0
    assert result["take_profits"] == [4060.0, 4070.0, 4080.0]
    assert result["confidence"] < 72
    assert result["timeframe_confluence"]["aligned_count"] == 2
    assert result["timeframe_confluence"]["minimum_required"] == 0
    assert result["timeframe_confluence"]["passed"] is False
    assert result["timeframe_confluence"]["role"] == "CONTEXT_ONLY"
    assert result["pending_conditions"] == []
    assert any("4h context is UNKNOWN (OFFLINE)" in reason for reason in result["reasons"])
    assert result["higher_timeframe_alignment"] == [
        {"timeframe": "1M", "trend": "BULLISH"},
        {"timeframe": "1w", "trend": "BULLISH"},
        {"timeframe": "1d", "trend": "BEARISH"},
        {"timeframe": "4h", "trend": "UNKNOWN"},
    ]

def test_weekly_and_four_hour_context_allow_setup_when_monthly_daily_disagree() -> None:
    from app.main import _apply_batch_timeframe_context

    signal = {
        "status": "BUY", "side": "BUY", "trend": "BULLISH",
        "entry": 4050.0, "stop_loss": 4040.0,
        "take_profits": [4060.0, 4070.0, 4080.0],
    }
    result = _apply_batch_timeframe_context(
        signal, "4h",
        {"1M": "BEARISH", "1w": "BULLISH", "1d": "BEARISH", "4h": "BULLISH"},
    )

    assert result["status"] == "BUY"
    assert result["entry"] == 4050.0
    assert result["timeframe_confluence"]["aligned_count"] == 2
    assert result["timeframe_confluence"]["minimum_required"] == 0
    assert result["timeframe_confluence"]["aligned_timeframes"] == ["1w", "4h"]
    assert [item["timeframe"] for item in result["higher_timeframe_alignment"]] == [
        "1M", "1w", "1d", "4h",
    ]

def test_counter_weekly_context_does_not_veto_zone_confirmed_sell() -> None:
    from app.main import _apply_batch_timeframe_context

    signal = {
        "status": "SELL", "side": "SELL", "trend": "BEARISH",
        "entry": 4050.0, "stop_loss": 4060.0,
        "take_profits": [4040.0, 4030.0, 4020.0],
        "confidence": 78, "reasons": ["Completed supply/resistance rejection."],
    }
    result = _apply_batch_timeframe_context(
        signal, "1h",
        {"1M": "BULLISH", "1w": "BULLISH", "1d": "BULLISH", "4h": "BEARISH"},
    )

    assert result["status"] == "SELL"
    assert result["entry"] == 4050.0
    assert result["stop_loss"] == 4060.0
    assert result["timeframe_confluence"]["aligned_count"] == 1
    assert result["timeframe_confluence"]["passed"] is False
    assert result["pending_conditions"] == []
    assert any("1w context is BULLISH against this SELL" in reason for reason in result["reasons"])

def test_highest_aligned_execution_timeframe_becomes_trade_name() -> None:
    from app.main import _select_highest_correlated_trade_timeframe

    results = {
        "4h": {"signal": {"status": "NO SETUP", "side": "NO SETUP"}},
        "1h": {"signal": {"status": "NO SETUP", "side": "NO SETUP"}},
        "15m": {"signal": {
            "status": "BUY", "side": "BUY", "timeframe": "15m",
            "timeframe_confluence": {
                "aligned_timeframes": ["1w", "4h", "15m"],
                "aligned_count": 3, "minimum_required": 3,
            },
            "entry": 4050.0, "stop_loss": 4040.0,
            "take_profits": [4060.0, 4070.0, 4080.0],
        }},
        "5m": {"signal": {"status": "NO SETUP", "side": "NO SETUP"}},
    }

    selected = _select_highest_correlated_trade_timeframe(results)

    assert selected == "4h"
    selected_signal = results["4h"]["signal"]
    assert selected_signal["trade_timeframe"] == "4h"
    assert selected_signal["trade_name"] == "4H BUY"
    assert selected_signal["trigger_timeframe"] == "15m"
    assert selected_signal["entry"] == 4050.0
    assert results["15m"]["signal"]["status"] == "NO SETUP"


def test_one_hour_is_selected_for_one_hour_fifteen_minute_five_minute_alignment() -> None:
    from app.main import _select_highest_correlated_trade_timeframe

    results = {
        "4h": {"signal": {"status": "NO SETUP", "side": "NO SETUP"}},
        "1h": {"signal": {"status": "NO SETUP", "side": "NO SETUP"}},
        "15m": {"signal": {"status": "NO SETUP", "side": "NO SETUP"}},
        "5m": {"signal": {
            "status": "SELL", "side": "SELL", "timeframe": "5m",
            "timeframe_confluence": {
                "aligned_timeframes": ["1h", "15m", "5m"],
                "aligned_count": 3, "minimum_required": 3,
            },
            "entry": 4050.0, "stop_loss": 4060.0,
            "take_profits": [4040.0, 4030.0, 4020.0],
        }},
    }

    selected = _select_highest_correlated_trade_timeframe(results)

    assert selected == "1h"
    selected_signal = results["1h"]["signal"]
    assert selected_signal["trade_name"] == "1H SELL"
    assert selected_signal["trigger_timeframe"] == "5m"
    assert results["5m"]["signal"]["status"] == "NO SETUP"


def test_highest_native_execution_signal_keeps_its_own_trade_timeframe() -> None:
    from app.main import _select_highest_correlated_trade_timeframe

    results = {
        "4h": {"signal": {
            "status": "BUY", "side": "BUY",
            "timeframe_confluence": {"aligned_timeframes": ["1w", "4h", "1h"]},
            "entry": 4050.0, "stop_loss": 4040.0,
            "take_profits": [4060.0, 4070.0, 4080.0],
        }},
        "1h": {"signal": {"status": "BUY", "side": "BUY"}},
        "15m": {"signal": {"status": "NO SETUP", "side": "NO SETUP"}},
        "5m": {"signal": {"status": "NO SETUP", "side": "NO SETUP"}},
    }

    selected = _select_highest_correlated_trade_timeframe(results)

    assert selected == "4h"
    assert results["4h"]["signal"]["trade_name"] == "4H BUY"
    assert results["4h"]["signal"]["trigger_timeframe"] == "4h"


def test_native_weekly_signal_keeps_its_own_trade_timeframe() -> None:
    from app.main import _select_highest_correlated_trade_timeframe

    results = {
        "1M": {"signal": {"status": "NO SETUP", "side": "NO SETUP"}},
        "1w": {"signal": {
            "status": "BUY", "side": "BUY", "timeframe": "1w",
            "timeframe_confluence": {"aligned_timeframes": ["1w", "4h"]},
            "entry": 4050.0, "stop_loss": 4040.0,
            "take_profits": [4060.0, 4070.0, 4080.0],
        }},
        "1d": {"signal": {"status": "NO SETUP", "side": "NO SETUP"}},
        "4h": {"signal": {"status": "NO SETUP", "side": "NO SETUP"}},
    }

    selected = _select_highest_correlated_trade_timeframe(results)

    assert selected == "1w"
    assert results["1w"]["signal"]["trade_name"] == "1W BUY"
    assert results["1w"]["signal"]["trigger_timeframe"] == "1w"

def test_batch_timeframe_context_keeps_candidate_pending_until_entry_confirmation() -> None:
    from app.main import _apply_batch_timeframe_context

    signal = {
        "status": "NO SETUP", "side": "NO SETUP",
        "setup_state": "DEVELOPING", "candidate_side": "BUY",
        "pending_conditions": ["Wait for a completed bullish confirmation candle."],
        "entry": None, "stop_loss": None, "take_profits": [],
    }
    result = _apply_batch_timeframe_context(
        signal, "15m",
        {"1M": "BULLISH", "1w": "BULLISH", "1d": "BULLISH", "4h": "BULLISH"},
    )

    assert result["status"] == "NO SETUP"
    assert result["setup_state"] == "DEVELOPING"
    assert result["candidate_side"] == "BUY"
    assert "Wait for a completed bullish confirmation candle." in result["pending_conditions"]
    assert result["entry"] is None

def test_batch_timeframe_context_preserves_aligned_actionable_signal() -> None:
    from app.main import _apply_batch_timeframe_context

    signal = {
        "status": "BUY", "side": "BUY", "entry": 4050.0,
        "stop_loss": 4040.0, "take_profits": [4060.0, 4070.0, 4080.0],
    }
    result = _apply_batch_timeframe_context(
        signal, "15m",
        {"1M": "BULLISH", "1w": "BULLISH", "1d": "BULLISH", "4h": "BULLISH"},
    )

    assert result["status"] == "BUY"
    assert result["entry"] == 4050.0
    assert result["higher_timeframe_alignment"] == [
        {"timeframe": "1M", "trend": "BULLISH"},
        {"timeframe": "1w", "trend": "BULLISH"},
        {"timeframe": "1d", "trend": "BULLISH"},
        {"timeframe": "4h", "trend": "BULLISH"},
    ]

def test_only_supported_symbols_are_exposed() -> None:
    response = client.get("/api/v1/market/ETHUSD?timeframe=15m")
    assert response.status_code == 404


def test_invalid_timeframe_is_rejected() -> None:
    response = client.get("/api/v1/market/XAUUSD?timeframe=3m")
    assert response.status_code == 422


def test_offline_gold_never_returns_fabricated_price(monkeypatch) -> None:
    from app import main
    from app.market import MarketUnavailable

    def offline(*args, **kwargs):
        raise MarketUnavailable("provider disconnected")

    monkeypatch.setattr(main, "fetch_market", offline)
    main._MARKET_SCAN_BATCH_CACHE.clear()
    monkeypatch.setattr(
        main,
        "instrument_market_status",
        lambda symbol, provider=None: {
            "market_status": "OPEN", "market_phase": "TRADING",
            "next_open_at": None, "schedule_timezone": "UTC",
            "schedule_source": "test session",
        },
    )
    response = client.get("/api/v1/market/XAUUSD?timeframe=15m")
    assert response.status_code == 503
    payload = response.json()
    assert payload["status"] == "OFFLINE"
    assert payload["price"] is None
    assert payload["candles"] == []
    assert payload["signal"]["status"] == "NO SETUP"


def test_risk_profile_matches_demo_account_and_all_supported_symbols() -> None:
    response = client.get("/api/v1/risk/profile")
    assert response.status_code == 200
    payload = response.json()
    assert payload["account_currency"] == "NGN"
    assert payload["account_balance"] == 300000
    assert payload["default_risk_pct"] == 1
    assert set(payload["symbols"]) == {"XAUUSD", "BTCUSD", "EURUSD", "GBPUSD", "EURGBP"}
    for symbol in ("EURUSD", "GBPUSD", "EURGBP"):
        assert payload["symbols"][symbol]["contract_size"] == 100000
        assert payload["symbols"][symbol]["minimum_volume"] == 0.01
        assert payload["symbols"][symbol]["volume_step"] == 0.01


def test_exness_xauusd_market_hours_use_winter_schedule() -> None:
    from datetime import datetime, timezone
    from app.market_hours import xauusd_market_status

    closed = xauusd_market_status(datetime(2026, 11, 1, 17, 0, tzinfo=timezone.utc))
    assert closed["market_status"] == "MARKET_CLOSED"
    assert closed["market_phase"] == "WEEKEND"
    assert closed["next_open_at"] == "2026-11-01T22:05:00Z"

    daily_break = xauusd_market_status(datetime(2026, 11, 2, 22, 30, tzinfo=timezone.utc))
    assert daily_break["market_status"] == "MARKET_CLOSED"
    assert daily_break["market_phase"] == "DAILY_BREAK"
    assert daily_break["next_open_at"] == "2026-11-02T23:02:00Z"


def test_exness_xauusd_market_hours_use_summer_schedule() -> None:
    from datetime import datetime, timezone
    from app.market_hours import xauusd_market_status

    open_session = xauusd_market_status(datetime(2026, 7, 6, 19, 0, tzinfo=timezone.utc))
    assert open_session["market_status"] == "OPEN"
    assert open_session["next_open_at"] is None

    daily_break = xauusd_market_status(datetime(2026, 7, 6, 21, 30, tzinfo=timezone.utc))
    assert daily_break["market_status"] == "MARKET_CLOSED"
    assert daily_break["next_open_at"] == "2026-07-06T22:02:00Z"



@pytest.mark.parametrize("field,value", [
    ("balance", True),
    ("risk_pct", False),
    ("entry", True),
    ("stop_loss", False),
    ("leverage", True),
    ("contract_size", False),
    ("quote_to_account_rate", True),
    ("volume_step", False),
    ("min_volume", True),
    ("max_volume", False),
    ("margin_per_lot_quote", True),
])
def test_position_size_api_rejects_boolean_numeric_inputs(field, value) -> None:
    payload = {
        "symbol": "XAUUSD", "side": "BUY", "balance": 1000, "risk_pct": 1,
        "entry": 4200, "stop_loss": 4190, "leverage": 200, "contract_size": 100,
        "quote_to_account_rate": 1, "volume_step": 0.01, "min_volume": 0.01,
        "max_volume": 1000, "margin_per_lot_quote": 400,
    }
    payload[field] = value
    response = client.post("/api/v1/risk/position-size", json=payload)
    assert response.status_code == 422



def test_backtest_api_forwards_execution_cost_parameters(monkeypatch) -> None:
    from app import main

    captured = {}

    def fake_fetch_timeframe_market(symbol, timeframe, limit):
        return {"candles": [{"time": 1, "open": 100, "high": 101, "low": 99, "close": 100}], "spread": 0.25}

    def fake_run_backtest(candles, symbol, timeframe, spread, **kwargs):
        captured.update({
            "symbol": symbol,
            "timeframe": timeframe,
            "spread": spread,
            "commission_r": kwargs["commission_r"],
            "slippage_price": kwargs["slippage_price"],
        })
        return {"symbol": symbol, "timeframe": timeframe, "net_r_total": -0.75,
                "execution_cost_model": {"commission_r_per_round_trip": kwargs["commission_r"],
                                        "slippage_price_units_per_side": kwargs["slippage_price"]}}

    monkeypatch.setattr(main, "fetch_timeframe_market", fake_fetch_timeframe_market)
    monkeypatch.setattr(main, "run_backtest", fake_run_backtest)

    response = client.get(
        "/api/v1/backtest/XAUUSD?timeframe=4h&commission_r=0.15&slippage_price=0.4"
    )

    assert response.status_code == 200
    assert captured == {
        "symbol": "XAUUSD", "timeframe": "4h", "spread": 0.25,
        "commission_r": 0.15, "slippage_price": 0.4,
    }
    assert response.json()["execution_cost_model"]["commission_r_per_round_trip"] == 0.15
    assert response.json()["execution_cost_model"]["slippage_price_units_per_side"] == 0.4


@pytest.mark.parametrize(
    "query",
    ["commission_r=-0.01", "slippage_price=-0.01"],
)
def test_backtest_api_rejects_negative_execution_costs(query: str) -> None:
    response = client.get(f"/api/v1/backtest/XAUUSD?timeframe=4h&{query}")
    assert response.status_code == 422


def test_backtest_api_maps_backtest_cost_validation_to_422(monkeypatch) -> None:
    from app import main

    monkeypatch.setattr(
        main, "fetch_timeframe_market",
        lambda symbol, timeframe, limit: {"candles": [], "spread": 0.0},
    )

    def invalid_costs(*args, **kwargs):
        raise ValueError("slippage_price must be finite and nonnegative.")

    monkeypatch.setattr(main, "run_backtest", invalid_costs)
    response = client.get("/api/v1/backtest/XAUUSD?timeframe=4h&slippage_price=0.2")
    assert response.status_code == 422
    assert "finite and nonnegative" in response.json()["detail"]



def test_walk_forward_validation_api_forwards_costs_and_train_fraction(monkeypatch) -> None:
    from app import main

    captured = {}

    def fake_fetch_timeframe_market(symbol, timeframe, limit):
        return {"candles": [{"time": 1, "open": 100, "high": 101, "low": 99, "close": 100}], "spread": 0.25}

    def fake_validation(candles, symbol, timeframe, spread, **kwargs):
        captured.update({"symbol": symbol, "timeframe": timeframe, "spread": spread, **kwargs})
        return {"method": "Chronological holdout", "verdict": "INSUFFICIENT OOS SAMPLE"}

    monkeypatch.setattr(main, "fetch_timeframe_market", fake_fetch_timeframe_market)
    monkeypatch.setattr(main, "run_walk_forward_validation", fake_validation)

    response = client.get(
        "/api/v1/backtest/XAUUSD/validation?timeframe=4h&commission_r=0.1&slippage_price=0.2&train_fraction=0.65"
    )

    assert response.status_code == 200
    assert captured["symbol"] == "XAUUSD"
    assert captured["timeframe"] == "4h"
    assert captured["spread"] == 0.25
    assert captured["commission_r"] == 0.1
    assert captured["slippage_price"] == 0.2
    assert captured["train_fraction"] == 0.65
    assert response.json()["method"] == "Chronological holdout"


@pytest.mark.parametrize("query", ["train_fraction=0.4", "train_fraction=0.9"])
def test_walk_forward_validation_api_rejects_invalid_train_fraction(query: str) -> None:
    response = client.get(f"/api/v1/backtest/XAUUSD/validation?{query}")
    assert response.status_code == 422


def test_walk_forward_validation_api_rejects_unsupported_symbol() -> None:
    response = client.get("/api/v1/backtest/ETHUSD/validation")
    assert response.status_code == 404


def test_rolling_walk_forward_api_forwards_fold_parameters(monkeypatch) -> None:
    from app import main
    captured = {}

    monkeypatch.setattr(
        main, "fetch_timeframe_market",
        lambda symbol, timeframe, limit: {"candles": [{"time": 1}], "spread": 0.1},
    )

    def fake_validation(candles, symbol, timeframe, spread, **kwargs):
        captured.update({"symbol": symbol, "timeframe": timeframe, "spread": spread, **kwargs})
        return {"robustness_verdict": "INSUFFICIENT OOS SAMPLE"}

    monkeypatch.setattr(main, "run_rolling_walk_forward_folds", fake_validation)
    response = client.get(
        "/api/v1/backtest/XAUUSD/rolling-validation?timeframe=4h&folds=4&train_fraction=0.65&commission_r=0.1"
    )
    assert response.status_code == 200
    assert captured["symbol"] == "XAUUSD"
    assert captured["folds"] == 4
    assert captured["train_fraction"] == 0.65
    assert captured["commission_r"] == 0.1


@pytest.mark.parametrize("query", ["folds=1", "folds=6", "train_fraction=0.9"])
def test_rolling_walk_forward_api_rejects_invalid_parameters(query: str) -> None:
    response = client.get(f"/api/v1/backtest/XAUUSD/rolling-validation?{query}")
    assert response.status_code == 422


@pytest.mark.parametrize(
    ("states", "session_closed", "expected"),
    [
        (["LIVE", "LIVE", "LIVE", "LIVE"], False, "LIVE"),
        (["LIVE", "STALE", "LIVE", "LIVE"], False, "STALE"),
        (["LIVE", "OFFLINE", "LIVE", "LIVE"], False, "PARTIAL"),
        (["OFFLINE", "OFFLINE", "OFFLINE", "OFFLINE"], False, "OFFLINE"),
        (["OFFLINE", "OFFLINE", "OFFLINE", "OFFLINE"], True, "MARKET_CLOSED"),
    ],
)
def test_batch_candle_feed_status_requires_all_timeframes_fresh(
    states, session_closed, expected
) -> None:
    from app.main import _batch_candle_feed_status

    assert _batch_candle_feed_status(states, session_closed=session_closed) == expected


def test_provider_status_distinguishes_binance_spot_from_exness_demo_cfd(monkeypatch):
    monkeypatch.setenv("MARKET_DATA_PROVIDER_BTCUSD", "binance")
    monkeypatch.setenv("MARKET_DATA_PROVIDER", "exness")
    monkeypatch.setenv("EXN_API_KEY", "key")
    monkeypatch.setenv("EXN_PRIVATE_KEY", "private")
    monkeypatch.setenv("EXN_ACCOUNT_ID", "account")

    response = client.get("/api/v1/provider/status")

    assert response.status_code == 200
    payload = response.json()
    assert payload["symbols"]["BTCUSD"]["provider"] == "Binance public spot API"
    assert payload["symbols"]["BTCUSD"]["role"] == "ANALYSIS_ONLY"
    assert payload["BTCUSD_demo"]["provider"] == "Exness Trader API"
    assert payload["BTCUSD_demo"]["enabled"] is False


def test_provider_status_enables_btc_demo_only_for_explicit_exness_cfd(monkeypatch):
    monkeypatch.setenv("MARKET_DATA_PROVIDER_BTCUSD", "exness")
    monkeypatch.setenv("MARKET_DATA_PROVIDER", "binance")
    monkeypatch.setenv("EXN_API_KEY", "key")
    monkeypatch.setenv("EXN_PRIVATE_KEY", "private")
    monkeypatch.setenv("EXN_ACCOUNT_ID", "account")

    response = client.get("/api/v1/provider/status")
    payload = response.json()

    assert payload["symbols"]["BTCUSD"]["provider"] == "Exness Trader API"
    assert payload["BTCUSD_demo"]["enabled"] is True


def test_health_reports_btc_analysis_and_demo_provider_separately(monkeypatch):
    monkeypatch.delenv("MARKET_DATA_PROVIDER_BTCUSD", raising=False)

    response = client.get("/api/v1/health")
    btc = response.json()["providers"]["BTCUSD"]

    assert btc["provider"] == "exness"
    assert btc["data_type"] == "CFD"
    assert "Exness CFD only" in btc["demo_execution"]


def test_batch_timeframe_context_does_not_veto_zone_signal_when_weekly_context_missing():
    from app.main import _apply_batch_timeframe_context

    signal = {
        "status": "BUY", "side": "BUY", "entry": 4050.0,
        "stop_loss": 4040.0, "take_profits": [4060.0, 4070.0, 4080.0],
        "reasons": ["Completed demand/support rejection."],
    }
    result = _apply_batch_timeframe_context(
        signal, "15m",
        {"1h": "BULLISH", "4h": "BULLISH", "1w": "UNKNOWN"},
    )

    assert result["status"] == "BUY"
    assert result.get("candidate_side") is None
    assert result["entry"] == 4050.0
    assert result["timeframe_confluence"]["passed"] is False
    assert any("1w context is UNKNOWN (OFFLINE)" in reason for reason in result["reasons"])
    assert result["pending_conditions"] == []


def test_context_frame_diagnostics_accepts_fresh_completed_weekly_history():
    from app.main import _context_frame_diagnostics

    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).timestamp()
    seconds = 604_800
    latest_completed_start = int(now // seconds) * seconds - seconds
    candles = []
    for index in range(40):
        close = 2000.0 + index
        candles.append({
            "time": latest_completed_start - (39 - index) * seconds,
            "open": close - 0.5,
            "high": close + 1.0,
            "low": close - 1.0,
            "close": close,
            "volume": 1,
            "closed": True,
        })

    result = _context_frame_diagnostics(
        {"status": "LIVE", "candles": candles}, "1w", now_ts=now,
    )

    assert result["status"] == "LIVE"
    assert result["trend"] == "BULLISH"
    assert result["age_seconds"] >= 0


def test_context_frame_diagnostics_rejects_stale_weekly_history():
    from app.main import _context_frame_diagnostics

    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).timestamp()
    seconds = 604_800
    latest_start = int((now - 25 * 86400) // seconds) * seconds - seconds
    candles = []
    for index in range(40):
        close = 2000.0 + index
        candles.append({
            "time": latest_start - (39 - index) * seconds,
            "open": close - 0.5,
            "high": close + 1.0,
            "low": close - 1.0,
            "close": close,
            "volume": 1,
            "closed": True,
        })

    result = _context_frame_diagnostics(
        {"status": "LIVE", "candles": candles}, "1w", now_ts=now,
    )

    assert result["status"] == "STALE"
    assert result["trend"] == "UNKNOWN"

def test_xauusd_provider_status_reports_global_oanda_selection(monkeypatch):
    monkeypatch.setenv("MARKET_DATA_PROVIDER", "oanda")
    monkeypatch.delenv("MARKET_DATA_PROVIDER_XAUUSD", raising=False)
    monkeypatch.setenv("OANDA_API_TOKEN", "test-token")
    monkeypatch.setenv("OANDA_ACCOUNT_ID", "test-account")

    response = client.get("/api/v1/provider/status")

    assert response.status_code == 200
    payload = response.json()
    assert payload["symbols"]["XAUUSD"]["provider"] == "OANDA v20 API"
    assert payload["symbols"]["XAUUSD"]["data_type"] == "METALS_CFD"
    assert payload["symbols"]["XAUUSD"]["configured"] is True


def test_xau_siftingio_worker_is_skipped_when_oanda_is_primary(monkeypatch):
    from app import main

    called = []
    monkeypatch.setenv("MARKET_DATA_PROVIDER", "oanda")
    monkeypatch.delenv("MARKET_DATA_PROVIDER_XAUUSD", raising=False)
    monkeypatch.setattr(main, "start_xau_stream", lambda: called.append(True))

    main._start_xau_stream_if_selected()

    assert called == []


def test_xau_siftingio_worker_stays_disabled_for_legacy_override(monkeypatch):
    from app import main

    called = []
    monkeypatch.setenv("MARKET_DATA_PROVIDER", "oanda")
    monkeypatch.setenv("MARKET_DATA_PROVIDER_XAUUSD", "siftingio")
    monkeypatch.setattr(main, "start_xau_stream", lambda: called.append(True))

    main._start_xau_stream_if_selected()

    assert called == []


def test_multi_asset_cycle_endpoint_returns_non_gold_research_indices(monkeypatch) -> None:
    from datetime import datetime, timezone
    import math
    from app import main as main_module
    from app.main import app, MCI_SYMBOLS
    from fastapi.testclient import TestClient

    now = int(datetime.now(timezone.utc).timestamp())
    week = 7 * 24 * 60 * 60
    bars = []
    for index in range(160):
        center = 2_000 + 2 * index - 75 * math.cos(2 * math.pi * index / 26)
        bars.append({
            "time": now - (163 - index) * week,
            "open": center - 1, "high": center + 5,
            "low": center - 5, "close": center, "closed": True,
        })

    main_module._MCI_WEEKLY_HISTORY_CACHE.clear()
    monkeypatch.setattr(
        main_module,
        "fetch_cycle_weekly_history",
        lambda symbol, limit=500: {
            "symbol": symbol, "provider": "test weekly history",
            "status": "HISTORY_ONLY", "timeframe": "1w",
            "candles": bars, "updated_at": "2026-12-05T00:00:00Z",
        },
    )
    response = TestClient(app).get("/api/v1/mci")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "READY"
    assert payload["asset_count"] == len(MCI_SYMBOLS) == 10
    assert set(payload["assets"]) == set(MCI_SYMBOLS)
    assert "XAUUSD" not in payload["assets"]
    assert payload["assets"]["BTCUSD"]["asset_class"] == "CRYPTO"
    assert payload["assets"]["EURUSD"]["status"] == "READY"
    assert payload["research_only"] is True
    assert payload["trade_signal"] is False


def test_single_instrument_mci_endpoint_returns_only_requested_symbol(monkeypatch) -> None:
    from datetime import datetime, timezone
    import math
    from app import main as main_module
    from app.main import app
    from fastapi.testclient import TestClient

    now = int(datetime.now(timezone.utc).timestamp())
    week = 7 * 24 * 60 * 60
    bars = []
    for index in range(160):
        close = 2_000 + 2 * index - 75 * math.cos(2 * math.pi * index / 26)
        bars.append({
            "time": now - (163 - index) * week,
            "open": close - 1, "high": close + 5,
            "low": close - 5, "close": close, "closed": True,
        })

    main_module._MCI_WEEKLY_HISTORY_CACHE.clear()
    monkeypatch.setattr(
        main_module,
        "fetch_cycle_weekly_history",
        lambda symbol, limit=500: {
            "symbol": symbol, "provider": "test weekly history",
            "status": "HISTORY_ONLY", "timeframe": "1w",
            "candles": bars, "updated_at": "2026-12-05T00:00:00Z",
        },
    )
    client = TestClient(app)
    response = client.get("/api/v1/mci/EURUSD")
    assert response.status_code == 200
    payload = response.json()
    assert payload["symbol"] == "EURUSD"
    assert payload["status"] == "READY"
    assert 0 <= payload["score"] <= 100
    assert payload["research_only"] is True
    assert payload["trade_signal"] is False
    assert client.get("/api/v1/mci/XAUUSD").status_code == 404


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/v1/demo/account"),
        ("GET", "/api/v1/demo/trades/history"),
        ("POST", "/api/v1/demo/automation?enabled=true"),
        ("POST", "/api/v1/demo/risk?risk_pct=1"),
        ("POST", "/api/v1/demo/trades/1/take"),
        ("POST", "/api/v1/demo/trades/1/exit"),
        ("GET", "/api/v1/demo/sizing-preview?symbol=XAUUSD&side=BUY&entry=4200&stop_loss=4190"),
        ("POST", "/api/v1/push/subscribe"),
        ("POST", "/api/v1/push/test"),
        ("DELETE", "/api/v1/push/subscribe"),
        ("POST", "/api/v1/push/fcm/register"),
        ("POST", "/api/v1/push/fcm/test"),
        ("GET", "/api/v1/notifications"),
        ("GET", "/api/v1/setups/history"),
        ("GET", "/api/v1/setups/performance"),
    ],
)
def test_shared_demo_and_private_setup_routes_reject_missing_access_key(
    monkeypatch, method, path
) -> None:
    monkeypatch.setenv("DEMO_WRITE_TOKEN", "test-demo-write-token-with-more-than-24-chars")
    monkeypatch.delenv("DEMO_RESET_TOKEN", raising=False)

    body = {} if path.startswith("/api/v1/push/") else None
    response = client.request(method, path, json=body)

    assert response.status_code == 403
    assert response.json()["detail"] == "Demo write authorization failed."


def test_shared_demo_route_accepts_configured_write_key(monkeypatch) -> None:
    from app import demo_trading

    monkeypatch.setenv("DEMO_WRITE_TOKEN", "test-demo-write-token-with-more-than-24-chars")
    monkeypatch.setattr(demo_trading, "get_demo_account", lambda device_id: {"status": "ok"})

    response = client.get(
        "/api/v1/demo/account",
        headers={"X-Demo-Write-Token": "test-demo-write-token-with-more-than-24-chars", "X-TradeSight-Device-ID": "2af81a9e-4b1d-4f63-8a12-57cde3958d21"},
    )

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}



def test_demo_account_creation_uses_the_custom_device_starting_balance(monkeypatch) -> None:
    from app import demo_trading

    write_token = "test-demo-write-token-with-more-than-24-chars"
    device_id = "2af81a9e-4b1d-4f63-8a12-57cde3958d21"
    monkeypatch.setenv("DEMO_WRITE_TOKEN", write_token)
    calls = []

    def fake_create(account_device_id, starting_balance):
        calls.append((account_device_id, starting_balance))
        return {
            "status": "ok", "currency": "NGN",
            "balance": starting_balance, "starting_balance": starting_balance,
            "trades": [], "open_count": 0,
        }

    monkeypatch.setattr(demo_trading, "create_demo_account", fake_create)
    response = client.post(
        "/api/v1/demo/account?starting_balance=175000.50",
        headers={
            "X-Demo-Write-Token": write_token,
            "X-TradeSight-Device-ID": device_id,
        },
    )

    assert response.status_code == 200
    assert response.json()["balance"] == 175000.50
    assert response.json()["starting_balance"] == 175000.50
    assert calls == [(device_id, 175000.50)]


def test_demo_account_route_requires_an_installation_identity(monkeypatch) -> None:
    monkeypatch.setenv("DEMO_WRITE_TOKEN", "test-demo-write-token-with-more-than-24-chars")
    response = client.get(
        "/api/v1/demo/account",
        headers={"X-Demo-Write-Token": "test-demo-write-token-with-more-than-24-chars"},
    )
    assert response.status_code == 400
    assert "device identifier" in response.json()["detail"].lower()


def test_demo_trade_history_route_returns_paginated_rows(monkeypatch) -> None:
    from app import demo_trading

    write_token = "test-demo-write-token-with-more-than-24-chars"
    monkeypatch.setenv("DEMO_WRITE_TOKEN", write_token)
    expected = {
        "status": "ok", "count": 3,
        "items": [{"id": 3, "symbol": "XAUUSD", "status": "CLOSED"}],
        "limit": 2, "offset": 2,
    }
    monkeypatch.setattr(
        demo_trading, "list_demo_trade_history",
        lambda limit, offset, device_id: {**expected, "limit": limit, "offset": offset},
    )
    response = client.get(
        "/api/v1/demo/trades/history?limit=2&offset=2",
        headers={"X-Demo-Write-Token": write_token, "X-TradeSight-Device-ID": "2af81a9e-4b1d-4f63-8a12-57cde3958d21"},
    )
    assert response.status_code == 200
    assert response.json() == expected


def test_demo_sizing_preview_accepts_configured_write_key(monkeypatch) -> None:
    from app import demo_trading

    write_token = "test-demo-write-token-with-more-than-24-chars"
    monkeypatch.setenv("DEMO_WRITE_TOKEN", write_token)
    monkeypatch.setattr(demo_trading, "get_demo_account", lambda device_id: {
        "status": "ok",
        "currency": "NGN",
        "balance": 300000.0,
        "open_count": 1,
        "max_open_trades": 3,
        "risk_per_trade_pct": 1.0,
        "max_margin_utilization_pct": 50.0,
        "trades": [{"status": "OPEN", "estimated_margin": 12500.0}],
    })
    monkeypatch.setattr(
        demo_trading,
        "demo_sizing_preview",
        lambda **kwargs: {"status": "PASS", "symbol": kwargs["symbol"]},
    )

    response = client.get(
        "/api/v1/demo/sizing-preview?symbol=XAUUSD&side=BUY&entry=4200&stop_loss=4190",
        headers={"X-Demo-Write-Token": write_token, "X-TradeSight-Device-ID": "2af81a9e-4b1d-4f63-8a12-57cde3958d21"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["account_balance_ngn"] == 300000.0
    assert payload["open_positions"] == 1
    assert payload["preview"] == {"status": "PASS", "symbol": "XAUUSD"}


def test_legacy_demo_api_header_remains_compatible_with_write_token(monkeypatch) -> None:
    from app import demo_trading

    monkeypatch.setenv("DEMO_WRITE_TOKEN", "test-demo-write-token-with-more-than-24-chars")
    monkeypatch.setattr(demo_trading, "get_demo_account", lambda device_id: {"status": "ok"})

    response = client.get(
        "/api/v1/demo/account",
        headers={"X-Demo-API-Token": "test-demo-write-token-with-more-than-24-chars", "X-TradeSight-Device-ID": "2af81a9e-4b1d-4f63-8a12-57cde3958d21"},
    )

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_internal_market_batch_cache_coalesces_concurrent_scans_and_returns_copies(monkeypatch) -> None:
    from concurrent.futures import ThreadPoolExecutor
    import time
    from app import main

    main._MARKET_SCAN_BATCH_CACHE.clear()
    main._MARKET_SCAN_BATCH_LOCKS.clear()
    calls = []

    def fake_market_batch(symbol):
        calls.append(symbol)
        time.sleep(0.03)
        return {"symbol": symbol, "timeframes": {"5m": {"status": "LIVE"}}}

    monkeypatch.setattr(main, "market_batch", fake_market_batch)
    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(lambda _: main._cached_market_scan_batch("eurusd"), range(8)))

    assert calls == ["EURUSD"]
    results[0]["timeframes"]["5m"]["status"] = "OFFLINE"
    assert results[1]["timeframes"]["5m"]["status"] == "LIVE"


def test_scanner_batch_cache_is_separate_from_chart_cache_and_can_refresh(monkeypatch) -> None:
    from app import main

    main._MARKET_SCAN_BATCH_CACHE.clear()
    main._MARKET_SCAN_BATCH_LOCKS.clear()
    calls = []

    def fake_market_batch(symbol, scanner_mode=False):
        calls.append((symbol, scanner_mode))
        return {"symbol": symbol, "scanner_mode": scanner_mode}

    monkeypatch.setattr(main, "market_batch", fake_market_batch)

    chart = main._cached_market_scan_batch("eurusd")
    first_scan = main._cached_market_scan_batch("eurusd", scanner_mode=True)
    second_scan = main._cached_market_scan_batch("eurusd", scanner_mode=True)

    assert chart["scanner_mode"] is False
    assert first_scan == second_scan
    assert first_scan["scanner_mode"] is True
    assert calls == [("EURUSD", False), ("EURUSD", True)]

    main.clear_scanner_market_batch_cache()
    main._cached_market_scan_batch("eurusd", scanner_mode=True)
    assert calls[-1] == ("EURUSD", True)
    assert len(calls) == 3


def test_scanner_timeframes_include_all_entry_gates_and_context_only() -> None:
    from app import main

    assert main.SCANNER_TIMEFRAMES == ("1M", "1w", "1d", "4h", "1h", "15m", "5m")
    assert {"1w", "4h", "1h", "15m", "5m"}.issubset(main.SCANNER_TIMEFRAMES)
    assert set(main.SCANNER_TIMEFRAMES).issubset(main.EXECUTION_TIMEFRAMES)
    assert len(main.SCANNER_TIMEFRAMES) < len(main.EXECUTION_TIMEFRAMES)
    assert "1m" not in main.SCANNER_TIMEFRAMES
    assert set(main.FETCH_CACHE_TIMEFRAMES) == set(main.CONTEXT_TIMEFRAMES) | {"1h", "15m"}
    assert set(main._CONTEXT_FRAME_SECONDS) == set(main.CONTEXT_TIMEFRAMES)


def test_instrument_market_sessions_distinguish_crypto_forex_and_weekend_closure() -> None:
    from datetime import datetime, timezone
    from app.market_hours import instrument_market_status

    saturday = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
    assert instrument_market_status("BTCUSD", now=saturday)["market_status"] == "OPEN"
    assert instrument_market_status("EURUSD", now=saturday)["market_status"] == "MARKET_CLOSED"

    forex_before_open = datetime(2026, 12, 6, 21, 59, tzinfo=timezone.utc)
    closed = instrument_market_status("GBPUSD", now=forex_before_open)
    assert closed["market_status"] == "MARKET_CLOSED"
    assert closed["market_phase"] == "WEEKEND"
    assert closed["next_open_at"] == "2026-12-06T22:00:00Z"

    forex_open = datetime(2026, 12, 6, 22, 0, tzinfo=timezone.utc)
    assert instrument_market_status("EURUSD", now=forex_open)["market_status"] == "OPEN"


def test_non_exness_gold_session_reports_daily_maintenance_break() -> None:
    from datetime import datetime, timezone
    from app.market_hours import instrument_market_status

    maintenance = datetime(2026, 12, 7, 22, 30, tzinfo=timezone.utc)
    result = instrument_market_status("XAUUSD", provider="OANDA v20 API", now=maintenance)

    assert result["market_status"] == "MARKET_CLOSED"
    assert result["market_phase"] == "DAILY_BREAK"
    assert result["schedule_timezone"] == "America/New_York"
    assert result["next_open_at"] == "2026-12-07T23:00:00Z"


def test_batch_candle_feed_status_prioritizes_scheduled_market_closure() -> None:
    from app.main import _batch_candle_feed_status

    assert _batch_candle_feed_status(
        ["LIVE", "LIVE", "LIVE", "LIVE"], session_closed=True,
    ) == "MARKET_CLOSED"


def test_quote_tracker_session_gate_skips_weekend_forex_but_keeps_crypto_open() -> None:
    from datetime import datetime, timezone
    from app.market_data_manager import _instrument_session_open

    saturday = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
    assert _instrument_session_open("EURUSD", now=saturday) is False
    assert _instrument_session_open("BTCUSD", now=saturday) is True


def test_storage_health_checks_database_without_returning_private_setup_rows(monkeypatch) -> None:
    from app import main

    monkeypatch.setattr(main, "database_configured", lambda: True)
    monkeypatch.setattr(
        main,
        "list_setups",
        lambda limit: [{"symbol": "PRIVATE-SYMBOL", "secret": "must not be returned"}],
    )

    response = client.get("/api/v1/health/storage")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "storage": "available"}
    assert "PRIVATE-SYMBOL" not in response.text


def test_closed_batch_keeps_historical_chart_candles_without_scanning(monkeypatch) -> None:
    from datetime import datetime, timezone
    from app import main

    quote = {
        "symbol": "EURUSD",
        "status": "OFFLINE",
        "price": 1.08765,
        "bid": 1.08760,
        "ask": 1.08770,
        "spread": 0.00010,
        "provider": "test provider",
        "updated_at": "2026-12-04T21:00:00Z",
        "detail": "Weekend closure",
    }
    session = {
        "market_status": "MARKET_CLOSED",
        "market_phase": "WEEKEND",
        "next_open_at": "2026-12-06T22:00:00Z",
        "schedule_timezone": "America/New_York",
        "schedule_source": "test weekly session",
    }
    seconds_by_tf = {
        "1m": 60, "5m": 300, "15m": 900, "30m": 1800, "45m": 2700,
        "1h": 3600, "2h": 7200, "4h": 14400, "1d": 86400,
        "1w": 604800, "1M": 2678400,
    }
    now = int(datetime.now(timezone.utc).timestamp())
    fetched = []

    def fake_history(symbol, timeframe):
        fetched.append((symbol, timeframe))
        seconds = seconds_by_tf[timeframe]
        start = now - seconds * 65
        candles = []
        for index in range(60):
            opening = 1.05 + index * 0.0005
            candles.append({
                "time": start + index * seconds,
                "open": opening,
                "high": opening + 0.0004,
                "low": opening - 0.0002,
                "close": opening + 0.0002,
                "volume": 10,
                "closed": True,
            })
        return {
            "symbol": symbol, "timeframe": timeframe, "status": "LIVE",
            "provider": "test historical provider",
            "price": candles[-1]["close"],
            "bid": None, "ask": None, "spread": None,
            "updated_at": datetime.fromtimestamp(candles[-1]["time"], timezone.utc).isoformat(),
            "candles": candles,
        }

    monkeypatch.setattr(main, "get_tracked_quote", lambda symbol: dict(quote))
    monkeypatch.setattr(main, "instrument_market_status", lambda symbol, provider=None: dict(session))
    monkeypatch.setattr(main, "_fetch_cached_context_market", fake_history)
    monkeypatch.setattr(main, "fetch_timeframe_market", fake_history)

    def unexpected_scan(*args, **kwargs):
        raise AssertionError("Signal analysis must remain disabled while the market is closed.")

    monkeypatch.setattr(main, "analyze", unexpected_scan)

    payload = main.market_batch("EURUSD")

    assert payload["status"] == "MARKET_CLOSED"
    assert payload["provider_fetches"] == 11
    assert len(fetched) == 11
    assert payload["live_market_watch_quote"]["price"] == quote["price"]
    expected_history_close = 1.05 + 59 * 0.0005 + 0.0002
    assert payload["timeframes"]["5m"]["price"] == pytest.approx(expected_history_close)
    assert payload["timeframes"]["5m"]["price"] != quote["price"]
    assert payload["timeframes"]["5m"]["quote_status"] == "OFFLINE"
    assert payload["timeframes"]["5m"]["status"] == "MARKET_CLOSED"
    assert payload["timeframes"]["5m"]["candles"]
    assert payload["timeframes"]["1w"]["status"] == "MARKET_CLOSED"
    assert payload["timeframes"]["1w"]["candles"]
    assert payload["timeframes"]["1w"]["context_trend"] == "BULLISH"
    assert payload["context_timeframes"]["1w"]["trend"] == "BULLISH"
    assert payload["selected_trade"] is None
    assert payload["timeframes"]["5m"]["signal"]["status"] == "NO SETUP"
    assert payload["timeframes"]["5m"]["signal"]["signal_fresh"] is False


def test_public_market_batch_route_returns_closed_session_payload(monkeypatch) -> None:
    from app import main

    payload = {
        "symbol": "EURUSD",
        "status": "MARKET_CLOSED",
        "market_status": "MARKET_CLOSED",
        "market_phase": "WEEKEND",
        "next_open_at": "2026-12-06T22:00:00Z",
        "provider_fetches": 0,
        "timeframes": {
            timeframe: {
                "symbol": "EURUSD",
                "timeframe": timeframe,
                "status": "MARKET_CLOSED",
                "market_status": "MARKET_CLOSED",
                "price": 1.08765,
            }
            for timeframe in ("5m", "15m", "1h", "4h", "1w")
        },
    }
    calls = []
    monkeypatch.setattr(
        main,
        "_cached_market_scan_batch",
        lambda symbol: calls.append(symbol) or payload,
    )

    response = client.get("/api/v1/market/EURUSD/batch")

    assert response.status_code == 200
    assert response.json() == payload
    assert calls == ["EURUSD"]


def test_all_forex_instruments_report_weekend_closure_consistently() -> None:
    from datetime import datetime, timezone
    from app.market_hours import instrument_market_status

    saturday = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
    forex_symbols = (
        "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD",
        "USDCHF", "NZDUSD", "USDNGN", "EURGBP",
    )

    for symbol in forex_symbols:
        assert instrument_market_status(symbol, now=saturday)["market_status"] == "MARKET_CLOSED"

    assert instrument_market_status("XAUUSD", provider="Exness Trader API", now=saturday)["market_status"] == "MARKET_CLOSED"
    assert instrument_market_status("BTCUSD", now=saturday)["market_status"] == "OPEN"


@pytest.mark.parametrize("symbol", [
    "XAUUSD", "BTCUSD", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD",
    "USDCAD", "USDCHF", "NZDUSD", "USDNGN", "EURGBP",
])
def test_market_session_endpoint_returns_symbol_schedule_without_candle_scan(monkeypatch, symbol) -> None:
    from app import main
    monkeypatch.delenv("MARKET_DATA_PROVIDER_XAUUSD", raising=False)
    monkeypatch.delenv("MARKET_DATA_PROVIDER", raising=False)
    monkeypatch.setattr(main, "get_tracked_quote", lambda requested_symbol: {})

    expected = {
        "market_status": "MARKET_CLOSED" if symbol != "BTCUSD" else "OPEN",
        "market_phase": "WEEKEND" if symbol != "BTCUSD" else "CRYPTO_24_7",
        "next_open_at": "2026-12-06T22:00:00Z" if symbol != "BTCUSD" else None,
        "schedule_timezone": "America/New_York" if symbol != "BTCUSD" else "UTC",
        "schedule_source": "test schedule",
    }
    calls = []
    monkeypatch.setattr(
        main,
        "instrument_market_status",
        lambda requested_symbol, provider=None: calls.append((requested_symbol, provider)) or expected,
    )

    response = client.get(f"/api/v1/market/{symbol}/session")

    assert response.status_code == 200
    assert response.json() == {"symbol": symbol, **expected}
    assert calls == [(symbol, "exness" if symbol == "XAUUSD" else None)]


def test_market_session_endpoint_rejects_unknown_symbol() -> None:
    response = client.get("/api/v1/market/UNKNOWN/session")

    assert response.status_code == 404


def test_legacy_api_and_reset_tokens_cannot_authorize_shared_demo_access(monkeypatch) -> None:
    monkeypatch.delenv("DEMO_WRITE_TOKEN", raising=False)
    monkeypatch.setenv("DEMO_API_TOKEN", "legacy-api-secret-with-more-than-24-characters")
    monkeypatch.setenv("DEMO_RESET_TOKEN", "separate-reset-secret-with-more-than-24-chars")

    legacy_api_response = client.get(
        "/api/v1/demo/account",
        headers={"X-Demo-Write-Token": "legacy-api-secret-with-more-than-24-characters"},
    )
    reset_response = client.get(
        "/api/v1/demo/account",
        headers={"X-Demo-Write-Token": "separate-reset-secret-with-more-than-24-chars"},
    )

    assert legacy_api_response.status_code == 503
    assert reset_response.status_code == 503
    assert "DEMO_WRITE_TOKEN" in legacy_api_response.json()["detail"]


def test_demo_write_token_cannot_authorize_destructive_reset(monkeypatch) -> None:
    write_token = "test-demo-write-token-with-more-than-24-chars"
    monkeypatch.setenv("DEMO_WRITE_TOKEN", write_token)
    monkeypatch.delenv("DEMO_RESET_TOKEN", raising=False)

    response = client.post(
        "/api/v1/demo/reset",
        headers={"X-Demo-Reset-Token": write_token},
    )

    assert response.status_code == 503
    assert "DEMO_RESET_TOKEN" in response.json()["detail"]


def test_low_timeframe_zone_signal_keeps_native_timeframe_when_weekly_four_hour_conflict():
    from app.main import _select_highest_correlated_trade_timeframe

    results = {
        "1w": {"signal": {"status": "NO SETUP", "side": "NO SETUP"}},
        "4h": {"signal": {"status": "NO SETUP", "side": "NO SETUP"}},
        "1h": {"signal": {"status": "NO SETUP", "side": "NO SETUP"}},
        "15m": {"signal": {"status": "NO SETUP", "side": "NO SETUP"}},
        "5m": {"signal": {
            "status": "SELL", "side": "SELL", "timeframe": "5m",
            "timeframe_confluence": {"aligned_timeframes": [], "passed": False},
            "entry": 4050.0, "stop_loss": 4060.0,
            "take_profits": [4040.0, 4030.0, 4020.0],
        }},
    }

    selected = _select_highest_correlated_trade_timeframe(results)

    assert selected == "5m"
    assert results["5m"]["signal"]["status"] == "SELL"
    assert results["5m"]["signal"]["trigger_timeframe"] == "5m"


def test_market_endpoint_exposes_zone_candidates_for_all_eleven_timeframes(monkeypatch):
    from app import main as main_module

    execution_timeframes = (
        "1M", "1w", "1d", "4h", "2h", "1h", "45m", "30m", "15m", "5m", "1m",
    )
    frames = {
        timeframe: {
            "symbol": "BTCUSD",
            "timeframe": timeframe,
            "status": "LIVE",
            "candle_status": "LIVE",
            "candles": [],
            "signal": {
                "status": "NO SETUP",
                "side": "NO SETUP",
                "setup_state": "WATCHING",
                "candidate_side": "SELL" if timeframe == "1h" else None,
                "supply_demand_context": ({
                    "side": "SUPPLY",
                    "status": "NEAR_ZONE",
                    "nearest_zone": {
                        "lower": 100.0, "upper": 102.0, "midpoint": 101.0,
                        "pivot_count": 3, "touch_count": 2, "strength_score": 80,
                        "last_seen": 1_800_000_000, "last_reaction": 1_800_000_000,
                    },
                    "distance_atr": 0.3,
                } if timeframe == "1h" else None),
                "pending_conditions": ["Wait for a completed rejection at supply/resistance."],
                "reasons": ["Zone reaction is not yet confirmed."],
                "signal_time": "2026-12-05T12:00:00Z",
                "trend": "BEARISH",
            },
        }
        for timeframe in execution_timeframes
    }
    fake_batch = {
        "symbol": "BTCUSD",
        "timeframes": frames,
        "selected_trade_timeframe": None,
        "setup_capacity": {
            "maximum_per_instrument": 3,
            "active_count": 1,
            "available_slots": 2,
            "blocked": False,
            "scope": "PER_INSTRUMENT",
        },
        "liquidity_delivery": None,
        "gci_context": None,
    }
    fake_chart = {
        "symbol": "BTCUSD", "timeframe": "30m", "status": "LIVE",
        "provider": "test-provider", "price": 101.0, "bid": 100.9, "ask": 101.1,
        "spread": 0.2, "updated_at": "2026-12-05T12:00:00Z",
        "candles": [],
    }
    monkeypatch.setattr(main_module, "_cached_market_batch", lambda symbol: fake_batch)
    monkeypatch.setattr(main_module, "fetch_timeframe_market", lambda symbol, timeframe: fake_chart)

    response = client.get("/api/v1/market/BTCUSD?timeframe=30m")

    assert response.status_code == 200
    payload = response.json()
    assert len(payload["timeframe_candidates"]) == 11
    assert [item["timeframe"] for item in payload["developing_zone_opportunities"]] == ["1h"]
    assert payload["setup_capacity"]["maximum_per_instrument"] == 3
    assert payload["setup_capacity"]["active_count"] == 1
    assert payload["setup_capacity"]["available_slots"] == 2
    assert payload["setup_capacity"]["scope"] == "PER_INSTRUMENT"
    candidate = next(item for item in payload["timeframe_candidates"] if item["timeframe"] == "1h")
    assert candidate["candidate_side"] == "SELL"
    assert candidate["setup_state"] == "WATCHING"
    assert candidate["supply_demand_context"]["side"] == "SUPPLY"
    assert candidate["is_confirmed"] is False


def test_developing_zone_shortlist_keeps_three_strongest_distinct_zones():
    from app.main import _rank_developing_zone_opportunities

    def candidate(timeframe, strength, lower, upper, *, side="BUY", distance=0.2):
        return {
            "timeframe": timeframe,
            "status": "NO SETUP",
            "setup_state": "WATCHING",
            "candidate_side": side,
            "is_confirmed": False,
            "higher_timeframe_trend": "BULLISH" if side == "BUY" else "BEARISH",
            "supply_demand_context": {
                "side": "DEMAND" if side == "BUY" else "SUPPLY",
                "distance_atr": distance,
                "nearest_zone": {
                    "lower": lower, "upper": upper, "strength_score": strength,
                    "touch_count": 3, "pivot_count": 3,
                },
            },
        }

    existing = [
        candidate("2h", 50, 100, 110),
        candidate("1h", 60, 100, 109),  # overlaps the 2H zone; keep the stronger one
        candidate("30m", 100, 118, 128),
        candidate("15m", 98, 118, 128),  # duplicate of the 30M zone
        candidate("5m", 90, 140, 150),
        candidate("4h", 40, 160, 170),
    ]
    selected = _rank_developing_zone_opportunities(existing, limit=3)

    assert len(selected) == 3
    assert [item["timeframe"] for item in selected] == ["30m", "5m", "1h"]
    assert [item["quality_score"] for item in selected] == sorted(
        [item["quality_score"] for item in selected], reverse=True
    )

    # A materially stronger distinct zone takes a slot from the weakest prior candidate.
    stronger_new_zone = candidate("1w", 99, 180, 190)
    refreshed = _rank_developing_zone_opportunities(existing + [stronger_new_zone], limit=3)
    assert [item["timeframe"] for item in refreshed] == ["30m", "1w", "5m"]


def test_developing_zone_shortlist_excludes_confirmed_and_unmapped_candidates():
    from app.main import _rank_developing_zone_opportunities

    candidates = [
        {
            "timeframe": "1h", "candidate_side": "BUY", "setup_state": "WATCHING",
            "is_confirmed": True, "supply_demand_context": {
                "nearest_zone": {"lower": 10, "upper": 11, "strength_score": 99}
            },
        },
        {
            "timeframe": "15m", "candidate_side": "SELL", "setup_state": "WATCHING",
            "is_confirmed": False, "supply_demand_context": None,
        },
    ]

    assert _rank_developing_zone_opportunities(candidates) == []



def test_completed_candle_diagnostics_are_not_confused_with_a_forming_signal():
    from app.main import _attach_completed_candle_diagnostics

    payload = {
        "candles": [
            {"time": 1000, "open": 1, "high": 2, "low": 1, "close": 2, "closed": True},
            {"time": 1300, "open": 2, "high": 3, "low": 2, "close": 3, "closed": False},
        ],
        "signal": {
            "status": "NO SETUP",
            "setup_state": "FORMING",
            "candidate_side": "BUY",
            "signal_time": "1970-01-01T00:21:40+00:00",
            "signal_age_seconds": 0,
            "signal_fresh": True,
        },
    }

    result = _attach_completed_candle_diagnostics(payload, "5m", now_ts=2000)

    assert result["last_completed_candle_time"] == "1970-01-01T00:16:40+00:00"
    assert result["last_completed_candle_age_seconds"] == 700.0
    assert result["signal"]["last_completed_candle_time"] == result["last_completed_candle_time"]
    assert result["signal"]["signal_time"] == "1970-01-01T00:21:40+00:00"
    assert result["signal"]["setup_state"] == "FORMING"

def test_scanner_skips_non_gold_liquidity_delivery_but_public_charts_keep_it() -> None:
    from app import main

    assert main._should_compute_liquidity_delivery("XAUUSD", scanner_mode=True)
    assert not main._should_compute_liquidity_delivery("BTCUSD", scanner_mode=True)
    assert not main._should_compute_liquidity_delivery("EURUSD", scanner_mode=True)
    assert main._should_compute_liquidity_delivery("BTCUSD", scanner_mode=False)
    assert main._should_compute_liquidity_delivery("EURUSD", scanner_mode=False)


def test_scanner_news_enrichment_runs_once_for_selected_confirmed_setup(monkeypatch):
    from app import main as main_module

    calls = []
    monkeypatch.setattr(
        main_module,
        "classify_trade_context",
        lambda symbol, signal, **kwargs: (
            calls.append((symbol, signal["status"], kwargs.get("cached_only")))
            or {"trade_type": "NEWS TRADE", "news_context": {"id": "cached-news"}}
        ),
    )
    results = {
        "4h": {"signal": {"status": "BUY", "side": "BUY", "signal_time": "2026-12-09T12:00:00+00:00"}},
        "1h": {"signal": {"status": "NO SETUP", "side": "NO SETUP"}},
    }

    main_module._enrich_confirmed_scanner_news_context("XAUUSD", results, "4h")

    assert calls == [("XAUUSD", "BUY", True)]
    assert results["4h"]["signal"]["news_context"]["id"] == "cached-news"

    calls.clear()
    main_module._enrich_confirmed_scanner_news_context("XAUUSD", results, None)
    main_module._enrich_confirmed_scanner_news_context("XAUUSD", results, "1h")
    assert calls == []
