"""Backtest (spec §7): the alert rules replayed over Terry's universe.

    venv/bin/python backtest.py run [--terry-dir ~/Downloads] [--refresh]
    venv/bin/python backtest.py fetch          # bars only, into the cache

Same `signals.py` engine the alerts use, same Tiered fees (`fees.py`), same
lot table (`routes/market_check.py`). Writes `results.json` into the backtest
directory (`HORIZON_BACKTEST_DIR`, default `data/backtest/`), which the app's
Backtest page (`/#/backtest`, `GET /api/backtest/results`) renders.

Method (all of it is on the results page too):
  * Universe: every USD ticker in Terry's ST/LT Past History and Current PDFs.
    ASX/Tokyo names are left out (no FX, and Horizon trades the US book).
  * Bars: Yahoo daily chart, split-adjusted, cached per ticker on disk. Calls
    are one ticker at a time with a pause and a 429 backoff.
  * Account: A$10k at the start of each window, FX ignored (A$ = US$).
  * Sizing: MED tier always (the six-indicator gate can't be rebuilt for past
    dates: no S5FI or Fear & Greed history), so 1.5% of equity under A$20k and
    0.75% at or above it. 5% cap per stock on cost. No HIGH risk, so the sell
    RSI is always 60.
  * Fills: at the signal bar's close (the before-close slot), Tiered fees per
    order, fractional shares. A buy that the cash can't cover is skipped.
  * Quality: every universe stock is a Candidate (Terry researched them), so
    the thesis EXIT never fires.
  * Value/Swing: past valuations aren't available. Proxy: Value when the close
    is at or below 90% of the trailing 252-bar median close (a year's typical
    price as fair value, less the 10% margin of safety). ADD needs Value on the
    day; the Value exit and the Swing stop go by the label of the first lot.
  * Exits: SELL edge with the combined position in profit after fees. Value
    exit 70: a Value position instead waits for RSI to close above 70 and then
    back below it (still in profit). Swing stop: sell everything when the close
    is that far below the combined entry price, at a loss if need be.
  * Selection: score = CAGR / max drawdown on 2016–2023. A non-default value of
    an ordinal choice (armed window, volume tolerance, stop) is kept only if
    every neighbouring value scores within 20% of it; otherwise that choice goes
    back to the spec default. The chosen set then runs once on 2024 onwards.
"""
import argparse
import json
import os
import re
import statistics
import subprocess
import sys
import time
from bisect import bisect_left, bisect_right
from datetime import date, datetime, timedelta, timezone
from itertools import product
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import signals
from fees import TIERED_DEFAULT, tiered_commission

HERE = os.path.dirname(os.path.abspath(__file__))
BT_DIR = os.environ.get("HORIZON_BACKTEST_DIR") or os.path.join(HERE, "data", "backtest")

START_CASH = 10_000.0
MAX_POSITION_PCT = 5.0
LOT_TIER_THRESHOLD = 20_000          # mirrors routes/market_check.py
LOT_PCT_MED = (1.5, 0.75)            # (under threshold, at or above)
VALUE_LOOKBACK = 252
VALUE_DISCOUNT = 0.90
NEAR_TERRY_BARS = 3                  # "near" = within ±3 trading days
PLATEAU_TOL = 0.20

WARMUP_START = "2014-06-01"
IN_SAMPLE = ("2016-01-01", "2023-12-31")
OUT_OF_SAMPLE_START = "2024-01-01"

# The open choices (§7) and the spec defaults.
GRID = {
    "arm_window": [3, 5, 8],
    "vol_tolerance_pct": [80, 90, 100],
    "value_exit": [60, 70],
    "swing_stop": [0, 25, 15],        # ordered loosest → tightest; 0 = none
}
SPEC_DEFAULTS = {"arm_window": 5, "vol_tolerance_pct": 90, "value_exit": 60, "swing_stop": 0}
ORDINAL = ("arm_window", "vol_tolerance_pct", "swing_stop")

YAHOO_URL = ("https://query1.finance.yahoo.com/v8/finance/chart/{sym}"
             "?interval=1d&period1={p1}&period2={p2}")
_UA = "Mozilla/5.0 (compatible; Horizon backtest)"
FETCH_PAUSE = 0.6


# ── Terry's PDFs ─────────────────────────────────────────────────────────────

