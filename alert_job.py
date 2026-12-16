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
  * Timing (spec §5, alert_schedule.py): Before close / After close / Auto,
    an offset from the NYSE close, on the NYSE calendar (market_calendar.py):
    no runs on holidays, early closes at 13:00.
  * Before close: the slot also evaluates today's still-open bar at its live
    price and pushes any edge marked provisional. A follow-up after the close
    sends a short message only if one of those did not hold; the finished bar
    is then checked as usual and a provisional push that held is not resent.
  * One push per run: every action goes into a single ntfy message
    (notify.push_summary), logged per ticker in alert_log.
  * What a signal does (spec §3/§4, decide()): a BUY edge is BUY when not
    held, ADD when held, Value and the lot fits under the cap, else nothing;
    NO TRADE blocks both. A SELL edge is SELL (all lots) only when the combined
    position is in profit after fees, EXIT when the stock is Written off, else
    nothing ("held: in loss"). A suppressed signal is logged in the job log and
    its bar still moves the watermark.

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
from notify import format_item, push_summary, push_quiet
from fees import schedule as fee_schedule, tiered_commission
import labels
import alert_schedule
import market_calendar as cal
import watch_sync

ET = ZoneInfo("America/New_York")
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


def _session_open(now_et):
    """True before today's close (13:00 on an early-close day)."""
    return now_et < cal.session_close(now_et)


def _completed_bars(bars, now_et):
    """Drop today's in-progress bar (before the ET close) so we never evaluate
    an unfinished daily candle. Weekends/holidays have no today-bar → no-op."""
    if bars and bars[-1]["date"] == now_et.strftime("%Y-%m-%d") \
            and _session_open(now_et):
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


def _review_provisional(db, ticker, series, max_age):
    """Settle this ticker's provisional pushes whose bar has now closed.

    Returns (held_ids, faded): alert_log ids whose signal held at the close,
    and dicts for those that faded. A faded one gets a short "did not hold"
    line in the next push; the caller marks `followup` once that is sent, so
    it's said once. One older than the catch-up window is just closed off."""
    closed = {s["date"]: s for s in series}
    if not closed:
        return [], []
    latest = series[-1]["date"]
    rows = db.execute(
        "SELECT id, bar_date, signal_dir, action FROM alert_log WHERE ticker = ? "
        "AND ok = 1 AND provisional = 1 AND followup IS NULL", (ticker,),
    ).fetchall()
    held, faded = [], []
    for r in rows:
        bar = closed.get(r["bar_date"])
        if not bar:
            continue
        if bar["buy" if r["signal_dir"] == "BUY" else "sell"]:
            held.append(r["id"])
            _append(f"{ticker}: provisional {r['action']} @ {r['bar_date']} "
                    "held at the close")
        elif _business_days_between(r["bar_date"], latest) > max_age:
            _mark_followup(db, [r["id"]], "expired")
        else:
            faded.append({"id": r["id"], "ticker": ticker, "action": r["action"],
                          "bar_date": r["bar_date"]})
            _append(f"{ticker}: provisional {r['action']} @ {r['bar_date']} "
                    "did not hold at the close")
    return held, faded


def _mark_followup(db, ids, value):
    for i in ids:
        db.execute("UPDATE alert_log SET followup = ? WHERE id = ?", (value, i))


def _item(*, ticker, bucket, kind, direction, action, bar, from_bar=None,
          provisional=False):
    return {"ticker": ticker, "bucket": bucket, "kind": kind,
            "direction": direction, "action": action,
            "bar_date": bar["date"], "price": bar["close"],
            "rsi": bar.get("rsi"), "d": bar.get("d"),
            "from_bar": from_bar, "provisional": provisional}


def in_profit(pos, price, sched=None):
    """Combined position in profit after fees: what selling every share at
    `price` brings in, less the Tiered exit commission, against what the
    lots cost including their entry commissions. None if unknown."""
    if not pos or not pos.get("shares") or price is None or pos.get("cost") is None:
        return None
    shares = pos["shares"]
    proceeds = shares * price - tiered_commission(shares, price, sched or fee_schedule())
    return proceeds > pos["cost"]


