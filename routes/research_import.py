"""Research → Import (spec §1, §8, step 8) and the weekly Prefill schedule.

  POST /preview          multipart `files` (Terry PDFs) → the plan per ticker
                         (terry_import.plan); nothing is written
  POST /apply            {"tickers": [{ticker, status, as_of, name}], "as_of"}
                         → starts prefill_job on the new / refresh ones
  GET  /status           the running job's progress and log
  GET  /pending          research rows waiting for Confirm
  POST /confirm          {"ids": [...]} → confirmed = 1
  GET  /info             Home's freshness row: last import, pending count, schedule
  GET/PUT /schedule      weekly Prefill on/off, day, time (US/Eastern)
  POST /run              run the weekly Prefill now
"""
import os
import tempfile

from flask import Blueprint, jsonify, request

from db import get_db, get_setting, set_setting
import prefill_job
import terry_import

bp = Blueprint("research_import", __name__)

MAX_FILES = 20


def _pdf_text(data):
    import backtest
    fd, path = tempfile.mkstemp(suffix=".pdf")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        return backtest.pdf_text(path)
    finally:
        os.unlink(path)


def _latest_research(db):
    out = {}
    for r in db.execute(
        "SELECT UPPER(TRIM(ticker)) AS t, decision, COALESCE(confirmed, 1) AS confirmed, "
        "COALESCE(date_researched, substr(updated_at, 1, 10)) AS d FROM researched_stocks "
        "WHERE ticker IS NOT NULL ORDER BY d, updated_at, id"
    ):
        out[r["t"]] = {"decision": r["decision"], "confirmed": r["confirmed"],
                       "date_researched": r["d"]}
    return out


def _pending(db):
    rows = db.execute(
        "SELECT r.id, r.ticker, r.company_name, r.decision, r.fundamentals_score, "
        "r.date_researched, r.terry_status, r.terry_as_of, r.prefilled_at, "
        "v.valuation_mos, v.current_price FROM researched_stocks r "
        "LEFT JOIN valuations v ON v.id = r.latest_valuation_id "
        "WHERE COALESCE(r.confirmed, 1) = 0 ORDER BY r.decision, r.ticker").fetchall()
    return [dict(r) for r in rows]


@bp.route("/preview", methods=["POST"])
def preview():
    files = request.files.getlist("files")
    if not files:
        return jsonify({"success": False, "error": "choose one or more PDFs"}), 400
    if len(files) > MAX_FILES:
        return jsonify({"success": False, "error": f"at most {MAX_FILES} files at once"}), 400
    parsed = []
    for f in files:
        name = os.path.basename(f.filename or "file.pdf")
        try:
            text = _pdf_text(f.read())
        except Exception as e:
            parsed.append({"name": name, "kind": "other", "as_of": None, "rows": [],
                           "note": f"could not read: {e}"})
            continue
        parsed.append(terry_import.parse_file(name, text))
    with get_db() as db:
        entries = terry_import.plan(terry_import.merge(parsed), _latest_research(db))
    return jsonify({"success": True, "data": {
        "files": [{**{k: v for k, v in f.items() if k != "rows"}, "rows": len(f["rows"])}
                  for f in parsed],
        "tickers": entries,
        "as_of": terry_import.latest_as_of(parsed),
        "counts": {a: sum(1 for e in entries if e["action"] == a)
                   for a in ("new", "refresh", "keep", "skip")},
    }})


@bp.route("/apply", methods=["POST"])
def apply():
    p = request.get_json(force=True) or {}
    todo = [{"ticker": terry_import.symbol(t.get("ticker")), "status": t.get("status"),
             "as_of": t.get("as_of") or p.get("as_of"), "name": t.get("name")}
            for t in (p.get("tickers") or []) if t.get("ticker")]
    if not todo:
        return jsonify({"success": False, "error": "nothing to Prefill"}), 400
    if not prefill_job.start(todo, reason="import"):
        return jsonify({"success": False, "error": "a Prefill run is already going"}), 409
    set_setting("terry_last_import", {"as_of": p.get("as_of"), "tickers": len(todo),
                                      "files": p.get("files") or []})
    return jsonify({"success": True, "data": prefill_job.get_state()})


@bp.route("/status", methods=["GET"])
def status():
    return jsonify({"success": True, "data": prefill_job.get_state()})


@bp.route("/pending", methods=["GET"])
def pending():
    with get_db() as db:
        return jsonify({"success": True, "data": _pending(db)})


@bp.route("/confirm", methods=["POST"])
def confirm():
    ids = [int(i) for i in ((request.get_json(force=True) or {}).get("ids") or [])
           if str(i).isdigit()]
    if not ids:
        return jsonify({"success": False, "error": "ids required"}), 400
    with get_db() as db:
        db.execute(f"UPDATE researched_stocks SET confirmed = 1 "
                   f"WHERE id IN ({', '.join('?' * len(ids))})", ids)
        left = _pending(db)
    return jsonify({"success": True, "data": left})


@bp.route("/info", methods=["GET"])
def info():
    with get_db() as db:
        n = db.execute("SELECT COUNT(*) FROM researched_stocks "
                       "WHERE COALESCE(confirmed, 1) = 0").fetchone()[0]
    return jsonify({"success": True, "data": {
        "last_import": get_setting("terry_last_import", None),
        "pending": n,
        "schedule": prefill_job.schedule_info(),
    }})


@bp.route("/schedule", methods=["GET"])
def get_schedule():
    return jsonify({"success": True, "data": prefill_job.schedule_info()})


@bp.route("/schedule", methods=["PUT"])
def put_schedule():
    p = request.get_json(force=True) or {}
    if "enabled" in p:
        set_setting("prefill_auto_enabled", bool(p["enabled"]))
    if "day" in p:
        try:
            day = int(p["day"])
            assert 0 <= day <= 6
        except (TypeError, ValueError, AssertionError):
            return jsonify({"success": False, "error": "day must be 0 (Mon) - 6 (Sun)"}), 400
        set_setting(prefill_job._DAY_KEY, day)
    if "time" in p:
        t = (p.get("time") or "").strip()
        try:
            hh, mm = (int(x) for x in t.split(":"))
            assert 0 <= hh <= 23 and 0 <= mm <= 59
        except (ValueError, AttributeError, AssertionError):
            return jsonify({"success": False, "error": "time must be HH:MM"}), 400
        set_setting(prefill_job._TIME_KEY, f"{hh:02d}:{mm:02d}")
    return jsonify({"success": True, "data": prefill_job.schedule_info()})


@bp.route("/run", methods=["POST"])
def run_now():
    targets = prefill_job.weekly_targets()
    if not targets:
        return jsonify({"success": False, "error": "no holdings or Candidates to Prefill"}), 400
    if not prefill_job.start(targets, reason="manual"):
        return jsonify({"success": False, "error": "a Prefill run is already going"}), 409
    return jsonify({"success": True, "data": prefill_job.get_state()})
