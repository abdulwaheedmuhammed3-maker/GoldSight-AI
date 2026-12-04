from app.nigeria_economy import (
    _exchange_history,
    _inflation_series,
    _nfem_latest,
    _real_gdp_growth,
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


def test_historical_exchange_series_uses_usd_central_rate_and_month_end_sample():
    result = _exchange_history([
        {"currency": "US DOLLAR", "ratedate": "November-02-2026", "centralrate": "1400.0"},
        {"currency": "US DOLLAR", "ratedate": "November-30-2026", "centralrate": "1380.0"},
        {"currency": "EURO", "ratedate": "November-30-2026", "centralrate": "1600.0"},
        {"currency": "US DOLLAR", "ratedate": "December-01-2026", "centralrate": "1375.0"},
    ])

    assert [point["label"] for point in result] == ["Nov 2026", "Dec 2026"]
    assert [point["value"] for point in result] == [1380.0, 1375.0]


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


def test_real_gdp_growth_uses_annual_real_gdp_rows_only():
    rows = [
        {"tyear": 2023, "period": "Annual", "gdPatCurrentBasicPrices": "1000"},
        {"tyear": 2024, "period": "Annual", "gdPatCurrentBasicPrices": "1040"},
        {"tyear": 2024, "period": "Q1", "gdPatCurrentBasicPrices": "250"},
        {"tyear": 2025, "period": "Annual", "gdPatCurrentBasicPrices": "1092"},
    ]

    result = _real_gdp_growth(rows)

    assert [point["year"] for point in result] == [2024, 2025]
    assert result[0]["value"] == 4.0
    assert result[1]["value"] == 5.0


def test_real_gdp_does_not_bridge_missing_years():
    rows = [
        {"tyear": 2022, "period": "Annual", "gdPatCurrentBasicPrices": "900"},
        {"tyear": 2024, "period": "Annual", "gdPatCurrentBasicPrices": "1000"},
    ]

    assert _real_gdp_growth(rows) == []