def decide(direction, ticker, bucket, price, ctx):
    """What an engine edge means for this ticker (spec §3/§4).

    Returns (action, reason): action is BUY / ADD / SELL / EXIT, or None with
    the reason it was held back ("held: Swing", "held: in loss", ...)."""
    ctx = ctx or {}
    pos = (ctx.get("positions") or {}).get(ticker)
    research = (ctx.get("research") or {}).get(ticker) or {}
    if direction == "BUY":
        if ctx.get("crash_risk") == "NO_TRADE":
            return None, "blocked: NO TRADE"
        if bucket != "HELD":
            return "BUY", None
        value = labels.price_label(price, research.get("mos"))
        if value is None:
            return None, "held: no valuation, no add"
        if value != "Value":
            return None, "held: Swing, no add"
        pct, lot, cap = (pos or {}).get("pct"), ctx.get("lot_pct"), ctx.get("cap_pct") or 5.0
        if pct is not None and lot and pct + lot > cap + 1e-9:
            return None, f"held: Value at the cap ({pct:.1f}% + {lot:g}% > {cap:g}%)"
        return "ADD", None
    if bucket != "HELD":
        return None, "not held"
    if research.get("label") == labels.WRITTEN_OFF:
        return "EXIT", None
    if in_profit(pos, price, ctx.get("fees")) is False:
        return None, "held: in loss"
    return "SELL", None


def _check_open_bar(db, *, ticker, bucket, kind, bars, now_et, signal_params,
                    directions, ctx=None):
    """Provisional pass over today's still-open bar. Returns the actions due.

    An edge on that bar is pushed at its live price, marked provisional. The
    watermark is left alone: the bar isn't final, so the next run evaluates it
    again once it has closed. If the signal held, _already_sent() finds this
    push and nothing goes out twice; if it formed only in the last minutes, the
    next run pushes it as an ordinary catch-up from that close."""
    today = now_et.strftime("%Y-%m-%d")
    if not bars or bars[-1]["date"] != today or not _session_open(now_et):
        return []
    bar = evaluate(bars, kind=kind, params=signal_params,
                   risk=(ctx or {}).get("risk"))[-1]
    out = []
    for direction in directions:
        if not bar["buy" if direction == "BUY" else "sell"]:
            continue
        if _already_sent(db, ticker, today, direction):
            continue
        action, reason = decide(direction, ticker, bucket, bar["close"], ctx)
        if not action:
            _append(f"{ticker}: {direction} signal @ {today} (provisional) — {reason}")
            continue
        out.append(_item(ticker=ticker, bucket=bucket, kind=kind, action=action,
                         direction=direction, bar=bar, provisional=True))
    return out


def _check_closed_bars(db, *, ticker, bucket, kind, bars, last_checked,
                       signal_params, max_age, directions, session_open=False,
                       ctx=None):
    """The latest edge among completed bars past the watermark.

    Returns {items, held, faded}: the actions due (sent by the caller in the
    run's one push, which then advances the watermark to bars[-1] if it went
    out) and the provisional pushes this ticker's newly closed bars settle.

    `session_open`: today's bar is still trading, so even the latest completed
    bar is yesterday's — the push says which close it's from."""
    latest_bar = bars[-1]["date"]
    series = evaluate(bars, kind=kind, params=signal_params,
                      risk=(ctx or {}).get("risk"))
    # Only bars newer than the watermark are eligible (catch-up window).
    eligible = [s for s in series if s["date"] > last_checked]

    held, faded = _review_provisional(db, ticker, series, max_age)
    items = []
    for direction in directions:
        key = "buy" if direction == "BUY" else "sell"
        hits = [s for s in eligible if s[key]]
        if not hits:
            continue
        sig = hits[-1]  # only the latest edge in the window
        action, reason = decide(direction, ticker, bucket, sig["close"], ctx)
        action = action or direction
        age = _business_days_between(sig["date"], latest_bar)

        # Past the catch-up window: too old to act on, so note it and
        # send nothing. The watermark still advances, which is what stops
        # it resurfacing on every later run.
        if age > max_age:
            _append(f"{ticker}: {action} @ {sig['date']} — stale "
                    f"({age} business day{'' if age == 1 else 's'} old), skipped")
            continue

        # Belt and braces over the watermark — see _already_sent().
        if _already_sent(db, ticker, sig["date"], direction):
            if not _sent_provisionally(db, ticker, sig["date"], direction):
                _append(f"{ticker}: {action} @ {sig['date']} — already sent, skipped")
            elif not held:
                _append(f"{ticker}: {action} @ {sig['date']} — held at the close "
                        "(sent provisionally)")
            continue

        # Held back by the position (Swing, at the cap, in loss, NO TRADE):
        # logged here, nothing sent, and the watermark still moves past it.
        if reason:
            _append(f"{ticker}: {direction} signal @ {sig['date']} — {reason}")
            continue

        items.append(_item(
            ticker=ticker, bucket=bucket, kind=kind, direction=direction,
            action=action, bar=sig,
            from_bar=sig["date"] if (age or session_open) else None))
    return {"items": items, "held": held, "faded": faded}


