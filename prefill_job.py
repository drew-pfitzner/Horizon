"""Research automation (spec §8, step 8): Prefill run by a job, not a click.

Two ways in, one writer (`prefill_one`):

  * **Terry import** (`start(entries, reason="import")`): the new tickers and
    the Written-off ones reappearing in Terry's PDFs (terry_import.plan).
  * **Weekly re-run** (`weekly_targets()`): every open holding plus every
    confirmed Candidate. Written-off stocks are not re-run (§1); they come
    back through an import or a hand Prefill.

What `prefill_one` writes, per ticker:
  * the latest research row is updated in place (a new row if there's none):
    the 10 fundamentals + Price < MOS, the score, the Quality label, and
    `date_researched` = today, so `alert_research_max_months` never ages a
    live Candidate out. Technicals, notes and the other checks are left alone,
    as the Prefill button leaves them.
  * a new valuation from the Prefill inputs (the equity-multiple maths in
    routes/valuation.calculate), linked as `latest_valuation_id`, so Value /
    Swing has a MOS to read.
  * `confirmed = 0` when the row is new or its label changed: it waits for
    Confirm, and until then watch_sync and the decision layer ignore it. A
    re-run that lands on the same label stays confirmed.
  * a failed Prefill (network, ticker not in SEC's index, IFRS filer) writes
    nothing; the row keeps its old date and the job log says why.

Runs on the sm_job pattern: worker thread, single-flight lock, ring-buffer
log, `is_running()` for update_job's never-restart-over-a-job check. The
scheduler is the fifth thread (app.py, behind the WERKZEUG_RUN_MAIN guard):
weekly at `prefill_local_day` / `prefill_local_time`, device-local (default Saturday 09:00,
after the week's last close), hourly wake, boot catch-up. On by default; the
first boot stamps a baseline rather than firing at once.
"""
import threading
import time
from collections import deque
from datetime import date, datetime, timedelta, timezone

from db import get_db, get_setting, set_setting
import labels

PAUSE = 0.5                 # between tickers, to stay polite to SEC/Yahoo
_MAX_LOG_LINES = 300
DEFAULT_DAY = 5             # Saturday
DEFAULT_TIME = "09:00"      # device-local: after Friday's US close all year in Sydney
# Device-local keys. The old prefill_day/prefill_time were US/Eastern and are
# ignored, the same move update_job made with auto_update_local_time.
_DAY_KEY, _TIME_KEY = "prefill_local_day", "prefill_local_time"
_WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

PREFILL_FLAGS = labels.FUND_FIELDS + ("price_below_mos",)

_lock = threading.Lock()
_state_lock = threading.Lock()
_state = {"status": "idle", "reason": None, "started_at": None, "finished_at": None,
          "total": 0, "done": 0, "results": [], "output": deque(maxlen=_MAX_LOG_LINES),
          "error": None}
_sched_thread = None
_stop = threading.Event()


def _engine_prefill(ticker):
    import research_cli as engine
    return engine.to_horizon_prefill(engine.analyze(ticker))


# Tests swap this for a stub; nothing else should.
fetch = _engine_prefill


# ─────────────────────────── state ───────────────────────────

def get_state():
    with _state_lock:
        s = dict(_state)
        s["output"] = list(_state["output"])
        s["results"] = list(_state["results"])
        return s


def _append(line):
    with _state_lock:
        _state["output"].append(str(line))


def _set(**kw):
    with _state_lock:
        _state.update(kw)


def is_running():
    return _lock.locked()


# ─────────────────────────── the writer ───────────────────────────

def _valuation_inputs(v):
    """Prefill's valuation block as routes/valuation.calculate wants it
    (payout as a decimal; the form divides by 100 the same way)."""
    out = dict(v or {})
    for i in range(1, 6):
        if out.get(f"payout{i}") is not None:
            out[f"payout{i}"] = out[f"payout{i}"] / 100.0
    return out


def _save_valuation(db, ticker, company, inputs, today, now):
    from routes.valuation import calculate
    result, err = calculate(inputs)
    if err:
        return None
    cols = ["ticker", "company_name", "valuation_date", "current_price",
            *(f"roe{i}" for i in range(1, 6)), *(f"payout{i}" for i in range(1, 6)),
            "required_return", "total_equity_m", "shares_outstanding_m", *result.keys(),
            "created_at"]
    vals = [ticker, company or "", today, inputs.get("current_price"),
            *(inputs.get(f"roe{i}") for i in range(1, 6)),
            *(inputs.get(f"payout{i}") for i in range(1, 6)),
            inputs.get("required_return") or 10.0, inputs.get("total_equity_m"),
            inputs.get("shares_outstanding_m"), *result.values(), now]
    cur = db.execute(f"INSERT INTO valuations ({', '.join(cols)}) "
                     f"VALUES ({', '.join('?' * len(cols))})", vals)
    return cur.lastrowid


