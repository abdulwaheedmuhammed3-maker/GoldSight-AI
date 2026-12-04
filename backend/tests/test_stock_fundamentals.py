from app.ngx_intelligence import _normalise_fundamentals, _next_dividend
from app.stock_intelligence import _normalise_fmp_ratio, _next_fmp_dividend


def test_ngx_fundamental_normalisation_preserves_provider_metrics_and_nulls():
    row = _normalise_fundamentals({
        "symbol": "GTCO",
        "pe_ratio": 5.57,
        "forward_pe": 4.71,
        "eps": 21.39,
        "dividend_per_share": 12.76,
        "dividend_yield": 10.71,
        "roe": 22.8,
        "pb_ratio": 1.26,
        "debt_equity": 0.01,
        "profit_margin": 44.84,
        "updated_at": "2026-11-15T05:02:22+00:00",
        "extra": {"payout_ratio": 60.14, "peg_ratio": 0.36, "f_score": 2},
    })
    assert row["pe_ratio"] == 5.57
    assert row["dividend_yield"] == 10.71
    assert row["roe"] == 22.8
    assert row["payout_ratio"] == 60.14
    assert row["updated_at"].startswith("2026-11-15")
    assert row["roa"] is None


def test_next_ngx_dividend_selects_nearest_future_event_for_company():
    events = [
        {"symbol": "GTCO", "ex_dividend_date": "2027-05-10", "pay_date": "2027-05-18", "dividend_per_share": 2.0},
        {"symbol": "GTCO", "ex_dividend_date": "2027-02-10", "pay_date": "2027-02-18", "dividend_per_share": 1.0},
        {"symbol": "UBA", "ex_dividend_date": "2027-01-10", "dividend_per_share": 3.0},
        {"symbol": "GTCO", "ex_dividend_date": "2026-10-10", "dividend_per_share": 0.5},
    ]
    event = _next_dividend(events, "GTCO", today="2026-12-04")
    assert event["ex_dividend_date"] == "2027-02-10"
    assert event["dividend_per_share"] == 1.0
    assert _next_dividend(events, "ZENITHBANK", today="2026-12-04") is None


def test_fmp_ratio_normalisation_handles_decimal_and_percentage_fields():
    row = _normalise_fmp_ratio({
        "priceToEarningsRatio": 18.4,
        "priceToBookRatio": 2.3,
        "returnOnEquity": 0.17,
        "returnOnAssets": 0.08,
        "debtToEquityRatio": 0.62,
        "netProfitMargin": 0.21,
        "grossProfitMargin": 0.48,
        "dividendYieldPercentage": 2.7,
        "dividendPerShare": 1.25,
        "reportedCurrency": "USD",
        "fiscalYear": "2025",
        "period": "FY",
        "date": "2025-12-31",
    })
    assert row["pe_ratio"] == 18.4
    assert row["roe"] == 17.0
    assert row["roa"] == 8.0
    assert row["profit_margin"] == 21.0
    assert row["gross_margin"] == 48.0
    assert row["dividend_yield"] == 2.7
    assert row["dividend_per_share"] == 1.25
    assert row["reported_currency"] == "USD"
    assert row["fiscal_year"] == "2025"


def test_fmp_next_dividend_returns_nearest_upcoming_payment_only():
    payload = [
        {"date": "2027-06-01", "recordDate": "2027-06-02", "paymentDate": "2027-06-10", "dividend": 2.0, "frequency": "Semi-Annual"},
        {"date": "2027-02-01", "recordDate": "2027-02-02", "paymentDate": "2027-02-10", "dividend": 1.0, "frequency": "Semi-Annual"},
        {"date": "2026-09-01", "dividend": 0.5},
    ]
    event = _next_fmp_dividend(payload)
    assert event["date"] == "2027-02-01"
    assert event["payment_date"] == "2027-02-10"
    assert event["dividend_per_share"] == 1.0
    assert _next_fmp_dividend([{"date": "2026-01-01", "dividend": 1.0}]) is None
