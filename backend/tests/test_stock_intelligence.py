import json
import time
import threading
import urllib.parse

import app.stock_intelligence as stocks


def _chart_row():
    return {
        "price": 120.0,
        "as_of": "2026-12-04T12:00:00+00:00",
        "age_days": 0,
        "fresh": True,
        "sma20": 115.0,
        "sma50": 110.0,
        "rsi14": 58.0,
        "change20_pct": 4.2,
        "trend": "BULLISH",
        "technical_score": 85,
        "history_bars": 120,
        "volume": 1000,
        "change1d_pct": 1.2,
    }


def test_international_stock_histories_are_fetched_concurrently(monkeypatch):
    symbols = {
        "AAA": "Company A",
        "BBB": "Company B",
        "CCC": "Company C",
        "DDD": "Company D",
    }
    market = {
        "name": "Test market",
        "flag": "🌐",
        "currency": "USD",
        "benchmark": "^TEST",
        "benchmark_name": "Test benchmark",
        "symbols": symbols,
    }
    monkeypatch.setitem(stocks.UNIVERSE, "US", market)
    monkeypatch.setattr(stocks, "_get_fmp_research", lambda ticker: ({}, None, {"fundamentals": "NOT_CONFIGURED", "dividends": "NOT_CONFIGURED"}))

    active = 0
    maximum_active = 0
    lock = threading.Lock()

    def fake_chart(ticker):
        nonlocal active, maximum_active
        with lock:
            active += 1
            maximum_active = max(maximum_active, active)
        time.sleep(0.03)
        with lock:
            active -= 1
        return _chart_row()

    monkeypatch.setattr(stocks, "_chart", fake_chart)
    stocks.CACHE.pop("US", None)

    result = stocks.get_stock_intelligence("US", refresh=True)

    assert maximum_active >= 2
    assert [row["ticker"] for row in result["watchlist"]] == list(symbols)
    assert result["coverage"]["returned"] == 4
    assert result["overview"]["benchmark"]["status"] == "LIVE"


def test_chart_provider_retries_yahoo_query2_when_query1_fails(monkeypatch):
    timestamps = list(range(1_700_000_000, 1_700_000_000 + 60 * 86400, 86400))
    closes = [100.0 + index for index in range(60)]
    payload = {
        "chart": {
            "result": [{
                "timestamp": timestamps,
                "indicators": {
                    "quote": [{
                        "close": closes,
                        "volume": [1000] * len(closes),
                    }]
                },
            }]
        }
    }
    requested_hosts = []

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def read(self, _limit):
            return json.dumps(payload).encode("utf-8")

    def fake_urlopen(request, timeout):
        host = urllib.parse.urlparse(request.full_url).hostname
        requested_hosts.append(host)
        if host == "query1.finance.yahoo.com":
            raise OSError("primary Yahoo endpoint temporarily unavailable")
        return FakeResponse()

    monkeypatch.setattr(stocks.urllib.request, "urlopen", fake_urlopen)

    row = stocks._chart("AAPL")

    assert requested_hosts == ["query1.finance.yahoo.com", "query2.finance.yahoo.com"]
    assert row["history_bars"] == 60
    assert row["price"] == closes[-1]


def test_technical_stock_row_does_not_wait_for_fundamental_provider(monkeypatch):
    monkeypatch.setenv("FMP_API_KEY", "configured-test-key")
    monkeypatch.setattr(stocks, "_chart", lambda ticker: _chart_row())

    def fail_if_called(_ticker):
        raise AssertionError("The fast technical endpoint must not call FMP")

    monkeypatch.setattr(stocks, "_get_fmp_research", fail_if_called)
    row = stocks._research_stock_row("AAPL", "Apple")

    assert row["ticker"] == "AAPL"
    assert row["price"] == 120.0
    assert row["fundamental_status"] == "PENDING"
    assert row["research_coverage"]["available_fields"] == 0


def test_fundamentals_endpoint_fetches_company_research_concurrently(monkeypatch):
    symbols = {
        "AAA": "Company A",
        "BBB": "Company B",
        "CCC": "Company C",
        "DDD": "Company D",
    }
    monkeypatch.setitem(stocks.UNIVERSE, "US", {
        "name": "Test market",
        "flag": "🌐",
        "currency": "USD",
        "benchmark": "^TEST",
        "benchmark_name": "Test benchmark",
        "symbols": symbols,
    })
    monkeypatch.setenv("FMP_API_KEY", "configured-test-key")

    active = 0
    maximum_active = 0
    lock = threading.Lock()

    def fake_fmp(ticker):
        nonlocal active, maximum_active
        with lock:
            active += 1
            maximum_active = max(maximum_active, active)
        time.sleep(0.03)
        with lock:
            active -= 1
        return (
            {"pe_ratio": 12.0, "source": "test"},
            None,
            {"fundamentals": "AVAILABLE", "dividends": "NO_UPCOMING_DIVIDEND"},
        )

    monkeypatch.setattr(stocks, "_get_fmp_research", fake_fmp)

    result = stocks.get_stock_fundamentals("US", refresh=True)

    assert maximum_active >= 2
    assert result["status"] == "AVAILABLE"
    assert [row["ticker"] for row in result["watchlist"]] == list(symbols)
    assert all(row["research_coverage"]["available_fields"] == 1 for row in result["watchlist"])
