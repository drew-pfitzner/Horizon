"""When the daily alert check runs (spec §5): Before close / After close / Auto.

Every slot is measured from the NYSE close in America/New_York, taken from the
market calendar, so an early-close day (13:00) moves the slot with it and
daylight saving on both sides is zoneinfo's problem, not ours.

  * after   — close + offset; confirmed signals only.
  * before  — close − offset; today's open bar is checked at its live price and
              pushes are provisional. A follow-up runs at close + offset and
              only says something if a provisional signal did not hold.
  * auto    — "before" when close − offset, on the device's own clock, is at or
              after "usually up by"; otherwise "after". In Sydney with the
              defaults that's before the close from November to March (the
              close is 08:00 there) and after it in the Australian winter.

Pure functions over a config dict, so the arithmetic is testable without a DB.
"""
from datetime import datetime, time, timedelta

import market_calendar as cal
from market_calendar import ET

MODES = ("before", "after", "auto")
DEFAULT_OFFSET = 15
OFFSET_BOUNDS = (1, 120)
DEFAULT_UP_BY = "07:00"


def parse_hhmm(raw, default=time(7, 0)):
    """'HH:MM' as a time, or `default` if it doesn't parse."""
    try:
        hh, mm = (int(x) for x in str(raw).split(":"))
        if 0 <= hh < 24 and 0 <= mm < 60:
            return time(hh, mm)
    except (TypeError, ValueError):
        pass
    return default


def clean(cfg):
    """Coerce a raw {when, offset, up_by} dict to valid values."""
    cfg = cfg or {}
    when = str(cfg.get("when") or "after").lower()
    if when not in MODES:
        when = "after"
    try:
        offset = int(cfg.get("offset", DEFAULT_OFFSET))
    except (TypeError, ValueError):
        offset = DEFAULT_OFFSET
    lo, hi = OFFSET_BOUNDS
    offset = max(lo, min(hi, offset))
    up_by = parse_hhmm(cfg.get("up_by"))
    return {"when": when, "offset": offset, "up_by": up_by.strftime("%H:%M")}


def mode_for(day, cfg, tz):
    """'before' or 'after' for a trading day, resolving Auto. None if shut."""
    close = cal.close_dt(day)
    if close is None:
        return None
    cfg = clean(cfg)
    if cfg["when"] != "auto":
        return cfg["when"]
    early = (close - timedelta(minutes=cfg["offset"])).astimezone(tz)
    up_by = parse_hhmm(cfg["up_by"])
    return "before" if early.time() >= up_by else "after"


def slots_for_day(day, cfg, tz):
    """The day's runs as [(aware ET datetime, kind)], kind one of
    'provisional' (before the close), 'check' (after it) and 'followup'
    (after the close on a before-close day). Empty on a holiday or weekend."""
    close = cal.close_dt(day)
    if close is None:
        return []
    cfg = clean(cfg)
    off = timedelta(minutes=cfg["offset"])
    if mode_for(day, cfg, tz) == "before":
        return [(close - off, "provisional"), (close + off, "followup")]
    return [(close + off, "check")]


def next_slot(now_et, cfg, tz, include_followup=True):
    """The first slot strictly after `now_et`: (aware ET datetime, kind), or
    None if nothing falls in the next couple of weeks (it always does)."""
    start = (now_et.astimezone(ET).date()) - timedelta(days=1)
    for day in cal.trading_days_from(start, limit=20):
        for at, kind in slots_for_day(day, cfg, tz):
            if kind == "followup" and not include_followup:
                continue
            if at > now_et:
                return at, kind
    return None


def prev_slot(now_et, cfg, tz, lookback_days=10):
    """The last check slot (not a follow-up) at or before `now_et`:
    (aware ET datetime, kind), or None. What a boot catch-up compares against."""
    start = now_et.astimezone(ET).date() - timedelta(days=lookback_days)
    best = None
    for day in cal.trading_days_from(start, limit=lookback_days + 2):
        for at, kind in slots_for_day(day, cfg, tz):
            if kind != "followup" and at <= now_et:
                best = (at, kind)
    return best


def mode_of(kind):
    return "before" if kind == "provisional" else "after"