def _fx(rates, frm, to):
    """Same lookup as utils.js fxRate: direct pair, else the inverse."""
    frm, to = (frm or "USD").upper(), (to or "USD").upper()
    if frm == to:
        return 1.0
    rates = rates or {}
    e = rates.get(f"{frm}_{to}") or {}
    if e.get("rate"):
        return float(e["rate"])
    inv = rates.get(f"{to}_{frm}") or {}
    if inv.get("rate"):
        return 1 / float(inv["rate"])
    return None


def _summary_context(db):
    """What the summary push needs to say "US$105" and "lot 3, 2.0% room":
    today's lot size from the latest market check, and each open position as
    a % of the stored portfolio value. Anything unknown is left out."""
    port = get_setting("portfolio", {}) or {}
    try:
        value = float(port.get("value") or 0)
    except (TypeError, ValueError):
        value = 0.0
    ccy = (port.get("currency") or "AUD").upper()
    rates = get_setting("fx_rates", {}) or {}
    # The lot is shown in the trade currency (Settings → Position Sizing,
    # USD by default since the stocks are US); without a rate it stays in the
    # portfolio's own currency rather than being wrong.
    lot_ccy = (get_setting("lot_currency", "USD") or "USD").upper()
    if lot_ccy != "USD":          # "BASE": the portfolio's own currency
        lot_ccy = ccy
    lot_fx = _fx(rates, ccy, lot_ccy)
    if lot_fx is None:
        lot_ccy, lot_fx = ccy, 1.0
    row = db.execute("SELECT position_size_pct FROM market_check "
                     "ORDER BY date DESC LIMIT 1").fetchone()
    lot_pct = row["position_size_pct"] if row else None
    gate = db.execute("SELECT crash_risk, position_size_level FROM market_check "
                      "ORDER BY date DESC LIMIT 1").fetchone()
    sched = fee_schedule()
    ctx = {"ccy": lot_ccy, "lot_pct": lot_pct, "fees": sched,
           "risk": gate["position_size_level"] if gate else None,
           "crash_risk": gate["crash_risk"] if gate else None,
           "research": watch_sync.research_state(db),
           "lot_base": value * lot_pct / 100 * lot_fx if value and lot_pct else None,
           "cap_pct": float(get_setting("max_position_pct", 5.0) or 5.0),
           "positions": {}}
    agg = {}
    for t in db.execute("SELECT ticker, entry_price, shares, entry_fee, currency "
                        "FROM trades WHERE exit_date IS NULL").fetchall():
        if not t["entry_price"] or not t["shares"]:
            continue
        a = agg.setdefault(t["ticker"], {"cost": 0.0, "shares": 0.0, "gross": 0.0,
                                          "fx": _fx(rates, t["currency"], ccy)})
        gross = t["entry_price"] * t["shares"]
        a["gross"] += gross
        fee = t["entry_fee"]
        if fee is None:   # NULL = estimate (fees.py), as routes/trades does
            fee = tiered_commission(t["shares"], t["entry_price"], sched)
        a["cost"] += gross + fee
        a["shares"] += t["shares"]
    for ticker, a in agg.items():
        ctx["positions"][ticker] = {
            "avg_entry": a["gross"] / a["shares"],
            "shares": a["shares"], "cost": a["cost"],
            "pct": (a["cost"] * a["fx"] / value * 100) if (a["fx"] and value) else None,
        }
    return ctx