def prefill_one(ticker, terry=None, today=None):
    """Prefill one ticker into its latest research row. `terry` = {"status",
    "as_of", "name"} from an import. Returns a result dict for the job log."""
    ticker = (ticker or "").strip().upper()
    today = today or date.today().isoformat()
    try:
        data = fetch(ticker)
    except Exception as e:  # network / parse failure: leave the row as it was
        return {"ticker": ticker, "ok": False, "error": f"prefill failed: {e}"}
    if not data or data.get("error"):
        return {"ticker": ticker, "ok": False, "error": (data or {}).get("error") or "no data"}

    flags = {f: 1 if (data.get("flags") or {}).get(f) else 0 for f in PREFILL_FLAGS}
    score = labels.fundamentals_score(flags)
    label = labels.quality_label(score, veto=data.get("veto"), financial=data.get("financial"))
    company = data.get("company_name") or (terry or {}).get("name") or ""
    now = datetime.now().isoformat(timespec="seconds")

    with get_db() as db:
        row = db.execute(
            "SELECT id, decision, confirmed, company_name FROM researched_stocks "
            "WHERE UPPER(ticker) = ? ORDER BY COALESCE(date_researched, substr(updated_at, 1, 10)) "
            "DESC, updated_at DESC, id DESC LIMIT 1", (ticker,)).fetchone()
        previous = labels.normalise(row["decision"]) if row else None
        changed = previous != label
        confirmed = 0 if (row is None or changed) else (row["confirmed"] if row["confirmed"] is not None else 1)

        vid = None
        if data.get("has_valuation") and data.get("valuation"):
            vid = _save_valuation(db, ticker, company, _valuation_inputs(data["valuation"]), today, now)

        sets = {**flags, "fundamentals_score": score, "decision": label,
                "date_researched": today, "confirmed": confirmed, "prefilled_at": now,
                "updated_at": now}
        if terry:
            sets["terry_status"] = terry.get("status")
            sets["terry_as_of"] = terry.get("as_of")
        if vid:
            sets["latest_valuation_id"] = vid
        if row is None:
            sets.update(ticker=ticker, company_name=company, notes="", created_at=now)
            db.execute(f"INSERT INTO researched_stocks ({', '.join(sets)}) "
                       f"VALUES ({', '.join('?' * len(sets))})", list(sets.values()))
        else:
            if not row["company_name"]:
                sets["company_name"] = company
            db.execute(f"UPDATE researched_stocks SET {', '.join(f'{k} = ?' for k in sets)} "
                       "WHERE id = ?", [*sets.values(), row["id"]])
    return {"ticker": ticker, "ok": True, "label": label, "previous": previous,
            "changed": changed, "score": score, "waiting": not confirmed,
            "veto": data.get("veto_reason") if data.get("veto") else
                    ("financial sector" if data.get("financial") else None)}


# ─────────────────────────── targets ───────────────────────────

def weekly_targets():
    """Open holdings plus confirmed Candidates (latest row per ticker)."""
    with get_db() as db:
        held = {r["t"] for r in db.execute(
            "SELECT DISTINCT UPPER(TRIM(ticker)) AS t FROM trades "
            "WHERE exit_date IS NULL AND ticker IS NOT NULL")}
        latest = {}
        for r in db.execute(
            "SELECT UPPER(TRIM(ticker)) AS t, decision, COALESCE(confirmed, 1) AS c "
            "FROM researched_stocks WHERE ticker IS NOT NULL "
            "ORDER BY COALESCE(date_researched, substr(updated_at, 1, 10)), updated_at, id"):
            latest[r["t"]] = (r["decision"], r["c"])
    cands = {t for t, (d, c) in latest.items() if c and labels.is_candidate(d)}
    return sorted(t for t in held | cands if t)


# ─────────────────────────── the run ───────────────────────────

