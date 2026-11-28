"""Alerts API — Buy / Held watch lists, settings, log, and runs.

Buckets (both derived automatically — see watch_sync.py):
  BUY  — fresh TRADE/INVEST research; watched for BUY signals only.
  HELD — open trades; watched for BUY (add) and SELL (exit) signals.
Directions watched are derived from the bucket; there is no free-form direction.
"""
import threading

from flask import Blueprint, request, jsonify

from db import get_db, get_setting, set_setting
from signals import DEFAULTS as SIGNAL_DEFAULTS, PARAM_BOUNDS
import alert_job
import alert_schedule
import watch_sync
import notify

bp = Blueprint("alerts", __name__)

_ALERT_SETTINGS = ("ntfy_server", "ntfy_topic", "ntfy_click_url", "alert_enabled",
                   "alert_all_quiet", "alert_research_max_months",
                   "alert_catchup_days")
# Spec §5 timing: stored cleaned by alert_schedule.clean().
_TIMING_KEYS = {"alert_when": "when", "alert_offset_min": "offset",
                "alert_up_by": "up_by"}


def _clean_signal(raw):
    """Coerce + clamp incoming signal params to valid values, filling from
    DEFAULTS. Unknown keys are dropped; out-of-range values are clamped."""
    out = dict(SIGNAL_DEFAULTS)
    if not isinstance(raw, dict):
        return out
    for key, default in SIGNAL_DEFAULTS.items():
        if key not in raw or raw[key] is None:
            continue
        val = raw[key]
        if isinstance(default, bool):
            out[key] = bool(val)
        else:
            try:
                val = int(val)
            except (TypeError, ValueError):
                continue
            lo, hi = PARAM_BOUNDS.get(key, (None, None))
            if lo is not None:
                val = max(lo, min(hi, val))
            out[key] = val
    return out


# ─────────────────────────── watch lists ───────────────────────────
# The lists are derived, not edited: open trades → Held, fresh TRADE/INVEST
# research → Buy. See watch_sync.py.

@bp.route("/watches", methods=["GET"])
def list_watches():
    info = watch_sync.sync()
    with get_db() as db:
        rows = db.execute(
            "SELECT id, ticker, bucket, kind, active, created_at, last_checked_bar "
            "FROM alert_watch WHERE active = 1 ORDER BY ticker"
        ).fetchall()
    watches = [dict(r) for r in rows]
    for w in watches:
        w["date_researched"] = info["research_dates"].get(w["ticker"])
    return jsonify({"success": True, "data": {
        "buy": [w for w in watches if w["bucket"] == "BUY"],
        "held": [w for w in watches if w["bucket"] == "HELD"],
        "stale": info["stale"],
        "max_months": info["max_months"],
    }})


# ─────────────────────────── settings ───────────────────────────

def _timing(cfg=None):
    """The timing settings plus the next check they produce, in ET (the
    browser shows it in the device zone, named by `local_tz`)."""
    cfg = cfg or alert_job.schedule_config()
    at, mode = alert_job.next_check(cfg=cfg)
    return {
        "alert_when": cfg["when"],
        "alert_offset_min": cfg["offset"],
        "alert_up_by": cfg["up_by"],
        "next_check_at": at.isoformat() if at else None,
        "next_check_mode": mode,
        "local_tz": alert_job.local_zone_name(),
    }


@bp.route("/settings", methods=["GET"])
def get_settings():
    return jsonify({"success": True, "data": {
        "ntfy_server": get_setting("ntfy_server", "https://ntfy.sh"),
        "ntfy_topic": get_setting("ntfy_topic", ""),
        "ntfy_click_url": get_setting("ntfy_click_url", ""),
        "alert_enabled": get_setting("alert_enabled", False),
        "alert_all_quiet": bool(get_setting("alert_all_quiet", False)),
        **_timing(),
        "alert_research_max_months": watch_sync.max_research_months(),
        "alert_catchup_days": alert_job.catchup_days(),
        "signal": _clean_signal(get_setting("alert_signal", None)),
        "signal_defaults": dict(SIGNAL_DEFAULTS),
    }})


