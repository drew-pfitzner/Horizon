"""Alert scheduler — evaluates watched tickers and pushes buy/sell signals.

Design goals (see ALERTS_PLAN.md):
  * Works end-of-day AND catches up on startup/resume (non-24/7 boxes), but the
    catch-up is bounded: a signal older than `alert_catchup_days` US business
    days is dropped rather than pushed (see catchup_days()).
  * ET-aware: the container clock is UTC, so the daily close and check time are
    computed in US/Eastern, and today's in-progress bar is dropped until close.
  * Bar-date dedupe: a signal fires at most once per (ticker, direction); stored
    bar dates prevent re-firing across restarts.
  * Single-flight: the timer and a manual "Check now" can't overlap.
  * Provisional slot: a check time before the close also evaluates today's
    still-open bar at its live price and pushes any edge marked provisional.
    The finished bar is checked as usual on the next run; a provisional push
    that held is not sent again (see _check_open_bar()).

Reuses the sm_job background-thread + ring-buffer pattern.
"""
import threading
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from db import get_db, get_setting, set_setting
from prices import fetch_history
from signals import evaluate
from notify import push_signal, action_for
import watch_sync

ET = ZoneInfo("America/New_York")
MARKET_CLOSE_HOUR = 16  # 4pm ET; today's bar isn't final before this
DEFAULT_CATCHUP_DAYS = 2  # US business days; see catchup_days()
_MAX_LOG_LINES = 200
_SNAPSHOT_WORKERS = 6  # parallel price fetches for the read-only snapshot

_run_lock = threading.Lock()      # single-flight: one evaluation pass at a time
_state_lock = threading.Lock()
_state = {
    "status": "idle",             # idle | running | done | error
    "started_at": None,
    "finished_at": None,
    "last_summary": None,
    "output": deque(maxlen=_MAX_LOG_LINES),
    "error": None,
}
_timer_thread = None
_stop = threading.Event()


# ─────────────────────────── state helpers ───────────────────────────

def get_state():
    with _state_lock:
        return {
            "status": _state["status"],
            "started_at": _state["started_at"],
            "finished_at": _state["finished_at"],
            "last_summary": _state["last_summary"],
            "output": list(_state["output"]),
            "error": _state["error"],
        }


def _append(line):
    with _state_lock:
        _state["output"].append(line)


def _set(**kw):
    with _state_lock:
        for k, v in kw.items():
            _state[k] = v


def is_running():
    return _run_lock.locked()


# ─────────────────────────── evaluation core ───────────────────────────

def _now_et():
    return datetime.now(ET)


def _slot_is_provisional():
    """True when alert_check_time falls before the close, so the daily slot
    runs while today's bar is still open."""
    hh, mm = _check_time()
    return (hh, mm) < (MARKET_CLOSE_HOUR, 0)


def _completed_bars(bars, now_et):
    """Drop today's in-progress bar (before the ET close) so we never evaluate
    an unfinished daily candle. Weekends/holidays have no today-bar → no-op."""
    if bars and bars[-1]["date"] == now_et.strftime("%Y-%m-%d") \
            and now_et.hour < MARKET_CLOSE_HOUR:
        return bars[:-1]
    return bars


def catchup_days():
    """How many US business days old a signal may be and still be pushed.

    A box that isn't on 24/7 comes back to a watermark that's days behind, and
    the catch-up run would otherwise push whatever it finds there — a
    three-month-old edge included. 0 = only the most recent completed bar."""
    try:
        return max(0, int(get_setting("alert_catchup_days", DEFAULT_CATCHUP_DAYS)))
    except (TypeError, ValueError):
        return DEFAULT_CATCHUP_DAYS


def _business_days_between(start, end):
    """Mon-Fri days after `start` up to and including `end` (ISO date strings).

    Weekends don't age a signal — a Friday close is still one business day old
    on Monday, which is the whole point of measuring the window this way. Market
    holidays do count: erring toward "too old" beats pushing a signal the user
    can no longer act on."""
    try:
        a, b = date.fromisoformat(start), date.fromisoformat(end)
    except (TypeError, ValueError):
        return 0
    days = 0
    while a < b:
        a += timedelta(days=1)
        if a.weekday() < 5:
            days += 1
    return days