_DATE = r"(\d{1,2}/\d{1,2}/\d{4})"
_MONEY = r"\$([\d,]+\.\d+)"
CLOSED_RE = re.compile(
    r"^Closed\s+(\S+)\s+.*?\s([A-Z]{3})\s+" + _DATE + r"\s+" + _MONEY + r"\s+"
    + _DATE + r"\s+" + _MONEY + r"(.*)$")
_PCT = re.compile(r"(-?[\d,.]+)%")
DEFAULT_POS_PCT = 0.75   # a row with its Position Size cell blank
OPEN_RE = re.compile(
    r"^Open\s+(\S+)\s+.*?\s([A-Z]{3})\s+" + _DATE + r"\s+" + _MONEY + r"\s+([\d.]+)%")
FILE_RE = re.compile(r"(\d{8})_(ST|LT)_.*-(Past_History|Current)\.pdf$", re.I)


def _au_date(s):
    d, m, y = (int(x) for x in s.split("/"))
    return date(y, m, d).isoformat()


def _num(s):
    return float(s.replace(",", ""))


def parse_terry(text, book="ST"):
    """Trade rows from one PDF's text. Closed rows carry the exit; open rows
    don't. Dates are Terry's (Australian) dates, ISO formatted."""
    out = []
    for raw in text.splitlines():
        line = " ".join(raw.replace("\u2010", "-").replace("\u2212", "-").split())
        m = CLOSED_RE.match(line)
        if m:
            # Tail: [sold short] [$dividends] return% annualised% [position%] days
            pcts = _PCT.findall(m.group(7))
            out.append({
                "book": book, "status": "closed", "ticker": m.group(1),
                "currency": m.group(2), "entry_date": _au_date(m.group(3)),
                "entry_price": _num(m.group(4)), "exit_date": _au_date(m.group(5)),
                "exit_price": _num(m.group(6)),
                "pos_pct": _num(pcts[2]) if len(pcts) >= 3 else DEFAULT_POS_PCT,
            })
            continue
        m = OPEN_RE.match(line)
        if m:
            out.append({
                "book": book, "status": "open", "ticker": m.group(1),
                "currency": m.group(2), "entry_date": _au_date(m.group(3)),
                "entry_price": _num(m.group(4)), "exit_date": None,
                "exit_price": None, "pos_pct": float(m.group(5)),
            })
    return out


def pdf_text(path):
    try:
        import pypdf
        return "\n".join((p.extract_text() or "") for p in pypdf.PdfReader(path).pages)
    except ImportError:
        return subprocess.run(["pdftotext", "-layout", path, "-"],
                              capture_output=True, text=True, check=True).stdout


def load_terry(folder):
    """{"trades": ST trades from the latest ST Past History + Current,
        "tickers": every ticker in any ST/LT PDF, "files": [...]}"""
    found = {}
    tickers = {}
    files = []
    for name in sorted(os.listdir(folder)):
        m = FILE_RE.search(name)
        if not m:
            continue
        stamp, book, kind = m.group(1), m.group(2).upper(), m.group(3).lower()
        rows = parse_terry(pdf_text(os.path.join(folder, name)), book)
        files.append({"file": name, "rows": len(rows)})
        for r in rows:
            tickers.setdefault(r["ticker"], {"currency": r["currency"], "books": set()})
            tickers[r["ticker"]]["books"].add(book)
        key = (book, kind)
        if key not in found or stamp > found[key][0]:
            found[key] = (stamp, rows)
    trades = []
    for kind in ("past_history", "current"):
        trades += found.get(("ST", kind), (None, []))[1]
    return {"trades": trades, "tickers": tickers, "files": files}


# Terry writes some share classes without the class letter.
SYMBOL_ALIASES = {"BRK": "BRK-B", "BF": "BF-B"}


def yahoo_symbol(ticker):
    t = ticker.replace(".", "-").upper()
    return SYMBOL_ALIASES.get(t, t)


# ── Bars ─────────────────────────────────────────────────────────────────────

def _cache_path(sym):
    return os.path.join(BT_DIR, "bars", f"{sym}.json")


