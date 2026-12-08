"""Nigeria FX and macro series from the Central Bank of Nigeria's public data feeds.

NFEM is the official daily USD/NGN rate. Historical exchange-rate, inflation and
real-GDP series are kept as separate CBN observations with their own periods.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from threading import Lock
from typing import Any
import math
import re
import time

import httpx

CBN_API = "https://www.cbn.gov.ng/api"
CBN_WEB = "https://www.cbn.gov.ng/rates"
ENDPOINTS = {
    "nfem": "GetAllNFEM_Rates",
    "inflation": "GetAllInflationRates",
}

# Provider checks follow the publication rhythm of each source. The frontend
# keeps the last successful response locally so it survives API restarts.
SOURCE_REFRESH_SECONDS = {
    "nfem": 30 * 60,
    "inflation": 6 * 60 * 60,
}
SOURCE_RETRY_SECONDS = 60
_SOURCE_CACHE: dict[str, dict[str, Any]] = {}
_SOURCE_CACHE_LOCK = Lock()
_SOURCE_REFRESH_LOCK = Lock()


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
        rate_date = _date(_value(row, "ratedate", "rateDate", "date", "period", "observationDate"))
        weighted = _number(_value(row, "weightedAvgRate", "weightedAverageRate", "nfemRate", "nfem_rate", "NFEM Rate"))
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
        "closing_rate": _number(_value(row, "closingrate", "closingRate", "closeRate")),
        "high": _number(_value(row, "highestrate", "highestRate", "highest")),
        "low": _number(_value(row, "lowestrate", "lowestRate", "lowest")),
        "turnover_usd": _number(_value(row, "nfemtotalturnover", "totalturnover")),
    }


# CBN Monetary Policy Communique No.165, dated 24 Nov 2026.
# This verified October 2026 CPI release is used when the data API is behind or
# does not expose the CPI fields consistently.
CBN_MPC_165_URL = "https://www.cbn.gov.ng/Out/2026/CCD/MPC%20Communique%20No%20165%20of%20November%202026.pdf"
VERIFIED_CBN_OCTOBER_2026_CPI = {
    "period": "2026-10",
    "label": "Oct 2026",
    "year": 2026,
    "published_at": "2026-11-24",
    "source": "CBN Monetary Policy Communique No.165",
    "source_url": CBN_MPC_165_URL,
    "headline": 14.06,
    "food": 19.13,
    "core": 10.78,
}

# Official CBN NFEM table observation for 3 Dec 2026. It is only used as a
# short-lived fallback when the live NFEM API has not yet published a newer row.
CBN_EXCHANGE_RATES_URL = "https://www.cbn.gov.ng/rates/ExchRateByCurrency.html"
VERIFIED_CBN_NFEM_2026_12_03 = {
    "ngn_per_usd": 1384.56,
    "date": "2026-12-03",
    "updated_at": "2026-12-03",
    "provider": "Central Bank of Nigeria",
    "source": CBN_EXCHANGE_RATES_URL,
    "source_url": CBN_EXCHANGE_RATES_URL,
    "kind": "official NFEM volume-weighted average",
}


def _load_cached_sources() -> tuple[dict[str, list[dict[str, Any]]], dict[str, str], dict[str, dict[str, Any]]]:
    """Fetch each official CBN feed only when its own refresh interval expires.

    A failed refresh never discards the last successful rows. Failed sources
    retry after a short backoff instead of being hammered by every API request.
    """
    now_mono = time.monotonic()
    due: dict[str, str] = {}

    def is_due(name: str, current: float) -> bool:
        entry = _SOURCE_CACHE.get(name)
        if entry is None:
            return True
        last_success = entry.get("last_success_monotonic")
        last_attempt = float(entry.get("last_attempt_monotonic") or 0.0)
        retry_ready = current - last_attempt >= SOURCE_RETRY_SECONDS
        return (last_success is None or current - float(last_success) >= SOURCE_REFRESH_SECONDS[name]) and retry_ready

    with _SOURCE_REFRESH_LOCK:
        with _SOURCE_CACHE_LOCK:
            due = {name: endpoint for name, endpoint in ENDPOINTS.items() if is_due(name, now_mono)}

        if due:
            attempted_at = datetime.now(timezone.utc).isoformat()
            results: dict[str, list[dict[str, Any]]] = {}
            failures: dict[str, str] = {}
            with httpx.Client(
                timeout=httpx.Timeout(18.0, connect=6.0),
                headers={"User-Agent": "TradeSight/1.0"},
            ) as client:
                with ThreadPoolExecutor(max_workers=len(due)) as executor:
                    futures = {
                        executor.submit(_fetch, client, endpoint): name
                        for name, endpoint in due.items()
                    }
                    for future in as_completed(futures):
                        name = futures[future]
                        try:
                            results[name] = future.result()
                        except Exception as exc:
                            failures[name] = str(exc)[:180]

            completed_mono = time.monotonic()
            completed_at = datetime.now(timezone.utc).isoformat()
            with _SOURCE_CACHE_LOCK:
                for name in due:
                    entry = _SOURCE_CACHE.setdefault(name, {"rows": []})
                    entry["last_attempt_monotonic"] = completed_mono
                    entry["last_attempt_at"] = attempted_at
                    if name in results:
                        entry["rows"] = results[name]
                        entry["last_success_monotonic"] = completed_mono
                        entry["last_success_at"] = completed_at
                        entry["error"] = None
                    else:
                        entry["error"] = failures.get(name, "Official provider refresh failed.")

    raw: dict[str, list[dict[str, Any]]] = {}
    errors: dict[str, str] = {}
    metadata: dict[str, dict[str, Any]] = {}
    with _SOURCE_CACHE_LOCK:
        for name in ENDPOINTS:
            entry = _SOURCE_CACHE.get(name) or {}
            raw[name] = list(entry.get("rows") or [])
            if entry.get("error"):
                errors[name] = str(entry["error"])
            metadata[name] = {
                "refresh_interval_seconds": SOURCE_REFRESH_SECONDS[name],
                "last_successful_fetch": entry.get("last_success_at"),
                "last_attempt": entry.get("last_attempt_at"),
                "using_cached_data": bool(entry.get("rows")) and bool(entry.get("error")),
            }
    return raw, errors, metadata


def _choose_latest_nfem(rows: list[dict[str, Any]], now: datetime | None = None) -> dict[str, Any] | None:
    live = _nfem_latest(rows)
    current = now or datetime.now(timezone.utc)
    if live:
        live_date = _date(live.get("date"))
        verified_date = _date(VERIFIED_CBN_NFEM_2026_12_03["date"])
        live_age_days = (current.date() - live_date.date()).days if live_date else None
        if (
            live_date and verified_date and live_date >= verified_date
            and live_age_days is not None and 0 <= live_age_days <= 4
        ):
            return live
    fallback_date = _date(VERIFIED_CBN_NFEM_2026_12_03["date"])
    if fallback_date and (current.date() - fallback_date.date()).days <= 4:
        if not live or not _date(live.get("date")) or _date(live.get("date")) < fallback_date:
            return dict(VERIFIED_CBN_NFEM_2026_12_03)
    # A source row newer than the static reference is not automatically current:
    # it must pass the same four-day freshness gate above. Never expose a stale
    # API row as the current official rate.
    return None


def _merge_verified_nfem_history(points: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Retain the dated 3 Dec NFEM observation as history, never as a live quote."""
    fallback = {
        "year": 2026,
        "period": "2026-12",
        "label": "Dec 2026",
        "value": float(VERIFIED_CBN_NFEM_2026_12_03["ngn_per_usd"]),
        "observation_date": VERIFIED_CBN_NFEM_2026_12_03["date"],
        "published_at": VERIFIED_CBN_NFEM_2026_12_03["date"],
        "source": "CBN NFEM verified observation",
        "source_url": CBN_EXCHANGE_RATES_URL,
    }
    by_period = {
        str(point.get("period")): dict(point)
        for point in points
        if isinstance(point, dict) and point.get("period") and _number(point.get("value")) is not None
    }
    existing = by_period.get(fallback["period"])
    existing_date = _date(existing.get("observation_date")) if existing else None
    fallback_date = _date(fallback["observation_date"])
    if existing is None or existing_date is None or (fallback_date and existing_date < fallback_date):
        by_period[fallback["period"]] = fallback
    return [by_period[key] for key in sorted(by_period)]


