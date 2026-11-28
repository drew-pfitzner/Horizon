"""Terry PDF import (spec §1, §8, step 8). Pure parsing and planning, no
Flask, no network: routes/research_import.py feeds it uploaded PDFs and hands
the plan to prefill_job.

Files it reads (the ones with a text layer):
  * Weekly Summary   `YYYYMMDD_Weekly_Summary.pdf`. One row per stock:
                     `Watch (Trade) CMI CUMMINS INC. $414.93 9 0 1 No …`. The
                     Status / List cell (`Watch (Trade)`) is kept as the row's
                     `terry_status`.
  * ST / LT Current  `YYYYMMDD_ST_Trading_Portfolio-Current.pdf` and the LT
                     one. Rows are `Open SYMBOL Name Industry Currency
                     EntryDate $Price Pos% Total% Days`, one per lot.
Everything else is listed as skipped: Past History (closed trades, not the
universe), and To_Buy_US / Bought_US / Sold_US, which are image-only "Print to
PDF" files with no text to read.

Only USD stocks are taken. ETFs (`ETF:` / `EFT:` in the industry cell) are
skipped: there's no 10-K for Prefill to read.

What happens to each ticker (`plan()`):
  new      no research on file → Prefill, lands waiting for Confirm
  refresh  latest research is Written off → re-Prefilled (§1: a written-off
           stock is re-researched when it reappears in an import)
  keep     already a Candidate (the weekly job keeps it fresh) or already
           waiting for Confirm
  skip     not USD, an ETF
"""
import re
from datetime import date

from backtest import OPEN_RE, SYMBOL_ALIASES, _au_date
import labels

WEEKLY_RE = re.compile(
    r"^(?P<status>[A-Za-z][A-Za-z ]*?)\s*\((?P<list>[^)]+)\)\s+"
    r"(?P<ticker>[A-Z][A-Z0-9.\-]{0,9})\s+(?P<name>.+?)\s+\$(?P<price>[\d,]+\.\d+)(?P<tail>.*)$")
CURRENCIES = ("USD", "AUD", "NZD", "GBP", "EUR", "HKD", "CAD", "JPY", "CHF", "SGD")
_CCY_RE = re.compile(r"\b(" + "|".join(CURRENCIES) + r")\b")
_ETF_RE = re.compile(r"\bE[TF]{2}\s*:", re.I)
_STAMP_RE = re.compile(r"(?<!\d)(20\d{2})(\d{2})(\d{2})(?!\d)")
_ASAT_RE = re.compile(r"As at:\s*(\d{1,2})-([A-Za-z]{3})-(\d{2})")
_DATE_RE = re.compile(r"Date:\s*(\d{1,2}/\d{1,2}/\d{4})")
_MONTHS = {m: i for i, m in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}


def _clean(raw):
    return " ".join(raw.replace("‐", "-").replace("‑", "-")
                       .replace("−", "-").split())


def symbol(ticker):
    """Terry's code as the symbol SEC and Yahoo use: BF.B → BF-B, BRK → BRK-B."""
    t = (ticker or "").strip().upper().replace(".", "-")
    return SYMBOL_ALIASES.get(t, t)


def file_kind(name, text):
    n = (name or "").lower()
    if "weekly_summary" in n or "weekly stock summary" in (text or "").lower():
        return "weekly_summary"
    if "past_history" in n:
        return "past_history"
    if "current" in n and ("_st_" in n or "trading_portfolio" in n):
        return "st_current"
    if "current" in n and ("_lt_" in n or "growth_and_income" in n):
        return "lt_current"
    return "other"


def as_of(name, text):
    """The file's date: the name's YYYYMMDD stamp, else the text's own date."""
    m = _STAMP_RE.search(name or "")
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
        except ValueError:
            pass
    m = _ASAT_RE.search(text or "")
    if m and m.group(2).lower() in _MONTHS:
        return date(2000 + int(m.group(3)), _MONTHS[m.group(2).lower()], int(m.group(1))).isoformat()
    m = _DATE_RE.search(text or "")
    if m:
        return _au_date(m.group(1))
    return None


def _etf_name(name):
    """ETF names read `iShares:MSCI India`, `Vanguard RE Idx;ETF`: a fund house
    and a colon, or the word ETF. Catches the rows whose industry cell is
    `#FIELD!` instead of `ETF: …`."""
    return bool(re.search(r"[:;]|\bETF\b", name or ""))