def _send_run(db, items, faded, held, *, checked, quiet_ok, ctx=None):
    """The run's one push, then its bookkeeping. Returns (fired, failed, ok).

    Every action is logged under its own ticker with the push's outcome, so
    the dedupe guard and the bell see them exactly as before; a failed push
    leaves `ok = 0` rows that never count as a delivery."""
    _mark_followup(db, held, "held")
    if not items and not faded:
        if quiet_ok and get_setting("alert_all_quiet", False):
            ok, err = push_quiet(checked)
            _append("All quiet — sent" if ok else f"All quiet — send failed: {err}")
        return 0, 0, True
    ctx = ctx or _summary_context(db)
    ok, err, title, body = push_summary(items, ctx, faded)
    for it in items:
        _log(db, ticker=it["ticker"], bucket=it["bucket"], action=it["action"],
             direction=it["direction"], kind=it["kind"], bar_date=it["bar_date"],
             price=it["price"], message=f"{title} — {format_item(it, ctx)}",
             ok=ok, error=err, provisional=it["provisional"])
        tag = " (provisional)" if it["provisional"] else ""
        _append(f"{it['ticker']}: {it['action']} @ {it['bar_date']} — "
                + (f"sent{tag}" if ok else f"send failed: {err}"))
    if ok:
        _mark_followup(db, [f["id"] for f in faded], "faded")
        return len(items), 0, True
    if not items:
        _append(f"Did-not-hold notice failed: {err}")
    return 0, max(1, len(items)), False


def run_checks(provisional=False, scheduled=False):
    """Evaluate every active watch and push any due signals, all in one
    message. Returns a summary dict. Safe to call concurrently — a second
    caller gets a 'busy' result.

    `provisional` (the before-close slot) also checks today's still-open bar —
    see _check_open_bar(). `scheduled` (a timed slot, not boot catch-up or
    Check now) lets a run with nothing to say send the optional "all quiet"."""
    if not _run_lock.acquire(blocking=False):
        return {"busy": True}
    _set(status="running", started_at=datetime.utcnow().isoformat() + "Z",
         finished_at=None, error=None)
    now_et = _now_et()
    if not cal.known_year(now_et.year):
        _append(f"No NYSE calendar for {now_et.year}: treating every weekday as a "
                "full session (extend market_calendar.py)")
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

            ctx = _summary_context(db)
            items, faded, held = [], [], []
            marks = {}          # ticker → bar the watermark moves to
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
                    got = _check_closed_bars(
                        db, ticker=ticker, bucket=bucket, kind=kind, bars=bars,
                        last_checked=last_checked, signal_params=signal_params,
                        max_age=max_age, directions=directions,
                        session_open=provisional and session_open, ctx=ctx)
                    items += got["items"]
                    faded += got["faded"]
                    held += got["held"]
                    marks[ticker] = latest_bar

                if provisional and session_open:
                    items += _check_open_bar(
                        db, ticker=ticker, bucket=bucket, kind=kind,
                        bars=open_bars, now_et=now_et,
                        signal_params=signal_params, directions=directions,
                        ctx=ctx)

            f, x, ok = _send_run(db, items, faded, held, checked=checked,
                                 quiet_ok=scheduled, ctx=ctx)
            fired += f
            failed += x
            # Advance a watermark unless that ticker's closed-bar action failed
            # to send: a failed push (ntfy down / topic not set) is retried on
            # the next run, and since only the latest hit in the window is ever
            # sent it won't pile up.
            unsent = set() if ok else {i["ticker"] for i in items
                                       if not i["provisional"]}
            for ticker, bar in marks.items():
                if ticker not in unsent:
                    _set_checked(db, ticker, bar)

        summary = {"checked": checked, "fired": fired, "failed": failed,
                   "at": now_et.isoformat()}
        _stamp_run(now_et)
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


