"""Background jobs for the Market Check: the S5FI rebuild and the daily auto-fill.

Two things run here, on the sm_job / alert_job pattern (worker thread + ring
buffer + single-flight lock):

  * refresh_s5fi() — recomputes the % of S&P 500 members above their 50DMA.
    Takes a minute or two (see market_data.compute_s5fi), so it never runs
    inline in a request; the UI starts it and polls for the result.
  * auto_fill() — fetches all six indicators and upserts the day's market_check
    row, so the gate is already computed when you open the app.

The scheduler wakes once a day at `mc_auto_local_time` on the device's own
clock (default 05:30, so the day's gate is ready before you are) and, on boot,
catches up if the box was off when that time passed.
"""
import threading
from collections import deque
from datetime import datetime, date, timedelta

from db import get_setting, set_setting
import market_data

_MAX_LOG_LINES = 200

_s5fi_lock = threading.Lock()
_fill_lock = threading.Lock()
_state_lock = threading.Lock()
_state = {
    "status": "idle",          # idle | running | done | error
    "started_at": None,
    "finished_at": None,
    "result": None,
    "output": deque(maxlen=_MAX_LOG_LINES),
    "error": None,
}
_timer_thread = None
_stop = threading.Event()


TIME_KEY = "mc_auto_local_time"   # device-local; the old ET "mc_auto_time" is ignored
DEFAULT_TIME = "05:30"


def _zone():
    from update_job import _zone as z
    return z()


def _local_now():
    return datetime.now(_zone())


def zone_name():
    from update_job import _zone_name
    return _zone_name(_zone())


# ─────────────────────────── state helpers ───────────────────────────

def get_state():
    with _state_lock:
        return {
            "status": _state["status"],
            "started_at": _state["started_at"],
            "finished_at": _state["finished_at"],
            "result": _state["result"],
            "output": list(_state["output"]),
            "error": _state["error"],
        }


def _append(line):
    with _state_lock:
        _state["output"].append(str(line))


def _set(**kw):
    with _state_lock:
        for k, v in kw.items():
            _state[k] = v


def is_running():
    return _s5fi_lock.locked()


# ─────────────────────────── S5FI refresh ───────────────────────────

def refresh_s5fi():
    """Recompute and cache S5FI. Returns the result dict, or a busy marker."""
    if not _s5fi_lock.acquire(blocking=False):
        return {"busy": True}
    _set(status="running", started_at=datetime.utcnow().isoformat() + "Z",
         finished_at=None, result=None, error=None)
    with _state_lock:
        _state["output"].clear()
    try:
        result = market_data.compute_s5fi(log=_append)
        market_data.store_s5fi(result)
        if result.get("error"):
            _set(status="error", error=result["error"], result=result)
        else:
            _set(status="done", result=result)
        return result
    except Exception as e:
        _append(f"ERROR: {e}")
        _set(status="error", error=str(e))
        return {"value": None, "error": str(e)}
    finally:
        _set(finished_at=datetime.utcnow().isoformat() + "Z")
        _s5fi_lock.release()


def start_s5fi_refresh():
    """Kick the recompute off in a thread. False if one is already running."""
    if is_running():
        return False
    threading.Thread(target=refresh_s5fi, daemon=True).start()
    return True


# ─────────────────────────── daily auto-fill ───────────────────────────

def auto_fill(force_s5fi=True, save=True, day=None):
    """Fetch all six indicators and (optionally) save the day's market check.

    Recomputes S5FI first when the cached reading is for an older bar, so the
    saved row isn't part-fresh. Returns {snapshot, saved, date, missing}.
    """
    if not _fill_lock.acquire(blocking=False):
        return {"busy": True}
    try:
        cache, stale = market_data.cached_s5fi()
        if force_s5fi and stale:
            _append("S5FI is stale — recomputing before the fill")
            refresh_s5fi()

        snap = market_data.snapshot()
        form = market_data.to_form(snap)
        missing = [k for k in ("st_louis_fed", "vix", "rsi", "stochastic",
                               "s5fi", "fear_greed") if k not in form]
        day = day or _session_date()
        saved = False
        if save and not missing:
            from routes.market_check import upsert_values
            upsert_values(day, form, notes_if_new="Auto-filled from live data")
            saved = True
            set_setting("mc_auto_last_run", _local_now().isoformat(timespec="seconds"))
        elif missing:
            _append(f"not saved — no value for: {', '.join(missing)}")
        return {"snapshot": snap, "saved": saved, "date": day, "missing": missing}
    finally:
        _fill_lock.release()


def _session_date():
    """The date to file the check under: today on the device's own clock.

    The check is for *your* trading day: the 05:30 fill is the gate you trade
    on that morning, and the Market Check tab files a hand fetch under the
    browser's date, so both land on the same row.
    """
    return _local_now().date().isoformat()


# ─────────────────────────── scheduler ───────────────────────────

def slot_time():
    hhmm = get_setting(TIME_KEY, DEFAULT_TIME) or DEFAULT_TIME
    try:
        hh, mm = (int(x) for x in hhmm.split(":"))
        return hh, mm
    except (ValueError, AttributeError):
        return 5, 30


def _next_run_delay(now):
    """Seconds until the next mc_auto_local_time on the device's clock."""
    hh, mm = slot_time()
    target = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return max(1.0, (target - now).total_seconds())


def next_run_at(now=None):
    now = now or _local_now()
    return now + timedelta(seconds=_next_run_delay(now))


def _ran_today(now):
    """True if a fill was saved on today's local date. The stamp may be an
    older ET one, so it's compared as a moment, not as text."""
    last = get_setting("mc_auto_last_run", "") or ""
    try:
        at = datetime.fromisoformat(last)
    except (TypeError, ValueError):
        return False
    if at.tzinfo is None:
        at = at.replace(tzinfo=now.tzinfo)
    return at.astimezone(now.tzinfo).date() == now.date()


def _loop():
    # Boot catch-up: if today's run time has already passed and the box was off
    # for it, fill now rather than waiting until tomorrow.
    now = _local_now()
    if get_setting("mc_auto_enabled", False) and not _ran_today(now) \
            and _next_run_delay(now) > 12 * 3600:
        _append("Boot catch-up fill")
        try:
            auto_fill()
        except Exception as e:
            _append(f"catch-up failed: {e}")

    while not _stop.is_set():
        delay = _next_run_delay(_local_now())
        # Wake hourly so a settings change lands without a full day's wait.
        if _stop.wait(min(delay, 3600)):
            break
        if delay <= 3600 and get_setting("mc_auto_enabled", False):
            try:
                auto_fill()
            except Exception as e:
                _append(f"scheduled fill failed: {e}")


def start_scheduler():
    """Start the daily timer thread (idempotent)."""
    global _timer_thread
    if _timer_thread and _timer_thread.is_alive():
        return
    _stop.clear()
    _timer_thread = threading.Thread(target=_loop, daemon=True)
    _timer_thread.start()
