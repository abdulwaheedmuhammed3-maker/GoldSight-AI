from datetime import datetime, timezone

from app import gis_gci_shadow as shadow


def _candidate():
    stamp = 1_767_000_000
    return (
        {
            "model": "LIQUIDITY_DELIVERY_RESEARCH_V1",
            "symbol": "XAUUSD",
            "research_only": True,
            "execution_enabled": False,
            "status": "RESEARCH_CANDIDATE",
            "side": "BUY",
            "signal_time": datetime.fromtimestamp(stamp, timezone.utc).isoformat(),
            "analysis_time": datetime.fromtimestamp(stamp + 10, timezone.utc).isoformat(),
            "entry": 4000.0,
            "stop_loss": 3990.0,
            "take_profits": [4010.0, 4020.0, 4030.0, 4040.0],
            "rr": [1.0, 2.0, 3.0, 4.0],
            "price_basis": "LIVE_QUOTE",
            "quote_status": "LIVE",
        },
        {
            "status": "READY",
            "score": 70.0,
            "band": "MINIMUM BOTTOMING",
            "regime": "BULL",
            "as_of": stamp - 100,
        },
        [{"time": stamp, "open": 4000.0, "high": 4002.0, "low": 3998.0, "close": 4001.0}],
    )


def test_shadow_candidate_requires_an_exact_completed_five_minute_signal_bar(monkeypatch):
    gis, gci, bars = _candidate()
    monkeypatch.setattr(shadow, "database_configured", lambda: True)
    assert not shadow.record_gis_gci_candidate(gis, gci, bars + [
        {"time": bars[0]["time"] + 300, "open": 4001, "high": 4002, "low": 4000, "close": 4001, "closed": False},
    ])
    assert shadow._completed_bars(bars)[0]["time"] == bars[0]["time"]


def test_shadow_candidate_is_written_to_isolated_research_store(monkeypatch):
    gis, gci, bars = _candidate()
    statements = []

    class Result:
        def fetchone(self):
            return (7,)

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def execute(self, sql, params=None):
            statements.append((sql, params))
            return Result()

        def commit(self):
            statements.append(("COMMIT", None))

    class Pool:
        def connection(self):
            return Connection()

    monkeypatch.setattr(shadow, "database_configured", lambda: True)
    monkeypatch.setattr(shadow, "_get_pool", lambda: Pool())

    assert shadow.record_gis_gci_candidate(gis, gci, bars) is True
    insert = next((sql, params) for sql, params in statements if "INSERT INTO tradesight_gis_gci_shadow" in sql)
    assert "ON CONFLICT (candidate_key) DO NOTHING" in insert[0]
    assert insert[1][0].startswith("XAUUSD:GIS:5m:BUY:")
    assert insert[1][13] == "LIVE_QUOTE"
    assert insert[1][14] == "LIVE"
    assert insert[1][15] == datetime.fromtimestamp(bars[0]["time"], timezone.utc)


def test_shadow_summary_compares_gis_baseline_and_gci_context_on_matched_records():
    rows = [
        {
            "side": "BUY", "gci_score": 70.0, "gci_band": "MINIMUM BOTTOMING",
            "gci_regime": "BULL", "status": "TP4_HIT", "targets_hit": [1, 2, 3, 4],
            "price_basis": "LIVE_QUOTE",
        },
        {
            "side": "BUY", "gci_score": 250.0, "gci_band": "NEUTRAL",
            "gci_regime": "BEAR", "status": "SL_AFTER_TP1", "targets_hit": [1],
            "price_basis": "LIVE_QUOTE",
        },
        {
            "side": "SELL", "gci_score": 380.0, "gci_band": "MINIMUM TOPPING",
            "gci_regime": "BEAR", "status": "SL_HIT", "targets_hit": [],
            "price_basis": "LAST_COMPLETED_5M_CLOSE",
        },
        {
            "side": "SELL", "gci_score": None, "gci_band": None,
            "gci_regime": None, "status": "SL_HIT", "targets_hit": [],
            "price_basis": "LIVE_QUOTE",
        },
        {
            "side": "BUY", "gci_score": 60.0, "gci_band": "MINIMUM BOTTOMING",
            "gci_regime": "BULL", "status": "AMBIGUOUS_SAME_CANDLE", "targets_hit": [],
            "price_basis": "LIVE_QUOTE",
        },
    ]

    result = shadow.summarize_gis_gci_shadow_rows(rows)
    assert result["status"] == "READY"
    assert result["records"] == 5
    assert result["matched_gci_records"] == 4
    assert result["live_quote_matched_records"] == 3
    assert result["gis_matched_baseline"]["resolved_count"] == 3
    assert result["gci_regime_aligned"]["candidate_count"] == 2
    assert result["gci_cycle_aligned"]["candidate_count"] == 2
    assert result["live_quote_regime_aligned"]["candidate_count"] == 2
    assert result["live_quote_matched_baseline"]["ambiguous_count"] == 1
    assert result["gis_matched_baseline"]["tp1_before_stop_pct"] == 66.7


def test_shadow_candidate_rejects_unconfirmed_or_non_gis_records(monkeypatch):
    gis, gci, bars = _candidate()
    monkeypatch.setattr(shadow, "database_configured", lambda: True)
    gis["status"] = "WATCHING"
    assert not shadow.record_gis_gci_candidate(gis, gci, bars)
    gis["status"] = "RESEARCH_CANDIDATE"
    gis["execution_enabled"] = True
    assert not shadow.record_gis_gci_candidate(gis, gci, bars)