def parse_weekly_summary(text):
    """[{ticker, name, status, currency, etf}] from a Weekly Summary's text."""
    out = []
    for raw in (text or "").splitlines():
        line = _clean(raw)
        m = WEEKLY_RE.match(line)
        if not m:
            continue
        tail = m.group("tail")
        ccy = _CCY_RE.search(tail)
        out.append({
            "ticker": m.group("ticker"),
            "name": m.group("name").strip(),
            "status": f"{m.group('status').strip()} ({m.group('list').strip()})",
            "currency": ccy.group(1) if ccy else None,
            "etf": bool(_ETF_RE.search(tail)) or _etf_name(m.group("name")),
        })
    return out


def parse_current(text, book):
    """[{ticker, currency, book, etf}] from an ST/LT Current file, one per lot."""
    out = []
    for raw in (text or "").splitlines():
        line = _clean(raw)
        m = OPEN_RE.match(line)
        if m:
            out.append({"ticker": m.group(1), "currency": m.group(2), "book": book,
                        "etf": bool(_ETF_RE.search(line))})
    return out


def parse_file(name, text):
    """{name, kind, as_of, rows: [...], note} for one PDF's extracted text."""
    kind = file_kind(name, text)
    info = {"name": name, "kind": kind, "as_of": as_of(name, text), "rows": [], "note": None}
    if not (text or "").strip():
        info["note"] = "no text layer (image-only PDF, would need OCR)"
        return info
    if kind == "weekly_summary":
        info["rows"] = parse_weekly_summary(text)
    elif kind in ("st_current", "lt_current"):
        info["rows"] = parse_current(text, "ST" if kind == "st_current" else "LT")
    elif kind == "past_history":
        info["note"] = "closed trades, not imported"
    else:
        info["note"] = "not a Weekly Summary or ST/LT Current file"
    if kind in ("weekly_summary", "st_current", "lt_current") and not info["rows"]:
        info["note"] = "no stock rows found"
    return info


def merge(files):
    """One entry per ticker across all files. The Weekly Summary's status wins
    (latest file first); a ticker only in Current files reads `Open (ST+LT)`."""
    by = {}
    for f in sorted(files, key=lambda f: f.get("as_of") or ""):
        for r in f["rows"]:
            sym = symbol(r["ticker"])
            e = by.setdefault(sym, {"ticker": sym, "terry_code": r["ticker"], "name": None,
                                    "status": None, "books": set(), "currency": None,
                                    "etf": False, "as_of": None, "files": set(),
                                    "status_as_of": None})
            e["files"].add(f["name"])
            e["etf"] = e["etf"] or r.get("etf", False)
            if r.get("currency"):
                e["currency"] = r["currency"]
            if r.get("name"):
                e["name"] = r["name"]
            if r.get("book"):
                e["books"].add(r["book"])
            if r.get("status"):
                e["status"], e["status_as_of"] = r["status"], f.get("as_of")
            elif e["status"] and (f.get("as_of") or "") > (e["status_as_of"] or ""):
                e["status"] = None   # a newer Current file outdates an old Summary's word
            if f.get("as_of") and (not e["as_of"] or f["as_of"] > e["as_of"]):
                e["as_of"] = f["as_of"]
    out = []
    for e in by.values():
        if not e["status"]:
            e["status"] = f"Open ({'+'.join(sorted(e['books']))})" if e["books"] else None
        e.pop("status_as_of")
        e["books"] = sorted(e["books"])
        e["files"] = sorted(e["files"])
        out.append(e)
    return sorted(out, key=lambda e: e["ticker"])


def plan(entries, research):
    """Tag each merged entry with action + reason. `research` is
    {ticker: {"decision", "confirmed", "date_researched"}} for the latest row."""
    for e in entries:
        r = research.get(e["ticker"])
        e["existing"] = r
        if e["currency"] and e["currency"] != "USD":
            e["action"], e["reason"] = "skip", f"{e['currency']} listing, alerts are US only"
        elif e["etf"]:
            e["action"], e["reason"] = "skip", "ETF, nothing for Prefill to read"
        elif r is None:
            e["action"], e["reason"] = "new", "no research on file"
        elif not r.get("confirmed", 1):
            e["action"], e["reason"] = "keep", "already waiting for Confirm"
        elif labels.is_candidate(r.get("decision")):
            e["action"], e["reason"] = "keep", "Candidate, kept fresh by the weekly Prefill"
        else:
            e["action"], e["reason"] = "refresh", "Written off, re-Prefilled on reappearing"
    return entries


def latest_as_of(files):
    dates = [f["as_of"] for f in files if f.get("as_of") and f["rows"]]
    return max(dates) if dates else None
