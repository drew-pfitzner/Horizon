"""ntfy push transport for alerts.

The server POSTs outbound to an ntfy topic; the phone subscribes to it. Nothing
about the Horizon box is exposed publicly. Server + topic come from settings
(`ntfy_server`, `ntfy_topic`) so you can start on ntfy.sh with a long random
topic and later self-host with no code change.

One push per run (spec §5): every action a check finds goes into a single
message, e.g. `BUY MNST A$163 · ADD NFLX lot 3 (A$163, 2.0% room) · SELL DECK
2 lots +6.1%`. Tapping it opens Horizon's Alerts tab via ntfy's Click header,
built from the `ntfy_click_url` setting (the box's Tailscale address).

Titles are kept ASCII because ntfy carries them in an HTTP header, which urllib
encodes as latin-1.
"""
from datetime import datetime
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError

from db import get_setting


def action_for(bucket, signal_dir):
    """Map (bucket, raw signal direction) to the user-facing action word."""
    if bucket == "HELD" and signal_dir == "BUY":
        return "ADD"
    return signal_dir  # BUY (buy list) or SELL


def _ascii_header(s):
    """Make a header value safe for latin-1 transport (drop non-latin-1)."""
    return s.encode("ascii", "replace").decode("ascii")


def _endpoint():
    server = (get_setting("ntfy_server", "https://ntfy.sh") or "").rstrip("/")
    topic = (get_setting("ntfy_topic", "") or "").strip()
    if not server or not topic:
        return None
    return f"{server}/{topic}"


def click_url():
    """Where tapping a push goes: the Alerts tab at `ntfy_click_url`, or None.

    The router is hash-based, so the tab is `<base>/#/alerts`. A value that
    already names a route (has a '#') is used as it is."""
    base = (get_setting("ntfy_click_url", "") or "").strip()
    if not base:
        return None
    if "://" not in base:
        base = "http://" + base
    if "#" in base:
        return base
    return base.rstrip("/") + "/#/alerts"


def push(title, body, priority=None, tags=None):
    """POST a message to the configured ntfy topic.

    Returns (ok, error). ok is False with a reason if the topic isn't configured
    or the POST fails — the caller records that in alert_log.
    """
    url = _endpoint()
    if not url:
        return False, "ntfy topic not configured"
    headers = {"Title": _ascii_header(title), "Content-Type": "text/plain; charset=utf-8"}
    if priority:
        headers["Priority"] = str(priority)
    if tags:
        headers["Tags"] = ",".join(tags)
    click = click_url()
    if click:
        headers["Click"] = _ascii_header(click)
    try:
        req = Request(url, data=body.encode("utf-8"), headers=headers, method="POST")
        with urlopen(req, timeout=15) as resp:
            resp.read()
        return True, None
    except Exception as e:  # never let a single bad push abort the whole run
        return False, str(e)


def bar_label(bar_date):
    """'Thu 18 Sep' — enough to see which close a signal came from."""
    try:
        return datetime.strptime(bar_date, "%Y-%m-%d").strftime("%a %d %b")
    except (TypeError, ValueError):
        return None


def money(value, ccy):
    """'A$163' — whole units, since a lot size is a target, not an order."""
    if value is None:
        return None
    sym = {"AUD": "A$", "USD": "US$"}.get((ccy or "").upper(), f"{ccy} ")
    return f"{sym}{value:,.0f}"


def format_item(item, ctx=None):
    """One action as it reads in the summary push.

    `item`: {action, ticker, price, from_bar, provisional}. `ctx` (all keys
    optional): lot_base, lot_pct, cap_pct, ccy, and `positions` — ticker →
    {pct, avg_entry}, the open position's cost as % of portfolio and its
    weighted entry price. Whatever is missing is simply left out."""
    ctx = ctx or {}
    action, ticker = item["action"], item["ticker"]
    lot = money(ctx.get("lot_base"), ctx.get("ccy"))
    pos = (ctx.get("positions") or {}).get(ticker) or {}
    lot_pct = ctx.get("lot_pct")
    pct = pos.get("pct")
    held_lots = max(1, round(pct / lot_pct)) if pct and lot_pct else None

    text = f"{action} {ticker}"
    if action == "BUY":
        if lot:
            text += f" {lot}"
    elif action == "ADD":
        detail = [lot] if lot else []
        if pct is not None and lot_pct:
            room = (ctx.get("cap_pct") or 5.0) - pct - lot_pct
            detail.append(f"{room:.1f}% room")
        if held_lots:
            text += f" lot {held_lots + 1}"
        if detail:
            text += f" ({', '.join(detail)})"
    elif action in ("SELL", "EXIT"):
        if held_lots:
            text += f" {held_lots} lot{'' if held_lots == 1 else 's'}"
        entry, price = pos.get("avg_entry"), item.get("price")
        if entry and price:
            text += f" {(price / entry - 1) * 100:+.1f}%"
    label = bar_label(item.get("from_bar")) if item.get("from_bar") else None
    if label:
        text += f" (from {label} close)"
    if item.get("provisional"):
        text += " (provisional)"
    return text


def summary_body(items, ctx=None, faded=()):
    """The whole run as one line, plus a note on any provisional pushes that
    did not hold and a reminder that provisional ones can still fade."""
    parts = [format_item(i, ctx) for i in items]
    parts += [f"{f['action']} {f['ticker']} did not hold at the close" for f in faded]
    body = " · ".join(parts)
    if any(i.get("provisional") for i in items):
        body += "\nProvisional: before the close, at the live price. It can still fade."
    return body


def summary_title(items, faded=()):
    n = len(items)
    if not n and faded:
        return "Horizon: did not hold"
    title = f"Horizon: {n} action{'' if n == 1 else 's'}"
    if any(i.get("provisional") for i in items):
        title += " (before close)"
    return title


def push_summary(items, ctx=None, faded=()):
    """Send one message for the run. Returns (ok, error, title, body)."""
    title = summary_title(items, faded)
    body = summary_body(items, ctx, faded)
    urgent = any(i["action"] in ("SELL", "EXIT") for i in items)
    tags = ["chart_with_downwards_trend"] if urgent else ["chart_with_upwards_trend"]
    if not items:
        tags = ["warning"]
    ok, err = push(title, body, priority=(4 if urgent else 3), tags=tags)
    return ok, err, title, body


def push_quiet(checked):
    """The optional 'all quiet' message for a run that found nothing."""
    return push("Horizon: all quiet",
                f"No actions today · {checked} watched", tags=["zzz"])


def send_test():
    """Send a test push so the user can confirm their phone is wired up."""
    return push("Horizon test", "Alerts are configured correctly.", tags=["white_check_mark"])