def run_followup():
    """After the close on a before-close day: settle the provisional pushes.

    Only says something if one did NOT hold (one short message for all of
    them). Sends no new signal and moves no watermark: a signal that formed
    only at the close goes out with the next slot as a catch-up, tagged with
    its close, exactly as it would have without the follow-up."""
    if not _run_lock.acquire(blocking=False):
        return {"busy": True}
    now_et = _now_et()
    signal_params = get_setting("alert_signal", None)
    max_age = catchup_days()
    try:
        with get_db() as db:
            rows = db.execute(
                "SELECT DISTINCT a.ticker, w.kind FROM alert_log a "
                "JOIN alert_watch w ON w.ticker = a.ticker "
                "WHERE a.ok = 1 AND a.provisional = 1 AND a.followup IS NULL"
            ).fetchall()
            risk = _summary_context(db)["risk"]
            held, faded = [], []
            for r in rows:
                bars, _ = fetch_history(r["ticker"])
                bars = _completed_bars(bars, now_et) if bars else []
                if not bars:
                    continue
                series = evaluate(bars, kind=r["kind"], params=signal_params, risk=risk)
                h, f = _review_provisional(db, r["ticker"], series, max_age)
                held += h
                faded += f
            _send_run(db, [], faded, held, checked=len(rows), quiet_ok=False)
        _append(f"Follow-up: {len(held)} held, {len(faded)} did not hold")
        return {"held": len(held), "faded": len(faded)}
    except Exception as e:
        _append(f"Follow-up ERROR: {e}")
        return {"error": str(e)}
    finally:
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
        ctx = _summary_context(db)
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
               "signal": None, "action": None, "last_signal": None, "error": None,
               "label": ((ctx["research"].get(w["ticker"]) or {}).get("label")),
               "price_label": None, "note": None}
        bars = _completed_bars(bars, now_et) if bars else []
        if not bars:
            row["error"] = "price fetch failed" if not source else "no completed bars"
            out.append(row)
            continue

        series = evaluate(bars, kind=w["kind"], params=signal_params, risk=ctx["risk"])
        directions = ["BUY"] if w["bucket"] == "BUY" else ["BUY", "SELL"]
        latest = series[-1]
        mos = (ctx["research"].get(w["ticker"]) or {}).get("mos")
        row.update(bar_date=latest["date"], close=latest["close"],
                   rsi=latest["rsi"], k=latest["k"], d=latest["d"],
                   price_label=labels.price_label(latest["close"], mos))
        row["signal"] = next(
            (dd for dd in directions if latest["buy" if dd == "BUY" else "sell"]), None)
        if row["signal"]:
            row["action"], row["note"] = decide(
                row["signal"], w["ticker"], w["bucket"], latest["close"], ctx)

        last = _latest_signal(series, directions)
        if last:
            # Decided at its own close against today's position and labels —
            # what the next check would do with it.
            last["action"], last["note"] = decide(
                last["direction"], w["ticker"], w["bucket"], last["close"], ctx)
            key = (w["ticker"], last["date"], last["direction"])
            # How many business days behind the latest bar it is — the same
            # measure the catch-up window uses, so "stale" here means the next
            # check would skip it too.
            last["business_days_old"] = _business_days_between(
                last["date"], latest["date"])
            if key in delivered:
                last["delivery"] = "sent"
            elif last["note"]:
                last["delivery"] = "none"   # held back: nothing to send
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


def _daily_run(provisional=False):
    """The scheduled check: a full run when alerts are on (which refreshes the
    snapshot itself), otherwise just the snapshot so Signal now stays current."""
    if get_setting("alert_enabled", False):
        run_checks(provisional=provisional, scheduled=True)
        return
    try:
        refresh_snapshot()
    except Exception as e:
        _append(f"Signal-now snapshot failed: {e}")


def _run_slot(kind):
    if kind == "followup":
        if get_setting("alert_enabled", False):
            run_followup()
        return
    _daily_run(provisional=(kind == "provisional"))


