"""Nigeria FX and macro series from the Central Bank of Nigeria's public data feeds.

NFEM is the official daily USD/NGN rate. Historical exchange-rate, inflation and
real-GDP series are kept as separate CBN observations with their own periods.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any
import math
import re

import httpx

CBN_API = "https://www.cbn.gov.ng/api"
CBN_WEB = "https://www.cbn.gov.ng/rates"
ENDPOINTS = {
    "nfem": "GetAllNFEM_Rates",
    "exchange": "GetAllExchangeRates",
    "inflation": "GetAllInflationRates",
    "real_gdp": "GetAllRealGDP",
}


def _key(value: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def _value(row: dict[str, Any], *names: str) -> Any:
    wanted = {_key(name) for name in names}
    for name, value in row.items():
        if _key(name) in wanted:
            return value
    return None


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(str(value).replace(",", "").replace("%", "").strip())
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def _rows(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if isinstance(payload, dict):
        for name in ("data", "Data", "items", "Items", "results", "Results", "result", "Result", "records", "Records", "table", "Table", "value", "Value"):
            value = payload.get(name)
            if isinstance(value, list):
                return [row for row in value if isinstance(row, dict)]
            if isinstance(value, dict):
                nested = _rows(value)
                if nested:
                    return nested
        row_keys = {_key(name) for name in payload}
        if row_keys.intersection({"weightedavgrate", "allitemsyearon", "foodyearon", "centralrate"}):
            return [payload]
    return []


def _date(value: Any) -> datetime | None:
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    for candidate in (raw, raw.replace("Z", "+00:00")):
        try:
            parsed = datetime.fromisoformat(candidate)
            return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
        except ValueError:
            pass
    for pattern in (
        "%B-%d-%Y", "%b-%d-%Y", "%d-%b-%Y", "%d-%B-%Y",
        "%Y-%m", "%Y/%m", "%m/%d/%Y", "%d/%m/%Y",
        "%B %Y", "%b %Y", "%Y",
    ):
        try:
            return datetime.strptime(raw, pattern).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _fetch(client: httpx.Client, endpoint: str) -> list[dict[str, Any]]:
    response = client.get(f"{CBN_API}/{endpoint}")
    response.raise_for_status()
    return _rows(response.json())


def _is_usd(row: dict[str, Any]) -> bool:
    currency = _key(_value(row, "currency", "currencyname", "description"))
    return currency in {"usd", "us", "usdollar", "unitedstatesdollar", "usddollar"}


def _nfem_latest(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    candidates = []
    for row in rows:
        rate_date = _date(_value(row, "ratedate", "date", "period"))
        weighted = _number(_value(row, "weightedAvgRate", "weightedAverageRate"))
        if rate_date and weighted and weighted > 0:
            candidates.append((rate_date, weighted, row))
    if not candidates:
        return None
    rate_date, weighted, row = max(candidates, key=lambda item: item[0])
    return {
        "ngn_per_usd": weighted,
        "date": rate_date.date().isoformat(),
        "updated_at": rate_date.date().isoformat(),
        "provider": "Central Bank of Nigeria",
        "source": f"{CBN_API}/{ENDPOINTS['nfem']}",
        "kind": "official NFEM volume-weighted average",
        "closing_rate": _number(_value(row, "closingrate", "closingRate")),
        "high": _number(_value(row, "highestrate", "highestRate")),
        "low": _number(_value(row, "lowestrate", "lowestRate")),
        "turnover_usd": _number(_value(row, "nfemtotalturnover", "totalturnover")),
    }


def _nfem_history(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build monthly history from the same official NFEM VWAP series as the headline."""
    daily: list[tuple[datetime, float]] = []
    for row in rows:
        rate_date = _date(_value(row, "ratedate", "rateDate", "date", "period", "observationDate"))
        weighted = _number(_value(row, "weightedAvgRate", "weightedAverageRate"))
        if rate_date and weighted is not None and weighted > 0:
            daily.append((rate_date, weighted))
    daily.sort(key=lambda item: item[0])
    monthly: dict[str, tuple[datetime, float]] = {}
    for rate_date, value in daily:
        monthly[rate_date.strftime("%Y-%m")] = (rate_date, value)
    return [
        {
            "year": rate_date.year,
            "period": rate_date.strftime("%Y-%m"),
            "label": rate_date.strftime("%b %Y"),
            "value": value,
            "observation_date": rate_date.date().isoformat(),
        }
        for _, (rate_date, value) in sorted(monthly.items())
    ]


INFLATION_FIELD_ALIASES = {
    "allItemsYearOn": (
        "allItemsYearOn", "allItemsYearOnChange", "allItemsYoY",
        "headlineInflationYoY", "headlineYearOn",
    ),
    "foodYearOn": (
        "foodYearOn", "foodYearOnChange", "foodYoY",
        "foodInflationYearOn", "foodInflationYoY", "foodCPIYearOn",
    ),
    "allItemsLessFrmProdAndEnergyYearOn": (
        "allItemsLessFrmProdAndEnergyYearOn",
        "allItemsLessFarmProduceAndEnergyYearOn",
        "coreInflationYearOn", "coreInflationYoY", "coreYearOn",
    ),
}