def _already_sent(db, ticker, bar_date, direction):
    """True if this exact (ticker, bar, direction) push already succeeded.

    The watermark normally makes a repeat impossible, but it can be lost:
    watch_sync clears it when a dropped ticker returns after a week, a restored
    backup can be behind, and two runs could in principle race. alert_log is the
    record of what the phone actually received, so it gets the last word."""
    return db.execute(
        "SELECT 1 FROM alert_log WHERE ticker = ? AND bar_date = ? "
        "AND signal_dir = ? AND ok = 1 LIMIT 1",
        (ticker, bar_date, direction),
    ).fetchone() is not None


def _set_checked(db, ticker, bar_date):
    """Advance the per-ticker watermark to the latest evaluated bar."""
    db.execute(
        "UPDATE alert_watch SET last_checked_bar = ? WHERE ticker = ?",
        (bar_date, ticker),
    )


def _log(db, *, ticker, bucket, action, direction, kind, bar_date, price,
         message, ok, error, provisional=False):
    db.execute(
        "INSERT INTO alert_log (ticker, bucket, action, signal_dir, kind, "
        "bar_date, price, message, sent_at, transport, ok, error, provisional) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (ticker, bucket, action, direction, kind, bar_date, price, message,
         datetime.utcnow().isoformat() + "Z", "ntfy", 1 if ok else 0, error,
         1 if provisional else 0),
    )


def _sent_provisionally(db, ticker, bar_date, direction):
    return db.execute(
        "SELECT 1 FROM alert_log WHERE ticker = ? AND bar_date = ? "
        "AND signal_dir = ? AND ok = 1 AND provisional = 1 LIMIT 1",
        (ticker, bar_date, direction),
    ).fetchone() is not None


def _note_unconfirmed(db, ticker, series, after, directions):
    """Job-log line for each provisional push whose bar has now closed without
    the signal. Nothing is sent — by now the session it was for is over — but
    it's the answer to "did that early BUY hold?"."""
    closed = {s["date"]: s for s in series if s["date"] > after}
    if not closed:
        return
    rows = db.execute(
        "SELECT bar_date, signal_dir, action FROM alert_log WHERE ticker = ? "
        "AND ok = 1 AND provisional = 1 AND bar_date > ?", (ticker, after),
    ).fetchall()
    for r in rows:
        bar = closed.get(r["bar_date"])
        if r["signal_dir"] in directions and bar \
                and not bar["buy" if r["signal_dir"] == "BUY" else "sell"]:
            _append(f"{ticker}: provisional {r['action']} @ {r['bar_date']} "
                    "did not hold at the close")


def _check_open_bar(db, *, ticker, bucket, kind, bars, now_et, signal_params,
                    directions):
    """Provisional pass over today's still-open bar. Returns (fired, failed).

    Pushes an edge on that bar at its live price, marked provisional. The
    watermark is left alone: the bar isn't final, so the next run evaluates it
    again once it has closed. If the signal held, _already_sent() finds this
    push and nothing goes out twice; if it formed only in the last minutes, the
    next run pushes it as an ordinary catch-up from that close."""
    today = now_et.strftime("%Y-%m-%d")
    if not bars or bars[-1]["date"] != today or now_et.hour >= MARKET_CLOSE_HOUR:
        return 0, 0
    bar = evaluate(bars, kind=kind, params=signal_params)[-1]
    fired = failed = 0
    for direction in directions:
        if not bar["buy" if direction == "BUY" else "sell"]:
            continue
        action = action_for(bucket, direction)
        if _already_sent(db, ticker, today, direction):
            continue
        ok, err, title, body = push_signal(
            bucket, kind, direction, ticker, bar["close"],
            rsi=bar["rsi"], d=bar["d"], provisional=True)
        _log(db, ticker=ticker, bucket=bucket, action=action,
             direction=direction, kind=kind, bar_date=today,
             price=bar["close"], message=f"{title} — {body}",
             ok=ok, error=err, provisional=True)
        if ok:
            fired += 1
            _append(f"{ticker}: {action} @ {today} — sent (provisional)")
        else:
            failed += 1
            _append(f"{ticker}: {action} @ {today} — provisional send failed: {err}")
    return fired, failed