def _fetch_yahoo(sym, start=WARMUP_START):
    p1 = int(datetime.fromisoformat(start).replace(tzinfo=timezone.utc).timestamp())
    p2 = int(time.time())
    req = Request(YAHOO_URL.format(sym=sym, p1=p1, p2=p2), headers={"User-Agent": _UA})
    with urlopen(req, timeout=30) as resp:
        raw = json.loads(resp.read().decode("utf-8"))
    res = raw["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    bars = []
    for i, t in enumerate(res.get("timestamp") or []):
        o, h, l, c, v = q["open"][i], q["high"][i], q["low"][i], q["close"][i], q["volume"][i]
        if None in (o, h, l, c):
            continue
        bars.append({"date": datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m-%d"),
                     "open": float(o), "high": float(h), "low": float(l),
                     "close": float(c), "volume": float(v or 0)})
    return bars


def load_bars(sym, refresh=False, max_age_days=3, log=print):
    """Cached bars for one Yahoo symbol; fetched when missing, stale or asked.
    Returns [] for a symbol Yahoo doesn't know."""
    path = _cache_path(sym)
    if os.path.exists(path) and not refresh:
        age = (time.time() - os.path.getmtime(path)) / 86400
        if age <= max_age_days:
            with open(path) as f:
                return json.load(f)
    delay = 5
    for attempt in range(4):
        try:
            bars = _fetch_yahoo(sym)
            break
        except HTTPError as e:
            if e.code == 404:
                bars = []
                break
            if e.code == 429 and attempt < 3:
                log(f"  {sym}: 429, waiting {delay}s")
                time.sleep(delay)
                delay *= 3
                continue
            log(f"  {sym}: HTTP {e.code}")
            bars = None
            break
        except (URLError, TimeoutError, ValueError, KeyError, TypeError, IndexError) as e:
            log(f"  {sym}: {type(e).__name__}")
            bars = None
            break
    time.sleep(FETCH_PAUSE)
    if bars is None:                      # network trouble: fall back to any cache
        if os.path.exists(path):
            with open(path) as f:
                return json.load(f)
        return []
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(bars, f)
    return bars


# ── Signals (spec rules and the legacy "current settings") ──────────────────

def legacy_signals(bars, kind):
    """The pre-spec Horizon/TradingView rules: BUY when RSI < 35 (trade) / 40
    (invest) today, rising 0, %D < 20 and %K > %D, volume strictly above its
    10-bar MA; SELL when RSI > 60, %D > 80 and %K < %D. Edge-triggered."""
    ind = signals.compute_indicators(bars)
    rsi, k, d, vma = ind["rsi"], ind["k"], ind["d"], ind["vol_ma"]
    buy_max = 40 if kind == "invest" else 35
    bc, sc = [], []
    for j, b in enumerate(bars):
        ok = None not in (rsi[j], k[j], d[j])
        bc.append(bool(ok and rsi[j] < buy_max and d[j] < 20 and k[j] > d[j]
                       and vma[j] is not None and b["volume"] > vma[j]))
        sc.append(bool(ok and rsi[j] > 60 and d[j] > 80 and k[j] < d[j]))
    buy = [c and not (j and bc[j - 1]) for j, c in enumerate(bc)]
    sell = [c and not (j and sc[j - 1]) for j, c in enumerate(sc)]
    return buy, sell, rsi


def spec_signals(bars, arm_window, vol_tolerance_pct):
    rows = signals.evaluate(bars, params={"arm_window": arm_window,
                                          "vol_tolerance_pct": vol_tolerance_pct})
    return [r["buy"] for r in rows], [r["sell"] for r in rows], [r["rsi"] for r in rows]


def value_refs(closes, lookback=VALUE_LOOKBACK, discount=VALUE_DISCOUNT):
    """Value threshold per bar: `discount` × the trailing median close."""
    out = [None] * len(closes)
    for j in range(lookback - 1, len(closes)):
        out[j] = statistics.median(closes[j - lookback + 1: j + 1]) * discount
    return out


# ── Simulation ───────────────────────────────────────────────────────────────

def lot_pct(equity):
    return LOT_PCT_MED[0] if equity < LOT_TIER_THRESHOLD else LOT_PCT_MED[1]


def _fee(shares, price):
    return tiered_commission(shares, price, TIERED_DEFAULT)


def simulate(universe, calendar, start, end, *, value_exit=60, swing_stop=0,
             start_cash=START_CASH):
    """Replay one rule set. `universe` is {ticker: {dates, close, buy, sell,
    rsi, value}} (arrays aligned to that ticker's bars); `calendar` is the
    sorted trading days. Returns {curve: [(date, equity, invested)], trades}.
    """
    days = calendar[bisect_left(calendar, start): bisect_right(calendar, end)]
    index = {t: {d: i for i, d in enumerate(u["dates"])} for t, u in universe.items()}
    buys_on = {}
    for t, u in universe.items():
        for i, d in enumerate(u["dates"]):
            if u["buy"][i] and start <= d <= end:
                buys_on.setdefault(d, []).append(t)
    cash = start_cash
    pos = {}             # ticker -> {shares, cost, label, peak70}
    last = {}            # ticker -> last close seen
    curve, trades = [], []

    def equity():
        return cash + sum(p["shares"] * last[t] for t, p in pos.items())

    def close_out(t, price, day, reason):
        nonlocal cash
        p = pos.pop(t)
        proceeds = p["shares"] * price - _fee(p["shares"], price)
        cash += proceeds
        trades.append({"ticker": t, "entry": p["entry"], "exit": day, "lots": p["lots"],
                       "pnl": proceeds - p["cost"], "ret": proceeds / p["cost"] - 1,
                       "reason": reason})

    for day in days:
        for t in list(pos):
            i = index[t].get(day)
            if i is None:
                continue
            u, p = universe[t], pos[t]
            price = last[t] = u["close"][i]
            if swing_stop and p["label"] == "Swing" and price <= p["avg"] * (1 - swing_stop / 100):
                close_out(t, price, day, "stop")
                continue
            profit = p["shares"] * price - _fee(p["shares"], price) > p["cost"]
            rsi, prev = u["rsi"][i], u["rsi"][i - 1] if i else None
            if value_exit == 70 and p["label"] == "Value":
                if rsi is not None and rsi > 70:
                    p["peak70"] = True
                if p["peak70"] and rsi is not None and rsi < 70 and prev is not None \
                        and prev >= 70 and profit:
                    close_out(t, price, day, "value exit")
            elif u["sell"][i] and profit:
                close_out(t, price, day, "sell")
        for t in sorted(buys_on.get(day, [])):
            u, i = universe[t], index[t][day]
            price = last[t] = u["close"][i]
            eq = equity()
            lot = eq * lot_pct(eq) / 100
            ref = u["value"][i]
            is_value = ref is not None and price <= ref
            p = pos.get(t)
            if p is not None and (not is_value or
                                  (p["cost"] + lot) / eq * 100 > MAX_POSITION_PCT):
                continue
            shares = lot / price
            fee = _fee(shares, price)
            if cash < lot + fee:
                continue
            cash -= lot + fee
            if p is None:
                pos[t] = {"shares": shares, "cost": lot + fee, "lots": 1, "entry": day,
                          "label": "Value" if is_value else "Swing", "peak70": False,
                          "avg": price}
            else:
                p["shares"] += shares
                p["cost"] += lot + fee
                p["lots"] += 1
                p["avg"] = (p["avg"] * (p["shares"] - shares) + price * shares) / p["shares"]
        for t in pos:                       # mark held names that had no signal
            i = index[t].get(day)
            if i is not None:
                last[t] = universe[t]["close"][i]
        eq = equity()
        curve.append((day, eq, (eq - cash) / eq if eq else 0.0))
    return {"curve": curve, "trades": trades, "open": len(pos)}


def _trading_day_before(calendar, iso):
    """Terry's Australian date → the US session it was traded in: the last
    trading day on or before the day before."""
    prev = (date.fromisoformat(iso) - timedelta(days=1)).isoformat()
    i = bisect_right(calendar, prev) - 1
    return calendar[i] if i >= 0 else None


def replay_terry(trades, closes, calendar, start, end, start_cash=START_CASH):
    """Terry's ST trades at his position sizes and prices. Each entry takes
    pos% of equity; held positions are marked with the stock's own adjusted
    closes relative to the entry day (cost if the ticker has no bars)."""
    events = []
    for tr in trades:
        e = _trading_day_before(calendar, tr["entry_date"])
        if e is None or not (start <= e <= end):
            continue
        x = _trading_day_before(calendar, tr["exit_date"]) if tr["exit_date"] else None
        if x and x < e:                   # a typo in the PDF (exit before entry)
            x = e
        events.append({**tr, "e": e, "x": x if x and x <= end else None})
    events.sort(key=lambda r: r["e"])
    days = calendar[bisect_left(calendar, start): bisect_right(calendar, end)]
    cash, held, done, curve = start_cash, [], [], []
    k = 0

    def mark(h, day):
        series = closes.get(yahoo_symbol(h["ticker"])) if h["currency"] == "USD" else None
        if series and h["ref"] and day in series:
            return h["invested"] * series[day] / h["ref"]
        return h["invested"]

    for day in days:
        for h in [h for h in held if h["x"] and h["x"] <= day]:
            proceeds = h["shares"] * h["exit_price"] - _fee(h["shares"], h["exit_price"])
            cash += proceeds
            done.append(proceeds > h["cost"])
            held.remove(h)
        while k < len(events) and events[k]["e"] <= day:
            tr = events[k]
            k += 1
            eq = cash + sum(mark(h, day) for h in held)
            invested = min(eq * tr["pos_pct"] / 100, cash)
            if invested <= 0:
                continue
            shares = invested / tr["entry_price"]
            fee = _fee(shares, tr["entry_price"])
            series = closes.get(yahoo_symbol(tr["ticker"])) if tr["currency"] == "USD" else None
            cash -= invested + fee
            held.append({**tr, "invested": invested, "cost": invested + fee, "shares": shares,
                         "ref": series.get(day) if series else None})
        eq = cash + sum(mark(h, day) for h in held)
        curve.append((day, eq, (eq - cash) / eq if eq else 0.0))
    wins = sum(done)
    return {"curve": curve, "trades": [{"pnl": 1 if w else -1} for w in done],
            "wins": wins, "open": len(held)}


def buy_and_hold(closes_by_day, calendar, start, end, start_cash=START_CASH):
    days = [d for d in calendar[bisect_left(calendar, start): bisect_right(calendar, end)]
            if d in closes_by_day]
    if not days:
        return {"curve": [], "trades": []}
    p0 = closes_by_day[days[0]]
    shares = start_cash / p0
    shares -= _fee(shares, p0) / p0
    return {"curve": [(d, shares * closes_by_day[d], 1.0) for d in days], "trades": []}


# ── Metrics and selection ────────────────────────────────────────────────────

def metrics(run):
    curve = run["curve"]
    if len(curve) < 2:
        return {"cagr": 0.0, "max_dd": 0.0, "avg_invested": 0.0, "trades": 0,
                "win_rate": None, "final": START_CASH, "score": 0.0}
    d0, d1 = date.fromisoformat(curve[0][0]), date.fromisoformat(curve[-1][0])
    years = max((d1 - d0).days / 365.25, 1 / 365.25)
    final = curve[-1][1]
    cagr = (final / START_CASH) ** (1 / years) - 1
    peak, dd = curve[0][1], 0.0
    for _, eq, _ in curve:
        peak = max(peak, eq)
        dd = max(dd, 1 - eq / peak)
    trades = run["trades"]
    wins = sum(1 for t in trades if t["pnl"] > 0)
    return {
        "cagr": cagr, "max_dd": dd, "final": final,
        "avg_invested": sum(c[2] for c in curve) / len(curve),
        "trades": len(trades), "win_rate": wins / len(trades) if trades else None,
        "score": cagr / dd if dd > 0 else cagr,
    }


def near_terry(buy_dates, terry_trades, calendar, start, end, n=NEAR_TERRY_BARS):
    """Share of Terry's ST entries (USD, in the window, ticker with bars) that
    had a BUY edge on the same ticker within ±n trading days."""
    pos = {d: i for i, d in enumerate(calendar)}
    hits = total = 0
    for tr in terry_trades:
        sym = yahoo_symbol(tr["ticker"])
        if tr["currency"] != "USD" or sym not in buy_dates:
            continue
        e = _trading_day_before(calendar, tr["entry_date"])
        if e is None or not (start <= e <= end):
            continue
        total += 1
        i = pos[e]
        window = calendar[max(0, i - n): i + n + 1]
        hits += any(d in buy_dates[sym] for d in window)
    return hits / total if total else None


def plateau_pick(results, best):
    """Spec §7: keep a non-default ordinal choice only if each neighbouring
    value (the others held at the winner's) scores within PLATEAU_TOL of it.
    Returns (chosen combo, {dim: note})."""
    chosen, notes = dict(best), {}
    score = {tuple(sorted(r["combo"].items())): r["is"]["score"] for r in results}
    win = score[tuple(sorted(best.items()))]
    for dim in ORDINAL:
        vals = GRID[dim]
        v = best[dim]
        if v == SPEC_DEFAULTS[dim]:
            notes[dim] = "spec default won"
            continue
        i = vals.index(v)
        neigh = [vals[j] for j in (i - 1, i + 1) if 0 <= j < len(vals)]
        worst = min(score[tuple(sorted({**best, dim: n}.items()))] for n in neigh)
        if win > 0 and worst >= win * (1 - PLATEAU_TOL):
            notes[dim] = f"kept: neighbours {neigh} within {PLATEAU_TOL:.0%}"
        else:
            chosen[dim] = SPEC_DEFAULTS[dim]
            notes[dim] = (f"{v} won but neighbours {neigh} fell off "
                          f"(worst {worst:.2f} vs {win:.2f}); back to {SPEC_DEFAULTS[dim]}")
    notes["value_exit"] = ("spec default won" if best["value_exit"] == SPEC_DEFAULTS["value_exit"]
                           else f"{best['value_exit']} won")
    return chosen, notes


# ── Runner ───────────────────────────────────────────────────────────────────

def _sample(curve, every=5):
    pts = [(d, round(eq, 2), round(inv, 4)) for d, eq, inv in curve[::every]]
    if curve and (not pts or pts[-1][0] != curve[-1][0]):
        d, eq, inv = curve[-1]
        pts.append((d, round(eq, 2), round(inv, 4)))
    return pts


def run(terry_dir, refresh=False, log=print):
    terry = load_terry(terry_dir)
    if not terry["trades"]:
        raise SystemExit(f"no Terry ST PDFs found in {terry_dir}")
    usd = sorted(t for t, v in terry["tickers"].items() if v["currency"] == "USD")
    lt_only = {t for t, v in terry["tickers"].items() if "ST" not in v["books"]}
    log(f"Terry: {len(terry['trades'])} ST trades, {len(usd)} USD tickers")

    spy = load_bars("SPY", refresh, log=log)
    calendar = [b["date"] for b in spy]
    bars = {}
    for n, t in enumerate(usd, 1):
        sym = yahoo_symbol(t)
        b = load_bars(sym, refresh, log=log)
        if len(b) > VALUE_LOOKBACK:
            bars[sym] = b
        if n % 25 == 0:
            log(f"  bars {n}/{len(usd)}")
    missing = sorted(set(map(yahoo_symbol, usd)) - set(bars))
    log(f"bars for {len(bars)} tickers; {len(missing)} missing")
    closes = {s: {x["date"]: x["close"] for x in b} for s, b in bars.items()}
    end = calendar[-1]
    windows = {"is": IN_SAMPLE, "oos": (OUT_OF_SAMPLE_START, end)}

    base = {}
    for s, b in bars.items():
        cl = [x["close"] for x in b]
        base[s] = {"dates": [x["date"] for x in b], "close": cl, "value": value_refs(cl)}

    def universe(kind):
        out = {}
        for s, b in bars.items():
            if kind == "current":
                buy, sell, rsi = legacy_signals(b, "invest" if s in lt_only else "trade")
            else:
                buy, sell, rsi = spec_signals(b, *kind)
            out[s] = {**base[s], "buy": buy, "sell": sell, "rsi": rsi}
        return out

    def evaluate_set(uni, combo, which):
        lo, hi = windows[which]
        m = metrics(simulate(uni, calendar, lo, hi, value_exit=combo["value_exit"],
                             swing_stop=combo["swing_stop"]))
        buy_dates = {s: {d for d, f in zip(u["dates"], u["buy"]) if f} for s, u in uni.items()}
        m["near_terry"] = near_terry(buy_dates, terry["trades"], calendar, lo, hi)
        return m

    universes = {}
    results = []
    for arm, vol in product(GRID["arm_window"], GRID["vol_tolerance_pct"]):
        universes[(arm, vol)] = universe((arm, vol))
        for vx, stop in product(GRID["value_exit"], GRID["swing_stop"]):
            combo = {"arm_window": arm, "vol_tolerance_pct": vol,
                     "value_exit": vx, "swing_stop": stop}
            results.append({"combo": combo, "is": evaluate_set(universes[(arm, vol)], combo, "is")})
        log(f"  grid arm {arm} vol {vol} done")
    results.sort(key=lambda r: r["is"]["score"], reverse=True)
    best = results[0]["combo"]
    chosen, notes = plateau_pick(results, best)
    log(f"best in-sample {best}; chosen {chosen}")

    legacy = universe("current")
    legacy_combo = {"value_exit": 60, "swing_stop": 0}

    def row(name, uni, combo):
        return {"name": name, "combo": combo, "is": evaluate_set(uni, combo, "is"),
                "oos": evaluate_set(uni, combo, "oos")}

    def ext(name, fn):
        return {"name": name, "is": metrics(fn(*windows["is"])), "oos": metrics(fn(*windows["oos"]))}

    chosen_uni = universes[(chosen["arm_window"], chosen["vol_tolerance_pct"])]
    default_uni = universes[(SPEC_DEFAULTS["arm_window"], SPEC_DEFAULTS["vol_tolerance_pct"])]
    terry_fn = lambda lo, hi: replay_terry(terry["trades"], closes, calendar, lo, hi)
    spy_closes = {b["date"]: b["close"] for b in spy}
    spy_fn = lambda lo, hi: buy_and_hold(spy_closes, calendar, lo, hi)
    comparison = [
        row("Chosen", chosen_uni, chosen),
        row("Spec defaults", default_uni, SPEC_DEFAULTS),
        row("Current settings", legacy, legacy_combo),
        ext("Terry ST (replayed)", terry_fn),
        ext("SPY buy-and-hold", spy_fn),
    ]
    lo, hi = windows["oos"]
    curves = {
        "Chosen": _sample(simulate(chosen_uni, calendar, lo, hi, value_exit=chosen["value_exit"],
                                   swing_stop=chosen["swing_stop"])["curve"]),
        "Terry ST": _sample(terry_fn(lo, hi)["curve"]),
        "SPY": _sample(spy_fn(lo, hi)["curve"]),
    }
    out = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "windows": {"in_sample": list(windows["is"]), "out_of_sample": list(windows["oos"])},
        "universe": {"tickers": len(bars), "missing": missing,
                     "terry_trades": len(terry["trades"]), "files": terry["files"]},
        "grid": [{"combo": r["combo"], **r["is"]} for r in results],
        "best": best, "chosen": chosen, "notes": notes,
        "spec_defaults": SPEC_DEFAULTS, "comparison": comparison, "curves": curves,
        "method": __doc__.split("Method (all of it is on the results page too):")[1].strip(),
    }
    os.makedirs(BT_DIR, exist_ok=True)
    with open(os.path.join(BT_DIR, "results.json"), "w") as f:
        json.dump(out, f, indent=1)
    return out


