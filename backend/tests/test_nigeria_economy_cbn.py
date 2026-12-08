from app.nigeria_economy import (
    _inflation_series,
    _nfem_latest,
)


def test_nfem_uses_official_weighted_average_and_preserves_rate_date():
    result = _nfem_latest([
        {
            "ratedate": "December-03-2026",
            "weightedAvgRate": "1384.2500",
            "closingrate": "1385.0000",
            "highestrate": "1390.0000",
            "lowestrate": "1380.0000",
        },
        {
            "ratedate": "December-04-2026",
            "weightedAvgRate": "1382.5000",
            "closingrate": "1383.0000",
            "highestrate": "1388.0000",
            "lowestrate": "1378.0000",
        },
    ])

    assert result is not None
    assert result["ngn_per_usd"] == 1382.5
    assert result["date"] == "2026-12-04"
    assert result["kind"] == "official NFEM volume-weighted average"
    assert result["closing_rate"] == 1383.0


def test_monthly_inflation_parses_headline_and_skips_missing_values():
    rows = [
        {"period": "2026-09-01", "allItemsYearOn": "15.20"},
        {"period": "2026-10-01", "allItemsYearOn": "14.60"},
        {"period": "2026-11-01", "allItemsYearOn": None},
    ]

    result = _inflation_series(rows, "allItemsYearOn")

    assert len(result) == 2
    assert result[-1]["label"] == "Oct 2026"
    assert result[-1]["value"] == 14.6


def test_nfem_history_uses_same_weighted_average_series_as_current_rate():
    from app.nigeria_economy import _nfem_history

    points = _nfem_history([
        {"rateDate": "January-30-2026", "weightedAvgRate": "1450.0"},
        {"rateDate": "January-30-2026", "weightedAvgRate": "1451.0"},
        {"rateDate": "February-27-2026", "weightedAvgRate": "1410.0"},
        {"rateDate": "March-03-2026", "weightedAvgRate": "1400.0"},
    ])

    assert [point["label"] for point in points] == ["Jan 2026", "Feb 2026", "Mar 2026"]
    assert [point["value"] for point in points] == [1451.0, 1410.0, 1400.0]
    assert points[-1]["observation_date"] == "2026-03-03"


def test_food_inflation_accepts_cbn_food_yoy_field_and_rate_date():
    from app.nigeria_economy import _inflation_series

    points = _inflation_series([
        {"rateDate": "September-30-2026", "foodYearOn": "19.59"},
        {"rateDate": "October-31-2026", "foodYearOn": "19.13"},
    ], "foodYearOn")

    assert [point["value"] for point in points] == [19.59, 19.13]
    assert points[-1]["label"] == "Oct 2026"
    assert points[-1]["observation_date"] == "2026-10-31"


def test_food_inflation_accepts_alternate_published_field_alias():
    from app.nigeria_economy import _inflation_series

    points = _inflation_series([
        {"period": "2026-10-01", "foodInflationYoY": "19.13"},
    ], "foodYearOn")

    assert len(points) == 1
    assert points[0]["value"] == 19.13


def test_rows_supports_cbn_data_wrapper_and_numeric_percentage_text():
    from app.nigeria_economy import _rows, _number

    payload = {"data": {"table": [
        {"rateDate": "October-31-2026", "foodYearOn": "19.13%"},
    ]}}
    rows = _rows(payload)

    assert len(rows) == 1
    assert _number(rows[0]["foodYearOn"]) == 19.13


def test_current_nfem_fallback_replaces_outdated_cbn_api_row():
    from datetime import datetime, timezone
    from app.nigeria_economy import _choose_latest_nfem

    outdated = [{
        "rateDate": "December-31-2025",
        "weightedAvgRate": "1366.17",
    }]
    result = _choose_latest_nfem(outdated, now=datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc))

    assert result is not None
    assert result["ngn_per_usd"] == 1384.56
    assert result["date"] == "2026-12-03"
    assert result["kind"] == "official NFEM volume-weighted average"


def test_october_2026_cbn_inflation_values_override_older_rows():
    from app.nigeria_economy import _merge_official_inflation

    old = [{"year": 2025, "period": "2025-12", "label": "Dec 2025", "value": 23.01}]
    headline = _merge_official_inflation(old, "allItemsYearOn")
    food = _merge_official_inflation([], "foodYearOn")
    core = _merge_official_inflation([], "allItemsLessFrmProdAndEnergyYearOn")

    assert headline[-1]["period"] == "2026-10"
    assert headline[-1]["value"] == 14.06
    assert food[-1]["value"] == 19.13
    assert core[-1]["value"] == 10.78
    assert headline[-1]["published_at"] == "2026-11-24"


def test_quarterly_nbs_gdp_uses_q3_2026_not_annual_cbn_endpoint():
    from app.nigeria_economy import _quarterly_gdp_series

    points = _quarterly_gdp_series()

    assert points[-1]["period"] == "2026-Q3"
    assert points[-1]["value"] == 4.99
    assert points[-1]["source"] == "NBS Q3 2026 GDP report"
    assert [point["label"] for point in points] == ["Q4 2025", "Q1 2026", "Q2 2026", "Q3 2026"]


def test_expired_nfem_snapshot_never_returns_old_api_rate_as_current():
    from datetime import datetime, timezone
    from app.nigeria_economy import _choose_latest_nfem

    old_rows = [{
        "rateDate": "December-31-2025",
        "weightedAvgRate": "1366.17",
    }]
    result = _choose_latest_nfem(
        old_rows,
        now=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
    )

    assert result is None



def test_stale_latest_nfem_rows_are_not_returned_as_current_quotes():
    from datetime import datetime, timezone
    from app.nigeria_economy import _choose_latest_nfem

    rows = [{
        "rateDate": "December-04-2026",
        "weightedAvgRate": "1382.50",
    }]
    result = _choose_latest_nfem(
        rows,
        now=datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc),
    )

    assert result is None


def test_verified_december_nfem_observation_is_kept_in_history_after_expiry():
    from app.nigeria_economy import _merge_verified_nfem_history

    points = _merge_verified_nfem_history([])

    assert points == [{
        "year": 2026,
        "period": "2026-12",
        "label": "Dec 2026",
        "value": 1384.56,
        "observation_date": "2026-12-03",
        "published_at": "2026-12-03",
        "source": "CBN NFEM verified observation",
        "source_url": "https://www.cbn.gov.ng/rates/ExchRateByCurrency.html",
    }]


def test_nigeria_economy_keeps_verified_gdp_cpi_and_dated_nfem_history_when_cbn_feeds_fail(monkeypatch):
    from app import nigeria_economy

    monkeypatch.setattr(
        nigeria_economy,
        "_load_cached_sources",
        lambda: (
            {"nfem": [], "inflation": []},
            {"nfem": "CBN NFEM temporarily unavailable", "inflation": "CBN CPI temporarily unavailable"},
            {"nfem": {}, "inflation": {}},
        ),
    )

    result = nigeria_economy.get_nigeria_economy()

    assert result["official_fx"] is None
    assert result["latest"]["official_fx"] is None
    assert result["indicators"]["exchange_rate"]["series"][-1]["observation_date"] == "2026-12-03"
    assert result["indicators"]["gdp_growth"]["series"][-1]["value"] == 4.99
    assert result["latest"]["real_gdp_growth"]["label"] == "Q3 2026"
    assert result["latest"]["inflation"]["value"] == 14.06
    assert result["latest"]["food_inflation"]["value"] == 19.13
    assert result["latest"]["core_inflation"]["value"] == 10.78