def run(entries, reason="manual"):
    """Prefill each entry ({"ticker", "status"?, "as_of"?, "name"?} or a bare
    ticker string). Returns the results, or {"busy": True}."""
    if not _lock.acquire(blocking=False):
        return {"busy": True}
    entries = [e if isinstance(e, dict) else {"ticker": e} for e in entries]
    _set(status="running", reason=reason, started_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
         finished_at=None, total=len(entries), done=0, results=[], error=None)
    with _state_lock:
        _state["output"].clear()
    _append(f"Prefill ({reason}): {len(entries)} ticker(s)")
    results = []
    try:
        for i, e in enumerate(entries):
            if i:
                time.sleep(PAUSE)
            terry = e if reason == "import" else None
            r = prefill_one(e["ticker"], terry=terry)
            results.append(r)
            if r["ok"]:
                move = (f"{labels.normalise(r['previous']) if r['previous'] else 'new'} → {r['label']}"
                        if r["changed"] else f"still {r['label']}")
                _append(f"{r['ticker']}: {r['score']}/10, {move}"
                        f"{' · waiting for Confirm' if r['waiting'] else ''}")
            else:
                _append(f"{r['ticker']}: not updated — {r['error']}")
            with _state_lock:
                _state["done"] = i + 1
                _state["results"] = list(results)
        _set(status="done")
        stamp = _now().isoformat(timespec="seconds")
        set_setting("prefill_last_run", {"at": stamp, "reason": reason,
                                         "ok": sum(1 for r in results if r["ok"]),
                                         "failed": sum(1 for r in results if not r["ok"])})
        return results
    except Exception as ex:
        _append(f"ERROR: {ex}")
        _set(status="error", error=str(ex))
        return results
    finally:
        _set(finished_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        _lock.release()


def start(entries, reason="manual"):
    """Run in a thread. False if a run is already going."""
    if is_running():
        return False
    threading.Thread(target=run, args=(list(entries), reason), daemon=True).start()
    return True


# ─────────────────────────── weekly scheduler ───────────────────────────

def _now():
    from update_job import _zone
    return datetime.now(_zone())


def _zone_name():
    from update_job import _zone, _zone_name as name
    return name(_zone())


def enabled():
    return bool(get_setting("prefill_auto_enabled", True))


def _slot():
    try:
        day = int(get_setting(_DAY_KEY, DEFAULT_DAY)) % 7
    except (TypeError, ValueError):
        day = DEFAULT_DAY
    hhmm = get_setting(_TIME_KEY, DEFAULT_TIME) or DEFAULT_TIME
    try:
        hh, mm = (int(x) for x in hhmm.split(":"))
    except (ValueError, AttributeError):
        hh, mm = 9, 0
    return day, hh, mm


def _next_run_delay(now):
    day, hh, mm = _slot()
    target = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    target += timedelta(days=(day - now.weekday()) % 7)
    if target <= now:
        target += timedelta(days=7)
    return max(1.0, (target - now).total_seconds())


def _due(now):
    """This week's slot has passed and the scheduler hasn't run since. With no
    stamp at all (first boot) it isn't due: the stamp is set as a baseline."""
    last = get_setting("prefill_last_auto_run", "") or ""
    if not last:
        set_setting("prefill_last_auto_run", now.isoformat(timespec="seconds"))
        return False
    try:
        last_dt = datetime.fromisoformat(last)
    except ValueError:
        return True
    if last_dt.tzinfo is None:
        last_dt = last_dt.replace(tzinfo=now.tzinfo)
    prev_slot = now + timedelta(seconds=_next_run_delay(now)) - timedelta(days=7)
    return last_dt < prev_slot


def run_scheduled():
    """The weekly run, in a thread. False if something's already running."""
    if is_running():
        _append("weekly Prefill skipped: a Prefill run is already going")
        return False
    set_setting("prefill_last_auto_run", _now().isoformat(timespec="seconds"))
    return start(weekly_targets(), reason="weekly")


def _loop():
    if enabled() and _due(_now()):
        _append("Weekly Prefill: catching up a missed run")
        run_scheduled()
    while not _stop.is_set():
        delay = _next_run_delay(_now())
        if _stop.wait(min(delay, 3600)):
            break
        if delay <= 3600 and enabled():
            run_scheduled()


def start_scheduler():
    global _sched_thread
    if _sched_thread and _sched_thread.is_alive():
        return
    _stop.clear()
    _sched_thread = threading.Thread(target=_loop, daemon=True)
    _sched_thread.start()


def schedule_info():
    now = _now()
    day, hh, mm = _slot()
    return {
        "enabled": enabled(),
        "day": day, "day_name": _WEEKDAYS[day],
        "time": f"{hh:02d}:{mm:02d}", "timezone": _zone_name(),
        "next_run": (now + timedelta(seconds=_next_run_delay(now))).isoformat(timespec="seconds"),
        "last_auto_run": get_setting("prefill_last_auto_run", None),
        "last_run": get_setting("prefill_last_run", None),
        "running": is_running(),
    }