@bp.route("/settings", methods=["PUT"])
def put_settings():
    body = request.get_json(silent=True) or {}
    for key in _ALERT_SETTINGS:
        if key in body:
            val = body[key]
            if key in ("alert_enabled", "alert_all_quiet"):
                val = bool(val)
            elif key in ("ntfy_topic", "ntfy_click_url"):
                val = (val or "").strip()
            elif key == "alert_research_max_months":
                try:
                    val = max(0, min(120, int(val)))
                except (TypeError, ValueError):
                    continue
            elif key == "alert_catchup_days":
                # Business days. 0 = only the most recent completed bar; 10 (two
                # weeks of sessions) is already well past acting on a signal.
                try:
                    val = max(0, min(10, int(val)))
                except (TypeError, ValueError):
                    continue
            set_setting(key, val)
    if any(k in body for k in _TIMING_KEYS):
        cfg = alert_job.schedule_config()
        cfg.update({short: body[k] for k, short in _TIMING_KEYS.items() if k in body})
        cfg = alert_schedule.clean(cfg)
        for k, short in _TIMING_KEYS.items():
            set_setting(k, cfg[short])
    if "signal" in body:
        set_setting("alert_signal", _clean_signal(body["signal"]))
    return jsonify({"success": True})


@bp.route("/timing-preview", methods=["GET"])
def timing_preview():
    """Next check for unsaved timing values, so Settings can show
    "Next alert: Mon 7:45 am Sydney (before close)" as you change them."""
    cfg = alert_job.schedule_config()
    for k, short in _TIMING_KEYS.items():
        if request.args.get(k) not in (None, ""):
            cfg[short] = request.args.get(k)
    return jsonify({"success": True, "data": _timing(alert_schedule.clean(cfg))})


# ─────────────────────────── log + runs ───────────────────────────

@bp.route("/log", methods=["GET"])
def get_log():
    limit = int(request.args.get("limit", 50))
    with get_db() as db:
        rows = db.execute(
            "SELECT id, ticker, bucket, action, signal_dir, kind, bar_date, price, "
            "message, sent_at, ok, error, provisional FROM alert_log "
            "ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return jsonify({"success": True, "data": [dict(r) for r in rows]})


@bp.route("/log/<int:log_id>", methods=["DELETE"])
def delete_log_entry(log_id):
    with get_db() as db:
        db.execute("DELETE FROM alert_log WHERE id = ?", (log_id,))
    return jsonify({"success": True})


@bp.route("/log", methods=["DELETE"])
def clear_log():
    """Clear the alert history. Safe: dedupe uses each watch's last_checked_bar
    watermark, not this log, so clearing never causes signals to re-fire."""
    with get_db() as db:
        db.execute("DELETE FROM alert_log")
    return jsonify({"success": True})


@bp.route("/check-now", methods=["POST"])
def check_now():
    if alert_job.is_running():
        return jsonify({"success": False, "error": "a check is already running"}), 409
    threading.Thread(target=alert_job.run_checks, daemon=True).start()
    return jsonify({"success": True})


@bp.route("/now", methods=["GET"])
def signal_now():
    """Current signal state for every active watch, ignoring dedupe. Sends
    nothing and moves no watermark, but does replace the stored snapshot.
    Network-bound, so the UI calls it on an explicit Refresh, not on mount."""
    return jsonify({"success": True, "data": alert_job.refresh_snapshot()})


@bp.route("/snapshot", methods=["GET"])
def signal_snapshot():
    """The Signal-now result kept by the last daily check (or Refresh) —
    {at, rows}, or null if none yet. Local read, so the tab loads it on mount."""
    return jsonify({"success": True, "data": alert_job.get_snapshot()})


@bp.route("/status", methods=["GET"])
def status():
    return jsonify({"success": True, "data": alert_job.get_state()})


@bp.route("/test", methods=["POST"])
def test_push():
    ok, err = notify.send_test()
    if not ok:
        return jsonify({"success": False, "error": err}), 400
    return jsonify({"success": True})