def _inflation_series(rows: list[dict[str, Any]], field: str) -> list[dict[str, Any]]:
    points = []
    candidates = INFLATION_FIELD_ALIASES.get(field, (field,))
    for row in rows:
        period_value = _value(row, "period", "periodDate", "rateDate", "date", "month", "observationDate")
        period_date = _date(period_value)
        value = _number(_value(row, *candidates))
        if period_date and value is not None:
            points.append({
                "year": period_date.year,
                "period": period_date.strftime("%Y-%m"),
                "label": period_date.strftime("%b %Y"),
                "value": value,
                "observation_date": period_date.date().isoformat(),
            })
    by_period = {point["period"]: point for point in points}
    return [by_period[key] for key in sorted(by_period)]


def _real_gdp_growth(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    annual: dict[int, float] = {}
    for row in rows:
        year_value = _value(row, "tyear", "year", "yearvalue")
        try:
            year = int(str(year_value).strip())
        except (TypeError, ValueError):
            continue
        period = str(_value(row, "period", "frequency", "periodname") or "").strip().lower()
        if period and not any(token in period for token in ("annual", "yearly", "year")):
            # The CBN real-GDP endpoint can carry both annual and quarterly rows.
            continue
        real_gdp = _number(_value(
            row,
            "gdPatCurrentBasicPrices",
            "gdpAtBasicPrices",
            "gdpAtConstantBasicPrices",
            "realGdp",
        ))
        if real_gdp is not None and real_gdp > 0:
            annual[year] = real_gdp
    points = []
    years = sorted(annual)
    for previous, current in zip(years, years[1:]):
        # Do not bridge missing years; only calculate adjacent annual observations.
        if current != previous + 1:
            continue
        growth = (annual[current] / annual[previous] - 1.0) * 100.0
        points.append({
            "year": current,
            "period": str(current),
            "label": str(current),
            "value": round(growth, 4),
        })
    return points


def get_nigeria_economy() -> dict[str, Any]:
    fetched = datetime.now(timezone.utc).isoformat()
    endpoints = {
        "nfem": ENDPOINTS["nfem"],
        "inflation": ENDPOINTS["inflation"],
        "real_gdp": ENDPOINTS["real_gdp"],
    }
    raw: dict[str, list[dict[str, Any]]] = {}
    errors: dict[str, str] = {}

    # CBN feeds are fetched independently in parallel. A delayed GDP endpoint
    # must not prevent the latest official FX and inflation data from appearing.
    with httpx.Client(timeout=httpx.Timeout(18.0, connect=6.0), headers={"User-Agent": "TradeSight/1.0"}) as client:
        with ThreadPoolExecutor(max_workers=4) as executor:
            futures = {executor.submit(_fetch, client, endpoint): name for name, endpoint in endpoints.items()}
            for future in as_completed(futures):
                name = futures[future]
                try:
                    raw[name] = future.result()
                except Exception as exc:
                    errors[name] = str(exc)[:180]
                    raw[name] = []

    fx = _nfem_latest(raw["nfem"])
    exchange_series = _nfem_history(raw["nfem"])
    gdp_series = _real_gdp_growth(raw["real_gdp"])
    inflation_series = _inflation_series(raw["inflation"], "allItemsYearOn")
    food_inflation_series = _inflation_series(raw["inflation"], "foodYearOn")
    core_inflation_series = _inflation_series(raw["inflation"], "allItemsLessFrmProdAndEnergyYearOn")

    series = {
        "exchange_rate": {
            "label": "CBN NFEM official volume-weighted average",
            "unit": "NGN per US$",
            "frequency": "Monthly sample of daily official NFEM observations",
            "source": "CBN GetAllNFEM_Rates",
            "series": exchange_series,
        },
        "gdp_growth": {
            "label": "Real GDP growth",
            "unit": "% year-on-year",
            "frequency": "Annual",
            "source": "CBN GetAllRealGDP",
            "series": gdp_series,
        },
        "inflation": {
            "label": "Headline CPI inflation",
            "unit": "% year-on-year",
            "frequency": "Monthly",
            "source": "CBN GetAllInflationRates",
            "series": inflation_series,
        },
        "food_inflation": {
            "label": "Food CPI inflation",
            "unit": "% year-on-year",
            "frequency": "Monthly",
            "source": "CBN GetAllInflationRates",
            "series": food_inflation_series,
        },
        "core_inflation": {
            "label": "Core CPI inflation (excluding farm produce and energy)",
            "unit": "% year-on-year",
            "frequency": "Monthly",
            "source": "CBN GetAllInflationRates",
            "series": core_inflation_series,
        },
    }
    successful = sum(bool(item["series"]) for item in series.values())
    status = "LIVE" if successful == len(series) and fx else "PARTIAL" if successful or fx else "OFFLINE"
    rate_date = fx["date"] if fx else None
    latest_inflation = inflation_series[-1] if inflation_series else None
    latest_gdp = gdp_series[-1] if gdp_series else None

    return {
        "status": status,
        "country": "Nigeria",
        "currency": "Nigerian naira",
        "currency_code": "NGN",
        "provider": "Central Bank of Nigeria",
        "source_url": f"{CBN_WEB}/exchratebycurrency.html",
        "updated_at": fetched,
        "reference_fx": fx,
        "official_fx": fx,
        "rate_date": rate_date,
        "indicators": series,
        "latest": {
            "inflation": latest_inflation,
            "real_gdp_growth": latest_gdp,
        },
        "errors": errors,
        "note": "The headline USD/NGN rate and historical chart both use CBN NFEM daily volume-weighted average observations. The chart shows the last published NFEM observation for each month. The official rate is published on business days, not as an intraday retail quote or parallel-market rate. GDP is the CBN real-GDP series; inflation, food and core inflation are CBN monthly CPI series."
    }