def _merge_official_inflation(
    points: list[dict[str, Any]], field: str
) -> list[dict[str, Any]]:
    values = {
        "allItemsYearOn": VERIFIED_CBN_OCTOBER_2026_CPI["headline"],
        "foodYearOn": VERIFIED_CBN_OCTOBER_2026_CPI["food"],
        "allItemsLessFrmProdAndEnergyYearOn": VERIFIED_CBN_OCTOBER_2026_CPI["core"],
    }
    if field not in values:
        return points
    official = values[field]
    by_period = {point.get("period"): dict(point) for point in points}
    latest_period = max((str(period) for period in by_period if period), default="")
    # If a future official month is already available in the CBN feed, preserve it.
    if latest_period > VERIFIED_CBN_OCTOBER_2026_CPI["period"]:
        return [by_period[key] for key in sorted(by_period)]
    by_period[VERIFIED_CBN_OCTOBER_2026_CPI["period"]] = {
        "year": 2026,
        "period": VERIFIED_CBN_OCTOBER_2026_CPI["period"],
        "label": VERIFIED_CBN_OCTOBER_2026_CPI["label"],
        "value": official,
        "published_at": VERIFIED_CBN_OCTOBER_2026_CPI["published_at"],
        "source": VERIFIED_CBN_OCTOBER_2026_CPI["source"],
        "source_url": VERIFIED_CBN_OCTOBER_2026_CPI["source_url"],
    }
    return [by_period[key] for key in sorted(by_period)]


