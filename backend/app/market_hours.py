"""Exness XAUUSD trading-session calendar.

Times are sourced from the Exness instrument trading-hours schedule.
Exness changes XAUUSD hours with US daylight-saving time. All schedule
boundaries are evaluated in UTC; close-only periods are not entry-tradable.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

UTC = timezone.utc
NEW_YORK = ZoneInfo("America/New_York")


def _summer_schedule(now: datetime) -> bool:
    return now.astimezone(NEW_YORK).dst() != timedelta(0)


def _session_state(now: datetime) -> tuple[str, str]:
    """Return (state, phase) where state is OPEN or CLOSED."""
    now = now.astimezone(UTC)
    summer = _summer_schedule(now)
    weekday = now.weekday()  # Mon=0 ... Sun=6
    seconds = now.hour * 3600 + now.minute * 60 + now.second

    sunday_open = 22 * 3600 + (5 if summer else 5) * 60
    sunday_open = (21 if summer else 22) * 3600 + 5 * 60
    daily_close = (20 if summer else 21) * 3600 + 58 * 60
    daily_reopen = (22 if summer else 23) * 3600 + 2 * 60
    close_only_start = daily_reopen - 90

    if weekday == 5:  # Saturday
        return "CLOSED", "WEEKEND"
    if weekday == 6:  # Sunday
        close_only_start_sun = sunday_open - 210
        if seconds < close_only_start_sun:
            return "CLOSED", "WEEKEND"
        if seconds < sunday_open:
            return "CLOSED", "CLOSE_ONLY"
        return "OPEN", "TRADING"
    if weekday == 4:  # Friday
        return ("OPEN", "TRADING") if seconds < daily_close else ("CLOSED", "WEEKEND")
    # Monday through Thursday: daily maintenance break.
    if seconds < daily_close or seconds >= daily_reopen:
        return "OPEN", "TRADING"
    if seconds >= close_only_start:
        return "CLOSED", "CLOSE_ONLY"
    return "CLOSED", "DAILY_BREAK"


def xauusd_market_status(now: datetime | None = None) -> dict:
    """Describe the current Exness XAUUSD session and next entry-tradable open."""
    current = (now or datetime.now(UTC)).astimezone(UTC)
    state, phase = _session_state(current)
    next_open = None
    if state != "OPEN":
        # Minute stepping is sufficient for a UI countdown; round forward so
        # the returned time never claims the market opens before it actually does.
        candidate = current.replace(second=0, microsecond=0) + timedelta(minutes=1)
        for _ in range(8 * 24 * 60):
            if _session_state(candidate)[0] == "OPEN":
                next_open = candidate
                break
            candidate += timedelta(minutes=1)
    return {
        "market_status": "OPEN" if state == "OPEN" else "MARKET_CLOSED",
        "market_phase": phase,
        "next_open_at": next_open.isoformat().replace("+00:00", "Z") if next_open else None,
        "schedule_timezone": "UTC",
        "schedule_source": "Exness XAUUSD instrument trading hours",
    }


# V1 session references for instruments beyond Exness spot gold. Forex follows
# the standard Sunday 17:00–Friday 17:00 New York dealing week. BTCUSD trades
# continuously. Non-Exness gold uses a broad CFD reference session; broker
# holiday exceptions may differ and are intentionally not guessed.
FOREX_SESSION_SYMBOLS = frozenset({
    "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD",
    "USDCHF", "NZDUSD", "EURGBP", "USDNGN",
})


def _reference_session_state(symbol: str, now: datetime) -> tuple[bool, str]:
    local = now.astimezone(NEW_YORK)
    weekday = local.weekday()  # Monday=0 ... Sunday=6
    minute = local.hour * 60 + local.minute

    if symbol in FOREX_SESSION_SYMBOLS:
        is_open = (
            (weekday == 6 and minute >= 17 * 60)
            or weekday in {0, 1, 2, 3}
            or (weekday == 4 and minute < 17 * 60)
        )
        return is_open, "TRADING" if is_open else "WEEKEND"

    if symbol == "XAUUSD":
        is_open = (
            (weekday == 6 and minute >= 18 * 60)
            or (weekday in {0, 1, 2, 3} and (minute < 17 * 60 or minute >= 18 * 60))
            or (weekday == 4 and minute < 17 * 60)
        )
        if is_open:
            return True, "TRADING"
        if weekday in {0, 1, 2, 3} and 17 * 60 <= minute < 18 * 60:
            return False, "DAILY_BREAK"
        return False, "WEEKEND"

    return False, "UNCONFIGURED"


def _next_reference_open(symbol: str, current: datetime) -> datetime | None:
    candidate = current.astimezone(UTC).replace(second=0, microsecond=0) + timedelta(minutes=1)
    for _ in range(8 * 24 * 60):
        is_open, _ = _reference_session_state(symbol, candidate)
        if is_open:
            return candidate
        candidate += timedelta(minutes=1)
    return None


def instrument_market_status(
    symbol: str,
    provider: str | None = None,
    now: datetime | None = None,
) -> dict:
    """Return an instrument-aware scheduled market state for V1.

    XAUUSD retains the precise Exness schedule when the Exness feed is selected.
    Other instruments use explicit weekly reference schedules; unknown markets
    fail closed rather than being advertised as tradable.
    """
    normalized = str(symbol or "").strip().upper()
    current = (now or datetime.now(UTC)).astimezone(UTC)
    provider_name = str(provider or "").strip().lower()

    if normalized == "BTCUSD":
        return {
            "market_status": "OPEN",
            "market_phase": "CRYPTO_24_7",
            "next_open_at": None,
            "schedule_timezone": "UTC",
            "schedule_source": "Continuous cryptocurrency market reference",
        }

    if normalized == "XAUUSD" and (not provider_name or "exness" in provider_name):
        return xauusd_market_status(current)

    is_open, phase = _reference_session_state(normalized, current)
    next_open = None if is_open else _next_reference_open(normalized, current)
    if normalized in FOREX_SESSION_SYMBOLS:
        source = "Forex weekly reference session (Sunday 17:00 to Friday 17:00 New York)"
    elif normalized == "XAUUSD":
        source = "Gold CFD reference session (Sunday 18:00 to Friday 17:00 New York; weekday maintenance break)"
    else:
        source = "No configured session; scanning disabled"
    return {
        "market_status": "OPEN" if is_open else "MARKET_CLOSED",
        "market_phase": phase,
        "next_open_at": next_open.isoformat().replace("+00:00", "Z") if next_open else None,
        "schedule_timezone": "America/New_York",
        "schedule_source": source,
    }