def _check_closed_bars(db, *, ticker, bucket, kind, bars, last_checked,
                       signal_params, max_age, directions, session_open=False):
    """Push the latest edge among completed bars past the watermark, then
    advance it. Returns (fired, failed).

    `session_open`: today's bar is still trading, so even the latest completed
    bar is yesterday's — the push says which close it's from."""
    latest_bar = bars[-1]["date"]
    series = evaluate(bars, kind=kind, params=signal_params)
    # Only bars newer than the watermark are eligible (catch-up window).
    eligible = [s for s in series if s["date"] > last_checked]

    _note_unconfirmed(db, ticker, series, last_checked, directions)
    fired = failed = 0
    send_failed = False
    for direction in directions:
        key = "buy" if direction == "BUY" else "sell"
        hits = [s for s in eligible if s[key]]
        if not hits:
            continue
        sig = hits[-1]  # only the latest edge in the window
        action = "ADD" if (bucket == "HELD" and direction == "BUY") else direction
        age = _business_days_between(sig["date"], latest_bar)

        # Past the catch-up window: too old to act on, so note it and
        # send nothing. The watermark still advances below, which is
        # what stops it resurfacing on every later run.
        if age > max_age:
            _append(f"{ticker}: {action} @ {sig['date']} — stale "
                    f"({age} business day{'' if age == 1 else 's'} old), skipped")
            continue

        # Belt and braces over the watermark — see _already_sent().
        if _already_sent(db, ticker, sig["date"], direction):
            if _sent_provisionally(db, ticker, sig["date"], direction):
                _append(f"{ticker}: {action} @ {sig['date']} — held at the close "
                        "(sent provisionally)")
            else:
                _append(f"{ticker}: {action} @ {sig['date']} — already sent, skipped")
            continue

        ok, err, title, body = push_signal(
            bucket, kind, direction, ticker, sig["close"],
            rsi=sig["rsi"], d=sig["d"],
            from_bar=sig["date"] if (age or session_open) else None)
        _log(db, ticker=ticker, bucket=bucket, action=action,
             direction=direction, kind=kind, bar_date=sig["date"],
             price=sig["close"], message=f"{title} — {body}",
             ok=ok, error=err)
        if ok:
            fired += 1
            _append(f"{ticker}: {action} @ {sig['date']} — sent")
        else:
            failed += 1
            send_failed = True
            _append(f"{ticker}: {action} @ {sig['date']} — send failed: {err}")

    # Advance the watermark only if delivery succeeded; a failed push
    # (ntfy down / topic not set) is retried on the next run, and since
    # we only ever fire the latest hit in the window it won't pile up.
    if not send_failed:
        _set_checked(db, ticker, latest_bar)
    return fired, failed


def run_checks(provisional=False):
    """Evaluate every active watch and push any due signals. Returns a summary
    dict. Safe to call concurrently — a second caller gets a 'busy' result.

    `provisional` (the daily slot, when it's set before the close) also checks
    today's still-open bar — see _check_open_bar()."""
    if not _run_lock.acquire(blocking=False):
        return {"busy": True}
    _set(status="running", started_at=datetime.utcnow().isoformat() + "Z",
         finished_at=None, error=None)
    now_et = _now_et()
    signal_params = get_setting("alert_signal", None)
    max_age = catchup_days()
    fired, failed, checked = 0, 0, 0
    fetched = {}   # ticker → (bars, source), reused for the Signal-now snapshot
    try:
        watch_sync.sync()
        with get_db() as db:
            watches = db.execute(
                "SELECT ticker, bucket, kind, last_checked_bar FROM alert_watch "
                "WHERE active = 1 ORDER BY ticker"
            ).fetchall()

            for w in watches:
                ticker, bucket, kind = w["ticker"], w["bucket"], w["kind"]
                last_checked = w["last_checked_bar"]
                checked += 1
                bars, source = fetch_history(ticker)
                fetched[ticker] = (bars, source)
                if not bars:
                    failed += 1
                    _append(f"{ticker}: price fetch failed")
                    _log(db, ticker=ticker, bucket=bucket, action=None,
                         direction=None, kind=kind, bar_date=None, price=None,
                         message=None, ok=False, error="price fetch failed")
                    continue

                open_bars = bars
                bars = _completed_bars(bars, now_et)
                session_open = len(bars) < len(open_bars)
                if not bars:
                    continue
                latest_bar = bars[-1]["date"]
                directions = ["BUY"] if bucket == "BUY" else ["BUY", "SELL"]

                # First time this ticker is evaluated: arm it at the current bar
                # and fire NOTHING. Only bars that close *after* this point ever
                # alert — matching TradingView (no back-fill of stale history).
                if not last_checked:
                    _set_checked(db, ticker, latest_bar)
                    _append(f"{ticker}: armed at {latest_bar} (no back-fill)")
                    continue

                if latest_bar > last_checked:
                    f, x = _check_closed_bars(
                        db, ticker=ticker, bucket=bucket, kind=kind, bars=bars,
                        last_checked=last_checked, signal_params=signal_params,
                        max_age=max_age, directions=directions,
                        session_open=provisional and session_open)
                    fired += f
                    failed += x

                if provisional and session_open:
                    f, x = _check_open_bar(
                        db, ticker=ticker, bucket=bucket, kind=kind,
                        bars=open_bars, now_et=now_et,
                        signal_params=signal_params, directions=directions)
                    fired += f
                    failed += x

        summary = {"checked": checked, "fired": fired, "failed": failed,
                   "at": now_et.isoformat()}
        # Taken after the sends above are committed, so this run's pushes
        # already read as "alerted". A snapshot failure never fails the check.
        try:
            refresh_snapshot(prefetched=fetched)
        except Exception as e:
            _append(f"Signal-now snapshot failed: {e}")
        _set(status="done", last_summary=summary)
        return summary
    except Exception as e:
        _append(f"ERROR: {e}")
        _set(status="error", error=str(e))
        return {"error": str(e), "checked": checked, "fired": fired}
    finally:
        _set(finished_at=datetime.utcnow().isoformat() + "Z")
        _run_lock.release()


