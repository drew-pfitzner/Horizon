"""NYSE trading calendar: full-day holidays and 13:00 early closes, per year.

A plain table, not a rules engine. NYSE publishes its calendar a few years out
and the odd one-off closure (a national day of mourning) can't be derived
anyway. Extend `HOLIDAYS` / `EARLY_CLOSES` each year; a year missing from the
table falls back to "every weekday is a full session" and `known_year()` says
so, which the alert job reports in its log.

Times are America/New_York, so daylight saving on both sides of the Pacific is
handled by zoneinfo, not here.
"""
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
REGULAR_CLOSE = time(16, 0)
EARLY_CLOSE = time(13, 0)

HOLIDAYS = {
    2025: ["2025-01-01", "2025-01-09", "2025-01-20", "2025-02-17", "2025-04-18",
           "2025-05-26", "2025-06-19", "2025-07-04", "2025-09-01", "2025-11-27",
           "2025-12-25"],
    2026: ["2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25",
           "2026-06-19", "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25"],
    # 2027: Juneteenth (Sat) → Fri 18 Jun; 4 July (Sun) → Mon 5; Christmas (Sat) → Fri 24.
    2027: ["2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31",
           "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24"],
    # 2028: New Year's Day is a Saturday and NYSE doesn't observe it on Fri 31 Dec.
    2028: ["2028-01-17", "2028-02-21", "2028-04-14", "2028-05-29", "2028-06-19",
           "2028-07-04", "2028-09-04", "2028-11-23", "2028-12-25"],
}

EARLY_CLOSES = {
    2025: ["2025-07-03", "2025-11-28", "2025-12-24"],
    2026: ["2026-11-27", "2026-12-24"],
    2027: ["2027-11-26"],
    2028: ["2028-07-03", "2028-11-24"],
}

_HOL = {date.fromisoformat(d) for ds in HOLIDAYS.values() for d in ds}
_EARLY = {date.fromisoformat(d) for ds in EARLY_CLOSES.values() for d in ds}


def known_year(year):
    """True when the table covers `year`; otherwise only weekends are closed."""
    return year in HOLIDAYS


def is_holiday(d):
    return d in _HOL


def is_trading_day(d):
    return d.weekday() < 5 and d not in _HOL


def close_time(d):
    """The ET close on `d` (13:00 on an early-close day), or None if closed."""
    if not is_trading_day(d):
        return None
    return EARLY_CLOSE if d in _EARLY else REGULAR_CLOSE


def close_dt(d):
    """The close on `d` as an aware ET datetime, or None if the market is shut."""
    t = close_time(d)
    return datetime.combine(d, t, tzinfo=ET) if t else None


def session_close(now_et):
    """Today's close as an aware ET datetime. A non-trading day falls back to
    16:00, which only matters if a price feed somehow returns a bar for it."""
    d = now_et.date()
    return close_dt(d) or datetime.combine(d, REGULAR_CLOSE, tzinfo=ET)


def trading_days_from(d, limit=15):
    """Trading days starting at `d` (inclusive), at most `limit` calendar days on."""
    for i in range(limit):
        day = d + timedelta(days=i)
        if is_trading_day(day):
            yield day