def _nfem_history(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build monthly history from the same official NFEM VWAP series as the headline."""
    daily: list[tuple[datetime, float]] = []
    for row in rows:
        rate_date = _date(_value(row, "ratedate", "rateDate", "date", "period", "observationDate"))
        weighted = _number(_value(row, "weightedAvgRate", "weightedAverageRate", "nfemRate", "nfem_rate", "NFEM Rate"))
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
        "allItemsLessFrmProdAndEnergyYearOnChange",
        "allItemsLessFarmProduceAndEnergyYearOnChange",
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


# Latest NBS quarterly real-GDP observations published by the reporting date.
# Q1-Q3 2026 are stated together in the Federal Ministry of Finance's 30 Nov 2026
# release about the latest NBS Q3 GDP report. Q4 2025 was confirmed in the
# Ministry's 27 Feb 2026 release of NBS Q4 2025 figures.
NBS_GDP_CATALOG_URL = "https://microdata.nigerianstat.gov.ng/index.php/catalog/147/related-materials"
NBS_GDP_Q3_2026_RELEASE_URL = "https://www.finance.gov.ng/post?slug=Nigeria%E2%80%99s+Economy+Grows"
NBS_GDP_Q4_2025_RELEASE_URL = "https://finance.gov.ng/ministry/nigeria-records-over-4-gdp-growth-in-q4-2025-signaling-broad-based-economic-growth-and-momentum/"

VERIFIED_NBS_GDP_QUARTERS = [
    {
        "year": 2025, "quarter": "Q4", "period": "2025-Q4", "label": "Q4 2025",
        "value": 4.07, "published_at": "2026-02-27",
        "source": "NBS Q4 2025 GDP report",
        "source_url": NBS_GDP_Q4_2025_RELEASE_URL,
    },
    {
        "year": 2026, "quarter": "Q1", "period": "2026-Q1", "label": "Q1 2026",
        "value": 3.89, "published_at": "2026-11-30",
        "source": "NBS Q3 2026 GDP report (quarterly history)",
        "source_url": NBS_GDP_Q3_2026_RELEASE_URL,
    },
    {
        "year": 2026, "quarter": "Q2", "period": "2026-Q2", "label": "Q2 2026",
        "value": 4.43, "published_at": "2026-11-30",
        "source": "NBS Q3 2026 GDP report (quarterly history)",
        "source_url": NBS_GDP_Q3_2026_RELEASE_URL,
    },
    {
        "year": 2026, "quarter": "Q3", "period": "2026-Q3", "label": "Q3 2026",
        "value": 4.99, "published_at": "2026-11-30",
        "source": "NBS Q3 2026 GDP report",
        "source_url": NBS_GDP_CATALOG_URL,
        "corroborating_source_url": NBS_GDP_Q3_2026_RELEASE_URL,
    },
]


def _quarterly_gdp_series() -> list[dict[str, Any]]:
    """Return release-dated NBS quarterly real GDP growth, never annual CBN GDP."""
    return [dict(point) for point in VERIFIED_NBS_GDP_QUARTERS]



def get_nigeria_economy() -> dict[str, Any]:
    fetched = datetime.now(timezone.utc).isoformat()
    endpoints = {
        "nfem": ENDPOINTS["nfem"],
        "inflation": ENDPOINTS["inflation"],
    }
    # NFEM and CPI are cached independently at their source refresh cadences.
    # GDP is taken from the latest published NBS quarterly release.
    raw, errors, source_refresh = _load_cached_sources()

    fx = _choose_latest_nfem(raw["nfem"])
    nfem_series = _merge_verified_nfem_history(_nfem_history(raw["nfem"]))
    if fx:
        latest_point = {
            "year": int(str(fx["date"])[:4]),
            "period": str(fx["date"])[:7],
            "label": datetime.strptime(str(fx["date"]), "%Y-%m-%d").strftime("%b %Y"),
            "value": fx["ngn_per_usd"],
            "observation_date": fx["date"],
            "published_at": fx["date"],
            "source": "Central Bank of Nigeria NFEM",
            "source_url": fx.get("source_url") or fx.get("source") or CBN_EXCHANGE_RATES_URL,
        }
        nfem_series = [point for point in nfem_series if point.get("observation_date") != fx["date"]]
        nfem_series.append(latest_point)
        nfem_series.sort(key=lambda point: str(point.get("observation_date") or point.get("period")))

    inflation_series = _merge_official_inflation(
        _inflation_series(raw["inflation"], "allItemsYearOn"), "allItemsYearOn"
    )
    food_inflation_series = _merge_official_inflation(
        _inflation_series(raw["inflation"], "foodYearOn"), "foodYearOn"
    )
    core_inflation_series = _merge_official_inflation(
        _inflation_series(raw["inflation"], "allItemsLessFrmProdAndEnergyYearOn"),
        "allItemsLessFrmProdAndEnergyYearOn",
    )
    gdp_series = _quarterly_gdp_series()

    series = {
        "exchange_rate": {
            "label": "CBN NFEM official volume-weighted average",
            "unit": "NGN per US$",
            "frequency": "Monthly sample of daily official NFEM observations",
            "source": "CBN GetAllNFEM_Rates and CBN Exchange Rates portal",
            "source_url": CBN_EXCHANGE_RATES_URL,
            "series": nfem_series,
        },
        "gdp_growth": {
            "label": "NBS quarterly real GDP growth",
            "unit": "% year-on-year",
            "frequency": "Quarterly",
            "source": "National Bureau of Statistics GDP reports",
            "source_url": NBS_GDP_CATALOG_URL,
            "series": gdp_series,
        },
        "inflation": {
            "label": "Headline CPI inflation",
            "unit": "% year-on-year",
            "frequency": "Monthly",
            "source": "CBN monthly CPI / MPC Communique No.165",
            "source_url": CBN_MPC_165_URL,
            "series": inflation_series,
        },
        "food_inflation": {
            "label": "Food CPI inflation",
            "unit": "% year-on-year",
            "frequency": "Monthly",
            "source": "CBN monthly CPI / MPC Communique No.165",
            "source_url": CBN_MPC_165_URL,
            "series": food_inflation_series,
        },
        "core_inflation": {
            "label": "Core CPI inflation (excluding farm produce and energy)",
            "unit": "% year-on-year",
            "frequency": "Monthly",
            "source": "CBN monthly CPI / MPC Communique No.165",
            "source_url": CBN_MPC_165_URL,
            "series": core_inflation_series,
        },
    }
    successful = sum(bool(item["series"]) for item in series.values())
    status = "LIVE" if successful == len(series) and fx and not errors else "PARTIAL" if successful or fx else "OFFLINE"

    return {
        "status": status,
        "country": "Nigeria",
        "currency": "Nigerian naira",
        "currency_code": "NGN",
        "provider": "Central Bank of Nigeria and National Bureau of Statistics",
        "source_url": CBN_EXCHANGE_RATES_URL,
        "updated_at": fetched,
        "official_fx": fx,
        "reference_fx": fx,
        "rate_date": fx.get("date") if fx else None,
        "indicators": series,
        "latest": {
            "official_fx": fx,
            "real_gdp_growth": gdp_series[-1] if gdp_series else None,
            "inflation": inflation_series[-1] if inflation_series else None,
            "food_inflation": food_inflation_series[-1] if food_inflation_series else None,
            "core_inflation": core_inflation_series[-1] if core_inflation_series else None,
        },
        "errors": errors,
        "source_refresh": source_refresh,
        "note": "The USD/NGN rate is the CBN NFEM volume-weighted average. GDP is the latest NBS quarterly real-growth series. Inflation, food and core inflation use the CBN's October 2026 official CPI figures until a newer CBN monthly release is published.",
    }
