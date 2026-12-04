from app.stock_intelligence import research_coverage


def test_research_coverage_reports_no_data_without_rating():
    result = research_coverage({}, "NOT_CONFIGURED")
    assert result["available_fields"] == 0
    assert result["total_fields"] == 9
    assert result["coverage_percent"] == 0
    assert result["status"] == "LIMITED"
    assert result["provider_status"] == "NOT_CONFIGURED"
    assert result["is_investment_rating"] is False


def test_research_coverage_counts_only_finite_numeric_fields():
    result = research_coverage({
        "pe_ratio": 12.5,
        "roe": 0.18,
        "profit_margin": 0.22,
        "debt_equity": float("nan"),
        "current_ratio": float("inf"),
        "eps": True,
        "dividend_yield": "3.2",
    }, "AVAILABLE")
    assert result["available_fields"] == 3
    assert result["available"] == ["pe_ratio", "roe", "profit_margin"]
    assert result["coverage_percent"] == 33
    assert result["status"] == "PARTIAL"
    assert result["is_investment_rating"] is False


def test_research_coverage_good_means_coverage_not_buy_signal():
    result = research_coverage({
        "pe_ratio": 12, "pb_ratio": 1.4, "eps": 3.1, "roe": 0.17,
        "roa": 0.08, "profit_margin": 0.2, "debt_equity": 0.6,
    }, "AVAILABLE")
    assert result["available_fields"] == 7
    assert result["coverage_percent"] == 78
    assert result["status"] == "GOOD"
    assert result["is_investment_rating"] is False