def load_results():
    path = os.path.join(BT_DIR, "results.json")
    if not os.path.exists(path):
        return None
    with open(path) as f:
        return json.load(f)


def _print(out):
    def pct(x):
        return "—" if x is None else f"{x * 100:6.1f}%"
    print(f"\nIn-sample {out['windows']['in_sample']}, out-of-sample {out['windows']['out_of_sample']}")
    print(f"Best in-sample {out['best']}\nChosen {out['chosen']}")
    for k, v in out["notes"].items():
        print(f"  {k}: {v}")
    print(f"\n{'':22} {'CAGR':>8} {'MaxDD':>8} {'Inv':>8} {'Trades':>6} {'Win':>8} {'NearT':>8}")
    for r in out["comparison"]:
        for w in ("is", "oos"):
            m = r[w]
            print(f"{r['name'][:16] + ' ' + w:22} {pct(m['cagr'])} {pct(m['max_dd'])} "
                  f"{pct(m['avg_invested'])} {m['trades']:6} {pct(m['win_rate'])} "
                  f"{pct(m.get('near_terry'))}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=["run", "fetch", "show"])
    ap.add_argument("--terry-dir", default=os.path.expanduser("~/Downloads"))
    ap.add_argument("--refresh", action="store_true", help="refetch every ticker's bars")
    a = ap.parse_args(argv)
    if a.cmd == "show":
        out = load_results()
        if not out:
            raise SystemExit("no results yet: run `backtest.py run`")
        _print(out)
    elif a.cmd == "fetch":
        terry = load_terry(a.terry_dir)
        for t, v in sorted(terry["tickers"].items()):
            if v["currency"] == "USD":
                load_bars(yahoo_symbol(t), a.refresh)
        load_bars("SPY", a.refresh)
    else:
        _print(run(a.terry_dir, a.refresh))


if __name__ == "__main__":
    sys.exit(main())