# ─────────────────────────── scheduler thread ───────────────────────────

def local_zone():
    """The device's zone (HORIZON_TZ / TZ), shared with update_job."""
    from update_job import _zone
    return _zone()


def local_zone_name():
    from update_job import _zone_name
    return _zone_name(local_zone())


def schedule_config():
    """The §5 timing settings, cleaned. Before step 4 the slot was a raw ET
    time (`alert_check_time`); until `alert_when` is saved, one before 16:00
    reads as Before close and anything else as After close."""
    when = get_setting("alert_when", None)
    if not when:
        legacy = alert_schedule.parse_hhmm(get_setting("alert_check_time", "16:20"))
        when = "before" if (legacy.hour, legacy.minute) < (16, 0) else "after"
    return alert_schedule.clean({
        "when": when,
        "offset": get_setting("alert_offset_min", alert_schedule.DEFAULT_OFFSET),
        "up_by": get_setting("alert_up_by", alert_schedule.DEFAULT_UP_BY),
    })


def next_check(now_et=None, cfg=None):
    """The next scheduled check (not the follow-up) as (aware ET datetime,
    'before' | 'after'), on NYSE trading days only, or (None, None)."""
    now_et = now_et or datetime.now(ET)
    slot = alert_schedule.next_slot(now_et, cfg or schedule_config(), local_zone(),
                                    include_followup=False)
    if not slot:
        return None, None
    return slot[0], alert_schedule.mode_of(slot[1])


def next_check_at(now_et=None):
    """When the daily check next runs, as an aware ET datetime."""
    return next_check(now_et)[0]


LAST_RUN_KEY = "alert_last_run_at"


def _stamp_run(now_et):
    set_setting(LAST_RUN_KEY, now_et.isoformat(timespec="seconds"))


def missed_slot(now_et=None):
    """The slot a boot catch-up should make up for, or None.

    Only a slot that passed with no check run since it counts. Any restart
    (the 2am auto-update, a Windows reboot, a power cut) used to fire a full
    check at boot, which pushed at odd hours and then left the real slot with
    nothing new to say. With no stamp yet (first boot on this code) it stamps
    a baseline instead of firing."""
    now_et = now_et or datetime.now(ET)
    last = get_setting(LAST_RUN_KEY, None)
    if not last:
        _stamp_run(now_et)
        return None
    try:
        last_dt = datetime.fromisoformat(last)
    except (TypeError, ValueError):
        last_dt = None
    prev = alert_schedule.prev_slot(now_et, schedule_config(), local_zone())
    if not prev:
        return None
    if last_dt is not None and last_dt.tzinfo is None:
        last_dt = last_dt.replace(tzinfo=ET)
    return prev if (last_dt is None or last_dt < prev[0]) else None


def _loop():
    # On boot: catch up only if a scheduled check was missed while the box
    # was off (see missed_slot); a restart between slots sends nothing.
    if get_setting("alert_enabled", False):
        missed = missed_slot()
        if missed:
            at = missed[0].astimezone(local_zone())
            _append(f"Boot catch-up run (missed the {at:%a %d %b %H:%M} check)")
            run_checks()
        else:
            _append("Boot: no check missed")
    else:
        age = _snapshot_age_hours()
        if age is None or age > 20:
            _daily_run()
    while not _stop.is_set():
        now = datetime.now(ET)
        slot = alert_schedule.next_slot(now, schedule_config(), local_zone())
        if not slot:
            if _stop.wait(3600):
                break
            continue
        at, kind = slot
        delay = max(1.0, (at - now).total_seconds())
        # Wake at least hourly so a mid-day settings change (timing / enable)
        # is picked up without waiting a full day.
        if _stop.wait(min(delay, 3600)):
            break
        if delay <= 3600:
            _run_slot(kind)


def start_scheduler():
    """Start the background timer thread (idempotent)."""
    global _timer_thread
    if _timer_thread and _timer_thread.is_alive():
        return
    _stop.clear()
    _timer_thread = threading.Thread(target=_loop, daemon=True)
    _timer_thread.start()