# ─────────────────────────── read-only snapshot ───────────────────────────

def _latest_signal(series, directions):
    """Most recent edge-triggered signal in the series, for the given directions."""
    for s in reversed(series):
        for direction in directions:
            if s["buy" if direction == "BUY" else "sell"]:
                return {"direction": direction, "date": s["date"], "close": s["close"]}
    return None


def current_state(prefetched=None):
    """Snapshot of what every active watch looks like *right now*.

    `prefetched` maps ticker → (bars, source) from a check that already fetched
    them; only tickers missing from it are fetched here.

    Deliberately ignores the dedupe watermark and never pushes or writes. A
    normal check can't answer "is there a signal?" — a freshly armed ticker, or
    one whose signal already fired, is silent by design — so this is the view
    you need when the alert you expected never arrived.

    Per watch: the latest completed bar's indicators, whether that bar is itself
    an edge, and the most recent signal in the 2y window tagged with whether it
    was actually delivered ('sent'), never sent because the watermark was already
    past it ('missed'), or still eligible for the next check ('pending').
    """
    now_et = datetime.now(ET)
    signal_params = get_setting("alert_signal", None)
    max_age = catchup_days()
    watch_sync.sync()
    with get_db() as db:
        watches = [dict(r) for r in db.execute(
            "SELECT ticker, bucket, kind, last_checked_bar FROM alert_watch "
            "WHERE active = 1 ORDER BY ticker"
        ).fetchall()]
        delivered = {(r["ticker"], r["bar_date"], r["signal_dir"]) for r in db.execute(
            "SELECT ticker, bar_date, signal_dir FROM alert_log "
            "WHERE ok = 1 AND bar_date IS NOT NULL"
        ).fetchall()}
    if not watches:
        return []

    # Network-bound (one price fetch per ticker), so fan out.
    prefetched = prefetched or {}
    missing = [w["ticker"] for w in watches if w["ticker"] not in prefetched]
    got = {}
    if missing:
        with ThreadPoolExecutor(max_workers=_SNAPSHOT_WORKERS) as pool:
            got = dict(zip(missing, pool.map(fetch_history, missing)))
    histories = [prefetched.get(w["ticker"]) or got[w["ticker"]] for w in watches]

    out = []
    for w, (bars, source) in zip(watches, histories):
        row = {"ticker": w["ticker"], "bucket": w["bucket"], "kind": w["kind"],
               "last_checked_bar": w["last_checked_bar"], "source": source,
               "bar_date": None, "close": None, "rsi": None, "k": None, "d": None,
               "signal": None, "action": None, "last_signal": None, "error": None}
        bars = _completed_bars(bars, now_et) if bars else []
        if not bars:
            row["error"] = "price fetch failed" if not source else "no completed bars"
            out.append(row)
            continue

        series = evaluate(bars, kind=w["kind"], params=signal_params)
        directions = ["BUY"] if w["bucket"] == "BUY" else ["BUY", "SELL"]
        latest = series[-1]
        row.update(bar_date=latest["date"], close=latest["close"],
                   rsi=latest["rsi"], k=latest["k"], d=latest["d"])
        row["signal"] = next(
            (dd for dd in directions if latest["buy" if dd == "BUY" else "sell"]), None)
        if row["signal"]:
            row["action"] = action_for(w["bucket"], row["signal"])

        last = _latest_signal(series, directions)
        if last:
            last["action"] = action_for(w["bucket"], last["direction"])
            key = (w["ticker"], last["date"], last["direction"])
            # How many business days behind the latest bar it is — the same
            # measure the catch-up window uses, so "stale" here means the next
            # check would skip it too.
            last["business_days_old"] = _business_days_between(
                last["date"], latest["date"])
            if key in delivered:
                last["delivery"] = "sent"
            elif w["last_checked_bar"] and last["date"] <= w["last_checked_bar"]:
                last["delivery"] = "missed"
            elif last["business_days_old"] > max_age:
                last["delivery"] = "stale"
            else:
                last["delivery"] = "pending"
            row["last_signal"] = last
        out.append(row)
    return out


