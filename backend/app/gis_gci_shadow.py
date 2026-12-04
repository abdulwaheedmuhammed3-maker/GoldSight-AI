"""Forward-only shadow evaluation for GIS candidates with optional GCI context.

This store is isolated from trade setup history, notifications and demo orders.
It records only completed GIS research candidates and observes subsequent 5M bars.
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from typing import Any

from app.setup_history import database_configured, _get_pool


TERMINAL_STATUSES = {
    "TP4_HIT", "SL_HIT", "SL_AFTER_TP1", "SL_AFTER_TP2", "SL_AFTER_TP3",
}
RESEARCH_MODEL = "LIQUIDITY_DELIVERY_RESEARCH_V1"


def _parse_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _completed_bars(candles: list[dict[str, Any]]) -> list[dict[str, float | int]]:
    by_time: dict[int, dict[str, float | int]] = {}
    for candle in candles or []:
        if not isinstance(candle, dict) or candle.get("closed") is False or candle.get("complete") is False:
            continue
        try:
            stamp = int(candle["time"])
            opening, high, low, close = (
                float(candle[key]) for key in ("open", "high", "low", "close")
            )
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if stamp < 0 or not all(math.isfinite(x) and x > 0 for x in (opening, high, low, close)):
            continue
        if high < max(opening, close, low) or low > min(opening, close):
            continue
        by_time[stamp] = {
            "time": stamp, "open": opening, "high": high,
            "low": low, "close": close,
        }
    return [by_time[key] for key in sorted(by_time)]


def _is_weekend_gap(previous: datetime, current: datetime) -> bool:
    return previous.weekday() == 4 and current.weekday() in (6, 0) or (
        previous.weekday() in (5, 6) and current.weekday() in (0, 1)
    )


def record_gis_gci_candidate(
    gis: dict[str, Any],
    gci: dict[str, Any] | None,
    candles_5m: list[dict[str, Any]],
) -> bool:
    """Insert a single fresh GIS research candidate; repeated scans are deduplicated."""
    if not database_configured() or not isinstance(gis, dict):
        return False
    if (
        gis.get("model") != RESEARCH_MODEL
        or str(gis.get("symbol") or "").upper() != "XAUUSD"
        or gis.get("research_only") is not True
        or gis.get("execution_enabled") is not False
        or gis.get("status") != "RESEARCH_CANDIDATE"
    ):
        return False

    side = str(gis.get("side") or "").upper()
    signal_time = _parse_datetime(gis.get("signal_time"))
    entry, stop = gis.get("entry"), gis.get("stop_loss")
    targets = gis.get("take_profits")
    if (
        side not in {"BUY", "SELL"} or signal_time is None
        or isinstance(entry, bool) or not isinstance(entry, (int, float))
        or isinstance(stop, bool) or not isinstance(stop, (int, float))
        or not math.isfinite(float(entry)) or not math.isfinite(float(stop))
        or float(entry) <= 0 or float(stop) <= 0
        or not isinstance(targets, list) or len(targets) != 4
    ):
        return False
    try:
        target_values = [float(value) for value in targets]
    except (TypeError, ValueError, OverflowError):
        return False
    if not all(math.isfinite(value) and value > 0 for value in target_values):
        return False
    if side == "BUY" and not (float(stop) < float(entry) < target_values[0] < target_values[1] < target_values[2] < target_values[3]):
        return False
    if side == "SELL" and not (float(stop) > float(entry) > target_values[0] > target_values[1] > target_values[2] > target_values[3]):
        return False

    gci = gci if isinstance(gci, dict) else {}
    score = gci.get("score") if gci.get("status") == "READY" else None
    if isinstance(score, bool) or not isinstance(score, (int, float)) or not math.isfinite(float(score)):
        score = None
    band = str(gci.get("band") or "")[:60] or None
    regime = str(gci.get("regime") or "")[:40] or None
    gci_status = str(gci.get("status") or "UNAVAILABLE")[:40]
    as_of = gci.get("as_of")
    weekly_as_of = (
        datetime.fromtimestamp(float(as_of), timezone.utc)
        if isinstance(as_of, (int, float)) and not isinstance(as_of, bool) and math.isfinite(float(as_of))
        else None
    )
    detected_at = _parse_datetime(gis.get("analysis_time")) or datetime.now(timezone.utc)
    signal_stamp = int(signal_time.timestamp())
    if not any(int(bar["time"]) == signal_stamp for bar in _completed_bars(candles_5m)):
        return False
    price_basis = str(gis.get("price_basis") or "UNKNOWN")[:60]
    quote_status = str(gis.get("quote_status") or "UNKNOWN")[:40]
    candidate_key = f"XAUUSD:GIS:5m:{side}:{signal_time.isoformat()}"

    try:
        with _get_pool().connection() as conn:
            result = conn.execute("""
                INSERT INTO tradesight_gis_gci_shadow (
                    candidate_key, symbol, side, signal_time, detected_at,
                    entry, stop_loss, take_profits, rr, gci_score, gci_band,
                    gci_regime, gci_status, weekly_as_of, price_basis,
                    quote_status, targets_hit, status, last_processed_candle, updated_at
                ) VALUES (
                    %s, 'XAUUSD', %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb,
                    %s, %s, %s, %s, %s, %s, %s, '[]'::jsonb, 'OPEN', %s, %s
                )
                ON CONFLICT (candidate_key) DO NOTHING
                RETURNING id
            """, (
                candidate_key, side, signal_time, detected_at, float(entry), float(stop),
                json.dumps(target_values),
                json.dumps(gis.get("rr") if isinstance(gis.get("rr"), list) else []),
                float(score) if score is not None else None, band, regime,
                gci_status, weekly_as_of, price_basis, quote_status,
                signal_time, datetime.now(timezone.utc),
            ))
            inserted = result.fetchone() is not None
            conn.commit()
            return inserted
    except Exception:
        # Research persistence must never affect a live market response.
        return False


def refresh_gis_gci_shadow_outcomes(
    candles_5m: list[dict[str, Any]],
    *,
    max_candidates: int = 500,
) -> dict[str, int]:
    """Advance unresolved shadow observations only through completed 5M candles."""
    if not database_configured():
        return {"checked": 0, "updated": 0, "resolved": 0, "data_gaps": 0}
    bars = _completed_bars(candles_5m)
    if not bars:
        return {"checked": 0, "updated": 0, "resolved": 0, "data_gaps": 0}

    checked = updated = resolved = data_gaps = 0
    try:
        with _get_pool().connection() as conn:
            rows = conn.execute("""
                SELECT id, side, signal_time, entry, stop_loss, take_profits,
                       targets_hit, status, last_processed_candle, bars_observed,
                       max_favourable_excursion_r, max_adverse_excursion_r
                FROM tradesight_gis_gci_shadow
                WHERE symbol = 'XAUUSD' AND status = 'OPEN'
                ORDER BY signal_time ASC
                LIMIT %s
            """, (max(1, min(int(max_candidates), 2000)),)).fetchall()

            for row in rows:
                checked += 1
                (
                    row_id, side, signal_time, entry, stop, raw_targets,
                    raw_hits, status, last_processed, bars_observed,
                    prior_mfe, prior_mae,
                ) = row
                signal_dt = _parse_datetime(signal_time)
                last_dt = _parse_datetime(last_processed) or signal_dt
                if signal_dt is None or last_dt is None:
                    continue
                targets = raw_targets if isinstance(raw_targets, list) else json.loads(raw_targets or "[]")
                hits_raw = raw_hits if isinstance(raw_hits, list) else json.loads(raw_hits or "[]")
                hits = {int(value) for value in hits_raw if str(value).isdigit() and 1 <= int(value) <= len(targets)}
                risk = abs(float(entry) - float(stop))
                if risk <= 0:
                    continue
                observed = int(bars_observed or 0)
                mfe = float(prior_mfe) if prior_mfe is not None else 0.0
                mae = float(prior_mae) if prior_mae is not None else 0.0
                new_status = str(status)
                outcome_at = None
                outcome_price = None
                new_last_dt = last_dt
                any_update = False

                for bar in bars:
                    stamp = int(bar["time"])
                    bar_dt = datetime.fromtimestamp(stamp, timezone.utc)
                    if bar_dt <= signal_dt or bar_dt <= new_last_dt:
                        continue

                    # A long provider outage within an open trading week censors
                    # this observation. The normal Friday-to-Sunday market closure
                    # is not treated as a missing-data failure.
                    gap_seconds = (bar_dt - new_last_dt).total_seconds()
                    if gap_seconds > 6 * 3600 and not _is_weekend_gap(new_last_dt, bar_dt):
                        new_status = "DATA_GAP"
                        outcome_at = bar_dt
                        new_last_dt = bar_dt
                        any_update = True
                        data_gaps += 1
                        break

                    observed += 1
                    new_last_dt = bar_dt
                    any_update = True
                    if side == "BUY":
                        favourable = (float(bar["high"]) - float(entry)) / risk
                        adverse = (float(entry) - float(bar["low"])) / risk
                        stop_hit = float(bar["low"]) <= float(stop)
                        touched = [index + 1 for index, target in enumerate(targets) if float(bar["high"]) >= float(target)]
                    else:
                        favourable = (float(entry) - float(bar["low"])) / risk
                        adverse = (float(bar["high"]) - float(entry)) / risk
                        stop_hit = float(bar["high"]) >= float(stop)
                        touched = [index + 1 for index, target in enumerate(targets) if float(bar["low"]) <= float(target)]
                    mfe = max(mfe, favourable)
                    mae = max(mae, adverse)
                    newly_touched = set(touched) - hits

                    if stop_hit and newly_touched:
                        # OHLC cannot reveal which level was touched first in this
                        # candle. Keep only earlier confirmed target hits.
                        new_status = "AMBIGUOUS_SAME_CANDLE"
                        outcome_at = bar_dt
                        outcome_price = float(stop)
                        any_update = True
                        break
                    if stop_hit:
                        highest = max(hits) if hits else 0
                        new_status = f"SL_AFTER_TP{highest}" if highest else "SL_HIT"
                        outcome_at = bar_dt
                        outcome_price = float(stop)
                        break
                    if touched:
                        hits.update(touched)
                        if len(targets) >= 4 and 4 in hits:
                            new_status = "TP4_HIT"
                            outcome_at = bar_dt
                            outcome_price = float(targets[3])
                            break

                if any_update:
                    conn.execute("""
                        UPDATE tradesight_gis_gci_shadow
                        SET targets_hit = %s::jsonb, status = %s,
                            outcome_at = COALESCE(%s, outcome_at),
                            outcome_price = COALESCE(%s, outcome_price),
                            bars_observed = %s, last_processed_candle = %s,
                            ambiguous_same_candle = %s,
                            max_favourable_excursion_r = %s,
                            max_adverse_excursion_r = %s,
                            updated_at = %s
                        WHERE id = %s AND status = 'OPEN'
                    """, (
                        json.dumps(sorted(hits)), new_status, outcome_at, outcome_price,
                        observed, new_last_dt, new_status == "AMBIGUOUS_SAME_CANDLE",
                        mfe, mae, datetime.now(timezone.utc), row_id,
                    ))
                    conn.commit()
                    updated += 1
                    if new_status in TERMINAL_STATUSES:
                        resolved += 1
            return {"checked": checked, "updated": updated, "resolved": resolved, "data_gaps": data_gaps}
    except Exception:
        return {"checked": checked, "updated": updated, "resolved": resolved, "data_gaps": data_gaps}


def _cohort_summary(records: list[dict[str, Any]]) -> dict[str, Any]:
    resolved = [row for row in records if row["status"] in TERMINAL_STATUSES]
    ambiguous = sum(row["status"] == "AMBIGUOUS_SAME_CANDLE" for row in records)
    data_gaps = sum(row["status"] == "DATA_GAP" for row in records)
    open_count = sum(row["status"] == "OPEN" for row in records)
    if not resolved:
        return {
            "candidate_count": len(records), "resolved_count": 0,
            "open_count": open_count, "ambiguous_count": ambiguous,
            "data_gap_count": data_gaps, "tp1_before_stop_pct": None,
            "sl_before_tp1_pct": None, "tp4_completed_pct": None,
            "mean_highest_tp_reached": None,
        }
    hits = [
        row.get("targets_hit") if isinstance(row.get("targets_hit"), list)
        else json.loads(row.get("targets_hit") or "[]")
        for row in resolved
    ]
    highest = [max((int(value) for value in levels), default=0) for levels in hits]
    count = len(resolved)
    tp1 = sum(value >= 1 for value in highest)
    sl_before = sum(row["status"] == "SL_HIT" for row in resolved)
    tp4 = sum(row["status"] == "TP4_HIT" for row in resolved)
    return {
        "candidate_count": len(records), "resolved_count": count,
        "open_count": open_count, "ambiguous_count": ambiguous,
        "data_gap_count": data_gaps,
        "tp1_before_stop_pct": round(tp1 / count * 100, 1),
        "sl_before_tp1_pct": round(sl_before / count * 100, 1),
        "tp4_completed_pct": round(tp4 / count * 100, 1),
        "mean_highest_tp_reached": round(sum(highest) / count, 2),
    }


def summarize_gis_gci_shadow_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Compare matched GIS observations with predeclared GCI-context cohorts."""
    all_rows = [dict(row) for row in rows]
    matched = [row for row in all_rows if row.get("gci_score") is not None]
    regime_aligned = [
        row for row in matched
        if (row.get("side") == "BUY" and row.get("gci_regime") == "BULL")
        or (row.get("side") == "SELL" and row.get("gci_regime") == "BEAR")
    ]
    cycle_aligned = [
        row for row in matched
        if (row.get("side") == "BUY" and "BOTTOMING" in str(row.get("gci_band") or ""))
        or (row.get("side") == "SELL" and "TOPPING" in str(row.get("gci_band") or ""))
    ]
    live_matched = [row for row in matched if row.get("price_basis") == "LIVE_QUOTE"]
    live_regime_aligned = [
        row for row in live_matched
        if (row.get("side") == "BUY" and row.get("gci_regime") == "BULL")
        or (row.get("side") == "SELL" and row.get("gci_regime") == "BEAR")
    ]
    live_cycle_aligned = [
        row for row in live_matched
        if (row.get("side") == "BUY" and "BOTTOMING" in str(row.get("gci_band") or ""))
        or (row.get("side") == "SELL" and "TOPPING" in str(row.get("gci_band") or ""))
    ]
    return {
        "status": "READY" if matched else "COLLECTING",
        "scope": "Prospective 5M GIS research candidates only; same observed cohort for matched comparisons.",
        "records": len(all_rows),
        "matched_gci_records": len(matched),
        "live_quote_matched_records": len(live_matched),
        "gis_all": _cohort_summary(all_rows),
        "gis_matched_baseline": _cohort_summary(matched),
        "gci_regime_aligned": _cohort_summary(regime_aligned),
        "gci_cycle_aligned": _cohort_summary(cycle_aligned),
        "live_quote_matched_baseline": _cohort_summary(live_matched),
        "live_quote_regime_aligned": _cohort_summary(live_regime_aligned),
        "live_quote_cycle_aligned": _cohort_summary(live_cycle_aligned),
        "caveats": [
            "This is a forward shadow study; no historic GIS candidate archive exists for retrospective replay.",
            "TP1/SL/TP4 figures are observed target-path statistics, not broker trade win rates or net returns.",
            "Same-5M-candle TP and SL collisions are marked ambiguous and excluded from resolved comparisons.",
            "Provider gaps are censored as data gaps; open and censored observations are not counted as resolved.",
            "Provisional GCI score bands are exploratory and have not been calibrated for this formula.",
            "No GCI cohort changes a signal, alert, position or demo order.",
        ],
    }


def get_gis_gci_shadow_summary(limit: int = 2000) -> dict[str, Any]:
    if not database_configured():
        return {"status": "UNAVAILABLE", "reason": "Persistent research storage is not configured."}
    try:
        with _get_pool().connection() as conn:
            rows = conn.execute("""
                SELECT side, gci_score, gci_band, gci_regime, status, targets_hit, price_basis
                FROM tradesight_gis_gci_shadow
                WHERE symbol = 'XAUUSD'
                ORDER BY detected_at DESC
                LIMIT %s
            """, (max(1, min(int(limit), 5000)),)).fetchall()
        mapped = [
            {
                "side": row[0], "gci_score": row[1], "gci_band": row[2],
                "gci_regime": row[3], "status": row[4], "targets_hit": row[5],
                "price_basis": row[6],
            }
            for row in rows
        ]
        summary = summarize_gis_gci_shadow_rows(mapped)
        summary["status"] = "READY" if summary["matched_gci_records"] else "COLLECTING"
        summary["storage_scope"] = "Last 2,000 observed XAUUSD GIS candidates (bounded)."
        return summary
    except Exception:
        return {"status": "UNAVAILABLE", "reason": "GIS/GCI shadow history is not available yet. Check persistent storage initialization."}