def refresh_snapshot(prefetched=None):
    """Compute current_state() and keep it, so the Alerts tab opens with it
    already filled in instead of waiting on a price fetch per ticker."""
    rows = current_state(prefetched=prefetched)
    snap = {"at": datetime.utcnow().isoformat() + "Z", "rows": rows}
    set_setting("alert_snapshot", snap)
    return snap


def get_snapshot():
    """The last stored snapshot, or None if one has never been taken."""
    return get_setting("alert_snapshot", None)


def _snapshot_age_hours():
    snap = get_snapshot()
    try:
        at = datetime.fromisoformat(snap["at"].rstrip("Z"))
    except (TypeError, KeyError, ValueError, AttributeError):
        return None
    return (datetime.utcnow() - at).total_seconds() / 3600


def _daily_run():
    """The scheduled slot: a full check when alerts are on (which refreshes the
    snapshot itself), otherwise just the snapshot so Signal now stays current."""
    if get_setting("alert_enabled", False):
        run_checks(provisional=_slot_is_provisional())
        return
    try:
        refresh_snapshot()
    except Exception as e:
        _append(f"Signal-now snapshot failed: {e}")


# ─────────────────────────── scheduler thread ───────────────────────────

def _check_time():
    """alert_check_time (ET) as (hour, minute); 16:20 if unset or garbled."""
    hhmm = get_setting("alert_check_time", "16:20") or "16:20"
    try:
        hh, mm = (int(x) for x in hhmm.split(":"))
        if 0 <= hh < 24 and 0 <= mm < 60:
            return hh, mm
    except (ValueError, AttributeError):
        pass
    return 16, 20


def _next_check_delay(now_et):
    """Seconds until the next occurrence of alert_check_time (ET)."""
    hh, mm = _check_time()
    target = now_et.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if target <= now_et:
        target += timedelta(days=1)
    return max(1.0, (target - now_et).total_seconds())


def next_check_at(now_et=None):
    """When the daily slot next runs on a trading weekday, as an aware ET
    datetime. The scheduler wakes every day, but a Saturday or Sunday slot has no
    new bar to push, so the answer the app shows ("next alert") skips them. NYSE
    holidays are not skipped yet (step 4 of the spec brings the calendar)."""
    now_et = now_et or datetime.now(ET)
    hh, mm = _check_time()
    target = now_et.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if target <= now_et:
        target += timedelta(days=1)
    while target.weekday() >= 5:
        target += timedelta(days=1)
    return target


def _loop():
    # On boot: catch up immediately on anything missed while the box was off.
    if get_setting("alert_enabled", False):
        _append("Boot catch-up run")
        run_checks()
    else:
        age = _snapshot_age_hours()
        if age is None or age > 20:
            _daily_run()
    while not _stop.is_set():
        delay = _next_check_delay(datetime.now(ET))
        # Wake at least hourly so a mid-day settings change (check time / enable)
        # is picked up without waiting a full day.
        if _stop.wait(min(delay, 3600)):
            break
        if delay <= 3600:
            _daily_run()


def start_scheduler():
    """Start the background timer thread (idempotent)."""
    global _timer_thread
    if _timer_thread and _timer_thread.is_alive():
        return
    _stop.clear()
    _timer_thread = threading.Thread(target=_loop, daemon=True)
    _timer_thread.start()
