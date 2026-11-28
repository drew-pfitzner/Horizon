"""Import an IBKR transaction CSV into the trades log.

The shape problem
-----------------
Horizon's `trades` table is one row per *position*: a single entry price, a
single share count, one optional exit. IBKR's CSV is one row per *fill* — a
$100 order of DECK comes back as two lines at slightly different prices, and a
position you scale into over three weeks is six lines spread across the file.

So the import can't map rows to rows. It keeps a **fills ledger**
(`trade_fills`) underneath the position log: every fill the importer has ever
seen, fingerprinted, linked to the trade row it belongs to. A position row is
then *derived* from its fills — weighted-average entry, summed commission,
weighted-average exit — and re-derived from scratch every time new fills land.

That buys three things Drew asked for:

* **Idempotence.** A fill already in the ledger is recognised by fingerprint
  and contributes nothing new, so re-pasting last month's file is a no-op. Paste
  a 1-month file, then an all-time file, and only the fills you've never seen
  move the numbers.
* **Order independence.** Derivation is sums and weighted averages over the
  *union* of ledger + file, so importing an older window after a newer one lands
  on the same answer as doing it the other way round.
* **Scale-ins and sell-outs.** Adding to a live position is just more buy fills
  (the row's entry price becomes the weighted average); selling out is sell
  fills that flatten the position and close the row.

Rows logged by hand, before any of this existed, are folded in by synthesising a
*baseline* fill from the row itself (see `_baseline_fills`) — so a hand-entered
open position can be closed by a CSV that only contains the sell.

Nothing in this module touches the database. It parses, it plans, and it hands
the plan back for a human to look at; `routes/trade_import.py` does the writing.
"""

import csv
import io
import itertools
import re
from collections import defaultdict
from datetime import date, datetime
from zoneinfo import ZoneInfo

from fees import tiered_commission

# Share quantities are fractional and arrive as float text, so "flat" has to be
# a tolerance rather than == 0.
QTY_EPS = 1e-6

BUY, SELL = "BUY", "SELL"

_BUY_WORDS = {"BUY", "BOT", "B", "BUYTOOPEN", "BUYTOCOVER", "PURCHASE"}
_SELL_WORDS = {"SELL", "SLD", "S", "SELLTOCLOSE", "SELLSHORT", "SALE"}

# A forex leg is a trade in IBKR's eyes but not a position in Horizon's.
_FX_SYMBOL = re.compile(r"^[A-Z]{3}[./][A-Z]{3}$")

_EMPTY = {"", "-", "--", "n/a", "na", "none"}


class ImportError_(ValueError):
    """Bad or unrecognisable CSV — carries a message meant for the user."""


# ---------------------------------------------------------------- parsing ---

def _norm_key(s):
    """Fold a CSV header into a comparable key: 'T. Price' -> 'tprice'."""
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


# Candidate header names per field, most specific first.
_FIELD_ALIASES = {
    "date":       ["tradedate", "datetime", "date", "tradetime", "reportdate", "settledate"],
    "symbol":     ["symbol", "ticker", "underlyingsymbol"],
    "qty":        ["quantity", "qty", "shares", "size"],
    "price":      ["tradeprice", "tprice", "price", "priceperunit"],
    "currency":   ["pricecurrency", "currencyprimary", "currency"],
    "commission": ["ibcommission", "commission", "commfee", "commissionandtax", "fee"],
    "side":       ["buysell", "side", "transactiontype", "type", "activitycode"],
    "desc":       ["companyname", "description", "securitydescription", "listingexchangedescription"],
    "txid":       ["transactionid", "tradeid", "ibexecid", "executionid"],
    "asset":      ["assetcategory", "assetclass", "sectype"],
    "gross":      ["grossamount", "proceeds"],
}


def _map_columns(header):
    """Map our field names onto this file's column indexes, by alias."""
    keys = [_norm_key(h) for h in header]
    out = {}
    for field, aliases in _FIELD_ALIASES.items():
        for alias in aliases:
            if alias in keys:
                out[field] = keys.index(alias)
                break
    return out


def _cell(row, idx):
    if idx is None or idx >= len(row):
        return ""
    return (row[idx] or "").strip()


def _num(raw):
    """Float from an IBKR cell. '-' means 'not applicable', not zero."""
    s = (raw or "").strip().replace(",", "")
    if s.lower() in _EMPTY:
        return None
    try:
        return float(s)
    except ValueError:
        return None


# A fill's date is the US trading session it happened in. The IBKR connector
# stamps fills in UTC ('2026-10-05T13:30:12Z'), and an after-hours fill is
# already tomorrow in UTC, so timestamps carrying a zone are moved to New York
# before the date is taken.
_MARKET_TZ = ZoneInfo("America/New_York")
_ISO_STAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T")

# An Activity Statement stamps fills in the account's own time zone, named only
# by the abbreviation on its WhenGenerated line ("2026-09-20, 13:07:53 AEST").
# From October to April Sydney is UTC+11, so a 9:30 New York open fill reads
# 00:30 *the next day* — and the same fill from the connector would carry a
# different date and never be recognised as the same fill.
_ZONE_BY_ABBREV = {
    "AEST": "Australia/Sydney", "AEDT": "Australia/Sydney",
    "EST": "America/New_York", "EDT": "America/New_York",
    "CST": "America/Chicago", "CDT": "America/Chicago",
    "GMT": "Europe/London", "BST": "Europe/London",
    "HKT": "Asia/Hong_Kong", "SGT": "Asia/Singapore",
}
_LOCAL_STAMP = re.compile(r"^(\d{4}-\d{2}-\d{2})[,; ]\s*(\d{1,2}:\d{2}(?::\d{2})?)$")

_DATE_PATTERNS = ["%Y-%m-%d", "%Y%m%d", "%m/%d/%Y", "%d/%m/%Y", "%Y/%m/%d",
                  "%B %d, %Y", "%b %d, %Y"]


def _parse_date(raw, zone=None):
    """ISO date from the several shapes IBKR uses. Time-of-day is dropped —
    Horizon logs trades by day. `zone` is the time zone a bare local stamp
    ("2026-10-06, 00:30:11") is written in; given one, the stamp is moved to
    New York first, so the date is the trading session's.

    The whole string is tried before any trimming, because "August 14, 2026" and
    "2026-09-14, 09:30:00" both contain a comma and only one of them wants it
    cut off.
    """
    s = (raw or "").strip().strip('"')
    if not s or s.lower() in _EMPTY:
        return None
    if _ISO_STAMP.match(s):
        try:
            stamp = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return _parse_date(s[:10])
        if stamp.tzinfo is not None:
            stamp = stamp.astimezone(_MARKET_TZ)
        return stamp.date().isoformat()
    local = _LOCAL_STAMP.match(s)
    if zone is not None and local:
        clock = local.group(2)
        if clock.count(":") == 1:
            clock += ":00"
        try:
            stamp = datetime.fromisoformat(f"{local.group(1)}T{clock.zfill(8)}")
            return stamp.replace(tzinfo=zone).astimezone(_MARKET_TZ).date().isoformat()
        except ValueError:
            pass
    candidates = [s]
    # "2026-09-14, 09:30:00" / "20260914;093000" / "2026-09-14 09:30"
    for sep in (",", ";", " "):
        if sep in s:
            candidates.append(s.split(sep)[0].strip())
    for candidate in candidates:
        for fmt in _DATE_PATTERNS:
            try:
                return datetime.strptime(candidate, fmt).date().isoformat()
            except ValueError:
                continue
    return None


def _split_sections(rows):
    """IBKR's statement CSVs interleave sections, each with its own header row:

        Transaction History,Header,Date,Account,Description,...
        Transaction History,Data,2026-09-14,U***56746,DECKERS OUTDOOR CORP,...

    Return {section: [(header, [data rows]), ...]} — a *list* of blocks per
    section, because one section can change columns mid-stream. An Activity
    Statement's Trades section emits a Stocks block (with 'Comm/Fee') and then a
    Forex block (with 'Comm in AUD'); folding them onto one header silently
    mis-reads the commission of every stock fill. A flat CSV (a Flex query
    export) has no section prefix and comes back as one block under the key ''.

    Rows flagged anything other than Header/Data — IBKR's SubTotal and Total
    lines — are dropped here: they restate fills that are already in the file.
    """
    sectioned = defaultdict(list)
    flat_header, flat_rows = None, []
    looks_sectioned = any(len(r) >= 2 and r[1].strip() in ("Header", "Data") for r in rows)

    for row in rows:
        if not row or not any(c.strip() for c in row):
            continue
        if looks_sectioned and len(row) >= 2 and row[1].strip() in ("Header", "Data"):
            section = row[0].strip()
            if row[1].strip() == "Header":
                sectioned[section].append((row[2:], []))
            elif sectioned[section]:
                sectioned[section][-1][1].append(row[2:])
            continue
        if not looks_sectioned:
            if flat_header is None:
                flat_header = row
            else:
                flat_rows.append(row)

    out = {s: blocks for s, blocks in sectioned.items() if blocks}
    if flat_header is not None:
        out[""] = [(flat_header, flat_rows)]
    return out


def _side_of(side_raw, qty):
    """BUY/SELL from the type column, falling back to the sign of the quantity.
    Anything else (Dividend, Forex Trade Component, Adjustment) is not a trade."""
    token = re.sub(r"[^A-Z]", "", (side_raw or "").upper())
    if token in _BUY_WORDS:
        return BUY
    if token in _SELL_WORDS:
        return SELL
    if side_raw is None or side_raw.strip() in _EMPTY:
        if qty is None:
            return None
        return BUY if qty > 0 else SELL
    return None


def _section_rows(sections, name):
    """Every data row of a section, across all of its header blocks."""
    out = []
    for _header, rows in sections.get(name, []):
        out.extend(rows)
    return out


def _field(sections, name, *labels):
    """Value of a 'Field Name,Field Value' row, e.g. Base Currency -> 'AUD'."""
    wanted = {l.lower() for l in labels}
    for row in _section_rows(sections, name):
        if len(row) >= 2 and row[0].strip().lower() in wanted:
            return row[1].strip().strip('"')
    return None


def _statement_zone(sections):
    """The zone a statement's Date/Time stamps are written in, or None."""
    words = (_field(sections, "Statement", "WhenGenerated") or "").split()
    name = _ZONE_BY_ABBREV.get(words[-1].upper()) if words else None
    return ZoneInfo(name) if name else None


def _holdings(sections, as_of):
    """What the broker says is held, {ticker: shares}, or None if the file
    doesn't say. An Activity Statement's Open Positions section (its Summary
    rows) and the connector paste's both land here."""
    blocks = sections.get("Open Positions")
    if not blocks:
        return None
    held = {}
    for header, data_rows in blocks:
        keys = [_norm_key(h) for h in header]
        cols = _map_columns(header)
        qty_idx = next((keys.index(k) for k in ("position", "quantity") if k in keys), None)
        if "symbol" not in cols or qty_idx is None:
            continue
        disc_idx = keys.index("datadiscriminator") if "datadiscriminator" in keys else None
        for row in data_rows:
            if disc_idx is not None and _cell(row, disc_idx).lower() not in ("", "summary"):
                continue
            asset = _cell(row, cols.get("asset")).upper() if "asset" in cols else ""
            if asset and asset not in ("STK", "STOCK", "STOCKS"):
                continue
            symbol = _cell(row, cols["symbol"]).upper()
            qty = _num(_cell(row, qty_idx))
            if symbol.lower() in _EMPTY or qty is None or _FX_SYMBOL.match(symbol):
                continue
            held[symbol] = held.get(symbol, 0.0) + qty
    return {"as_of": as_of, "positions": held}


def _working_orders(sections):
    """Orders placed but not filled yet. Only the connector paste has these."""
    out = []
    for header, data_rows in sections.get("Working Orders", []):
        keys = [_norm_key(h) for h in header]

        def col(row, *names):
            for n in names:
                if n in keys:
                    return _cell(row, keys.index(n))
            return ""

        for row in data_rows:
            symbol = col(row, "symbol").upper()
            if symbol.lower() in _EMPTY:
                continue
            out.append({
                "ticker": symbol,
                "side": _side_of(col(row, "side"), None) or col(row, "side").upper(),
                "quantity": _num(col(row, "quantity", "size")),
                "amount": _num(col(row, "amount", "cashamount")),
                "limit_price": _num(col(row, "limitprice", "price")),
                "placed": _parse_date(col(row, "ordertime", "time", "date")),
            })
    return out


def _period_from_statement(sections):
    """'August 14, 2026 - September 14, 2026' off the Statement section."""
    for name in ("Statement", "Account Information"):
        raw = _field(sections, name, "period", "fromdate", "period covered")
        if not raw:
            continue
        parts = re.split(r"\s+-\s+|\s+to\s+", raw)
        start = _parse_date(parts[0])
        end = _parse_date(parts[-1]) if len(parts) > 1 else start
        if start:
            return start, end
    return None, None


def _account_from_statement(sections, fills):
    for f in fills:
        if f.get("account"):
            return f["account"]
    # An Activity Statement's Trades section carries no account column; the
    # number is stated once, up in Account Information.
    return _field(sections, "Account Information", "account", "account id")


def _portfolio_from_summary(sections):
    """Net liquidation from the connector paste's Account Summary section
    (`get_account_summary`), which is live, so it's dated today:

        Account Summary,Header,net_liquidation,currency
        Account Summary,Data,10895.36,AUD
    """
    for header, rows in sections.get("Account Summary", []):
        keys = [_norm_key(h) for h in header]
        idx = next((keys.index(k) for k in ("netliquidation", "netliquidationvalue", "nav")
                    if k in keys), None)
        if idx is None:
            continue
        cur_idx = keys.index("currency") if "currency" in keys else None
        for row in rows:
            value = _num(_cell(row, idx))
            if value is not None and value > 0:
                currency = _cell(row, cur_idx).upper() if cur_idx is not None else ""
                return {"value": value, "currency": currency or None,
                        "as_of": date.today().isoformat()}
    return None


def _portfolio_from_statement(sections, period_end):
    """What the account was worth at the end of the statement.

    The Net Asset Value section's Total row is the authority — 'Current Total',
    in the statement's base currency:

        Net Asset Value,Header,Asset Class,Prior Total,Current Long,Current Short,Current Total,Change
        Net Asset Value,Data,Total,6219.39982119,...,6216.276862505,-3.122958685

    Falls back to Change in NAV's Ending Value, which is the same figure stated
    a different way, for statements that omit the NAV breakdown. Returns None
    when the file carries neither — a Transaction History report or a Flex
    Query, typically, which say nothing about what the account is worth.
    """
    live = _portfolio_from_summary(sections)
    if live:
        return live

    currency = (_field(sections, "Account Information", "base currency")
                or _field(sections, "Summary", "base currency") or "").upper() or None

    value = None
    for header, rows in sections.get("Net Asset Value", []):
        keys = [_norm_key(h) for h in header]
        if "currenttotal" not in keys:
            continue
        idx = keys.index("currenttotal")
        for row in rows:
            if row and row[0].strip().lower() == "total":
                value = _num(_cell(row, idx))
                break
        if value is not None:
            break

    if value is None:
        value = _num(_field(sections, "Change in NAV", "ending value") or "")
    if value is None:
        return None
    return {"value": value, "currency": currency, "as_of": period_end}


def parse_csv(text):
    """Parse an IBKR CSV into fills plus the context around them.

    Accepts the Transaction History report, an Activity Statement's Trades
    section, and a flat Flex Query export — they differ in layout but all carry
    the same handful of columns under different names.
    """
    if not (text or "").strip():
        raise ImportError_("Nothing pasted.")

    text = text.lstrip("﻿")
    try:
        rows = list(csv.reader(io.StringIO(text)))
    except csv.Error as e:
        raise ImportError_(f"Could not read that as CSV: {e}")

    sections = _split_sections(rows)
    if not sections:
        raise ImportError_("No CSV header row found.")

    zone = _statement_zone(sections)
    fills = []
    ignored = defaultdict(int)
    dividends = []
    seen_fingerprints = defaultdict(int)
    account = None

    # Prefer the sections that actually hold trades; a statement can carry
    # several (Trades, Transaction History) describing the same executions, so
    # take the first that yields fills rather than double-counting them.
    preferred = ["Transaction History", "Trades", ""]
    ordered = [s for s in preferred if s in sections] + \
              [s for s in sections if s not in preferred]

    for section in ordered:
        section_fills = []
        # A section can change columns partway down (Stocks then Forex, in an
        # Activity Statement's Trades section), so each block brings its own
        # header and its own column map.
        for header, data_rows in sections[section]:
            cols = _map_columns(header)
            if not {"symbol", "qty", "price"} <= set(cols):
                continue

            keys = [_norm_key(h) for h in header]
            acct_idx = keys.index("account") if "account" in keys else None
            disc_idx = keys.index("datadiscriminator") if "datadiscriminator" in keys else None

            for row in data_rows:
                # Only `Order` rows are fills; SubTotal/Total restate them.
                if disc_idx is not None:
                    disc = _cell(row, disc_idx).lower()
                    if disc and disc not in ("order", "trade", "execution"):
                        continue

                symbol = _cell(row, cols.get("symbol")).upper()
                qty_raw = _num(_cell(row, cols.get("qty")))
                side_raw = _cell(row, cols.get("side")) if "side" in cols else None
                side = _side_of(side_raw, qty_raw)
                desc = _cell(row, cols.get("desc"))

                if side is None or symbol.lower() in _EMPTY or qty_raw is None:
                    label = (side_raw or "").strip() or "unrecognised row"
                    if label.lower() == "dividend" and symbol.lower() not in _EMPTY:
                        dividends.append({
                            "ticker": symbol,
                            "date": _parse_date(_cell(row, cols.get("date")), zone),
                            "description": desc,
                        })
                    ignored[label] += 1
                    continue

                asset = _cell(row, cols.get("asset")).upper() if "asset" in cols else ""
                if _FX_SYMBOL.match(symbol) or asset in ("CASH", "FOREX", "CFD"):
                    ignored["Forex / cash"] += 1
                    continue

                price = _num(_cell(row, cols.get("price")))
                trade_date = _parse_date(_cell(row, cols.get("date")), zone)
                if price is None or trade_date is None:
                    ignored["Missing price or date"] += 1
                    continue

                qty = abs(qty_raw)
                if qty <= QTY_EPS:
                    ignored["Zero quantity"] += 1
                    continue

                commission = _num(_cell(row, cols.get("commission"))) if "commission" in cols else None
                commission = abs(commission) if commission is not None else None
                # Transaction History states its amounts and commission in the
                # account's base currency (AUD) beside a USD price. The gross
                # amount gives the rate, so the commission is brought back to
                # the price's currency, as every other source states it.
                gross = _num(_cell(row, cols.get("gross"))) if "gross" in cols else None
                if commission and gross:
                    rate = abs(qty_raw * price) / abs(gross)
                    if abs(rate - 1) > 0.001:
                        commission *= rate
                currency = (_cell(row, cols.get("currency")).upper() or "USD")
                if currency.lower() in _EMPTY:
                    currency = "USD"

                txid = _cell(row, cols.get("txid")) if "txid" in cols else ""
                acct = _cell(row, acct_idx) if acct_idx is not None else ""
                account = account or acct or None

                # Fingerprint. The broker's own id is best; otherwise the
                # economics of the fill, plus an occurrence counter so two
                # genuinely identical fills in one order stay distinct.
                if txid and txid.lower() not in _EMPTY:
                    fill_key = f"ibkr:tx:{txid}"
                else:
                    base = (f"ibkr:{symbol}|{trade_date}|{side}|"
                            f"{qty:.8f}|{price:.8f}")
                    seen_fingerprints[base] += 1
                    fill_key = f"{base}|{seen_fingerprints[base] - 1}"

                section_fills.append({
                    "fill_key": fill_key,
                    "ticker": symbol,
                    "trade_date": trade_date,
                    "side": side,
                    "qty": qty,
                    "price": price,
                    "commission": commission,
                    "currency": currency,
                    "description": desc,
                    "account": acct or None,
                    "source": "ibkr",
                    # Position order within the file, for replaying same-day
                    # fills in the order the broker listed them.
                    "row": len(section_fills),
                })

        if section_fills:
            fills = section_fills
            break

    orders = _working_orders(sections)
    # A connector paste with no fills in the window still carries positions
    # and orders worth checking, so only a file with none of the three fails.
    if not fills and not (sections.get("Open Positions") or orders):
        raise ImportError_(
            "No Buy or Sell rows found. Expected an IBKR Transaction History "
            "report, an Activity Statement, or a Trades Flex Query export."
        )

    start, end = _period_from_statement(sections)
    # A statement's positions are as at its last day; a connector paste has no
    # period and its positions are live.
    held_as_of = end or date.today().isoformat()
    dates = [f["trade_date"] for f in fills]
    if not start:
        start, end = (min(dates), max(dates)) if dates else (held_as_of, held_as_of)
    if not end:
        end = max(dates)

    return {
        "fills": fills,
        "period": {"start": start, "end": end},
        "account": _account_from_statement(sections, fills) or account,
        "ignored": dict(ignored),
        "dividends": dividends,
        # An Activity Statement also says what the account is worth; a
        # Transaction History report doesn't, hence None rather than 0.
        "portfolio": _portfolio_from_statement(sections, end),
        "holdings": _holdings(sections, held_as_of),
        "working_orders": orders,
    }


# ------------------------------------------------------------- derivation ---

def _wavg(pairs):
    """Weighted average price. pairs = [(qty, price), ...]"""
    total_qty = sum(q for q, _ in pairs)
    if total_qty <= QTY_EPS:
        return None
    return sum(q * p for q, p in pairs) / total_qty


def _sum_commission(fills, fee_schedule=None):
    """Total commission for one side. IBKR states it per fill; if a file omits
    the column we fall back to the IBKR Tiered estimate (fees.py), the same way
    the hand-entry form does."""
    total = 0.0
    for f in fills:
        if f.get("commission") is not None:
            total += abs(f["commission"])
        else:
            total += tiered_commission(f["qty"], f["price"], fee_schedule)
    return total


def _group_positions(fills):
    """Replay a single ticker's fills into successive positions.

    A position runs from the first buy until the share count returns to zero;
    the next buy after that starts a new one. Sells that arrive with nothing
    open (the file's window opened mid-position) collect into a group with no
    buys, which the planner surfaces as a question rather than guessing.
    """
    ordered = sorted(fills, key=lambda f: (f["trade_date"],
                                           0 if f["side"] == BUY else 1,
                                           f.get("row", 0), f["fill_key"]))
    groups, cur = [], None

    def _new():
        return {"buys": [], "sells": [], "qty": 0.0, "oversold": 0.0}

    for f in ordered:
        if cur is None:
            cur = _new()
        if f["side"] == BUY:
            # A buy arriving after the position went short-by-accounting means
            # the earlier sells belonged to shares bought before this window.
            cur["buys"].append(f)
            cur["qty"] += f["qty"]
        else:
            cur["sells"].append(f)
            cur["qty"] -= f["qty"]
        if cur["buys"] and abs(cur["qty"]) <= QTY_EPS:
            groups.append(cur)
            cur = None
        elif cur["qty"] < -QTY_EPS and cur["buys"]:
            # Sold more than this file shows being bought.
            cur["oversold"] = -cur["qty"]
    if cur is not None:
        groups.append(cur)
    return groups


def derive_rows(group, fee_schedule=None, split_partial=True):
    """Turn one position group into the 1–2 trade rows that represent it.

    Flat position   -> one closed row.
    Untouched entry -> one open row.
    Partly sold     -> a closed row for the shares that left plus an open row
                       for what's still held (`split_partial`), with the entry
                       commission apportioned between them. The alternative is
                       a single open row at the reduced size, which is tidier
                       but throws away the realised P/L.
    """
    buys, sells = group["buys"], group["sells"]
    if not buys:
        return []

    bought = sum(f["qty"] for f in buys)
    sold = sum(f["qty"] for f in sells)
    open_qty = bought - sold

    avg_entry = _wavg([(f["qty"], f["price"]) for f in buys])
    entry_fee = _sum_commission(buys, fee_schedule)
    entry_date = min(f["trade_date"] for f in buys)
    currency = buys[0]["currency"]
    description = next((f["description"] for f in buys if f["description"]), "")

    base = {
        "ticker": buys[0]["ticker"],
        "currency": currency,
        "entry_date": entry_date,
        "entry_price": avg_entry,
        "description": description,
    }

    if sold <= QTY_EPS:                       # never sold: one open row
        return [dict(base, slot="open", shares=bought, entry_fee=entry_fee,
                     exit_date=None, exit_price=None, exit_fee=None)]

    avg_exit = _wavg([(f["qty"], f["price"]) for f in sells])
    exit_fee = _sum_commission(sells, fee_schedule)
    exit_date = max(f["trade_date"] for f in sells)

    if open_qty <= QTY_EPS:                   # flat: one closed row
        return [dict(base, slot="closed", shares=bought, entry_fee=entry_fee,
                     exit_date=exit_date, exit_price=avg_exit, exit_fee=exit_fee)]

    if not split_partial:                     # keep it as one shrunken position
        return [dict(base, slot="open", shares=open_qty,
                     entry_fee=entry_fee * open_qty / bought,
                     exit_date=None, exit_price=None, exit_fee=None)]

    return [
        dict(base, slot="closed", shares=sold,
             entry_fee=entry_fee * sold / bought,
             exit_date=exit_date, exit_price=avg_exit, exit_fee=exit_fee),
        dict(base, slot="open", shares=open_qty,
             entry_fee=entry_fee * open_qty / bought,
             exit_date=None, exit_price=None, exit_fee=None),
    ]


# ---------------------------------------------------------------- baseline ---

def _baseline_fills(trade):
    """Synthesise the fills a hand-logged trade row implies.

    Without this, a CSV holding only the *sell* of a position you typed in by
    hand would look like a sale out of nowhere. With it, the row joins the
    ledger as its own opening buy (and closing sell, if it's already closed)
    and the file's fills merge into the same position.
    """
    if not trade.get("shares") or trade.get("entry_price") is None:
        return []
    tid = trade["id"]
    out = [{
        "fill_key": f"manual:{tid}:entry",
        "ticker": trade["ticker"],
        "trade_date": trade.get("entry_date") or "",
        "side": BUY,
        "qty": float(trade["shares"]),
        "price": float(trade["entry_price"]),
        "commission": float(trade["entry_fee"]) if trade.get("entry_fee") is not None else None,
        "currency": (trade.get("currency") or "USD").upper(),
        "description": trade.get("company_name") or "",
        "source": "manual",
        "trade_id": tid,
        "row": -2,
    }]
    if trade.get("exit_date") and trade.get("exit_price") is not None:
        out.append({
            "fill_key": f"manual:{tid}:exit",
            "ticker": trade["ticker"],
            "trade_date": trade["exit_date"],
            "side": SELL,
            "qty": float(trade["shares"]),
            "price": float(trade["exit_price"]),
            "commission": float(trade["exit_fee"]) if trade.get("exit_fee") is not None else None,
            "currency": (trade.get("currency") or "USD").upper(),
            "description": trade.get("company_name") or "",
            "source": "manual",
            "trade_id": tid,
            "row": -1,
        })
    return out


def _qty_close(a, b):
    return abs(a - b) <= max(1e-6, abs(b) * 1e-4)


def _superseding_fills(baseline, file_fills):
    """The file's fills that a baseline is merely a hand-typed summary of.

    A row entered in the evening after the trade describes the same shares the
    CSV will describe next month. Folding in both would double the position, so
    when the file shows the same quantity on the same date the real fills win.
    Returns them (so the row can be adopted rather than duplicated), or [].
    """
    same_day = [f for f in file_fills
                if f["side"] == baseline["side"] and f["trade_date"] == baseline["trade_date"]]
    if not same_day:
        return []
    if not _qty_close(sum(f["qty"] for f in same_day), baseline["qty"]):
        return []
    return same_day


def _same_fill(a, b, day_slack=0):
    if a["trade_date"] != b["trade_date"]:
        if not day_slack:
            return False
        try:
            gap = abs((date.fromisoformat(a["trade_date"])
                       - date.fromisoformat(b["trade_date"])).days)
        except (TypeError, ValueError):
            return False
        if gap > day_slack:
            return False
    return (a["ticker"] == b["ticker"]
            and a["side"] == b["side"] and _qty_close(a["qty"], b["qty"])
            and abs(a["price"] - b["price"]) <= max(0.005, abs(b["price"]) * 1e-4))


def _match_ledger_keys(file_fills, ledger_fills, known_fill_keys):
    """Recognise a fill the ledger already holds under a different fingerprint.

    The same execution can arrive keyed two ways: by the broker's id (the IBKR
    connector, a Flex Query) or by its economics (Transaction History, an
    Activity Statement, which carry no id). Swapping between them would log
    every fill twice. So a file fill whose key is new is matched against the
    ledger's fills — same ticker, day, side, quantity and price — that this
    file doesn't already account for, and if one fits, the fill takes the
    ledger's key and counts as already imported. One ledger fill matches at
    most one file fill, so two genuinely identical fills stay two.

    Same-day matches are taken first; a second pass allows one day either way,
    for fills an older import dated by the statement's Sydney clock rather than
    the New York session (see _ZONE_BY_ABBREV).
    """
    file_keys = {f["fill_key"] for f in file_fills}
    spare = [l for l in ledger_fills
             if l.get("source") == "ibkr" and l["fill_key"] not in file_keys]
    for slack in (0, 1):
        for f in file_fills:
            # A fill matched on the first pass now carries a ledger key, which
            # is known, so it's skipped here on the second.
            if f["fill_key"] in known_fill_keys:
                continue
            for l in spare:
                if _same_fill(f, l, slack):
                    f["fill_key"] = l["fill_key"]
                    spare.remove(l)
                    break

    # Last pass: the same order written two ways. A statement prints an order
    # as one line at its average price; the connector lists each execution. So
    # a file line can be several ledger fills, or several file lines one ledger
    # fill. Either way the file side takes a ledger key and adds nothing.
    for f in file_fills:
        if f["fill_key"] in known_fill_keys:
            continue
        parts = _find_parts(f, spare)
        if parts:
            f["fill_key"] = parts[0]["fill_key"]
            for p in parts:
                spare.remove(p)
    for l in list(spare):
        loose = [f for f in file_fills if f["fill_key"] not in known_fill_keys]
        parts = _find_parts(l, loose)
        if parts:
            for p in parts:
                p["fill_key"] = l["fill_key"]
            spare.remove(l)


# An order rarely fills in more than a handful of executions; the cap keeps the
# subset search trivially small.
_MAX_PARTS = 6


def _days_apart(a, b):
    try:
        return abs((date.fromisoformat(a) - date.fromisoformat(b)).days)
    except (TypeError, ValueError):
        return None


def _sums_to(whole, parts):
    qty = sum(p["qty"] for p in parts)
    if qty <= QTY_EPS or not _qty_close(qty, whole["qty"]):
        return False
    avg = sum(p["qty"] * p["price"] for p in parts) / qty
    return abs(avg - whole["price"]) <= max(0.005, abs(whole["price"]) * 1e-4)


def _find_parts(whole, pool):
    """The fills in `pool` that are `whole` broken into executions, or None.

    Same ticker and side, within a day either way (an older import may have
    dated it by the statement's Sydney clock), quantities summing to the whole
    and their weighted price equal to its price. A single fill is a valid
    answer — that's the same execution recorded twice.
    """
    cands = [p for p in pool
             if p is not whole and p["ticker"] == whole["ticker"]
             and p["side"] == whole["side"]
             and (_days_apart(p["trade_date"], whole["trade_date"]) or 0) <= 1
             and p["qty"] <= whole["qty"] + QTY_EPS]
    # Same-day pieces first, so a combination is found on the right day
    # before one that reaches across.
    cands.sort(key=lambda p: (p["trade_date"] != whole["trade_date"], -p["qty"]))
    cands = cands[:12]
    for n in range(1, min(len(cands), _MAX_PARTS) + 1):
        for combo in itertools.combinations(cands, n):
            if _sums_to(whole, combo):
                return list(combo)
    return None


def _ledger_duplicates(ledger_fills):
    """Ledger fills that record an order the ledger already holds another way.

    Before the last pass of `_match_ledger_keys` existed, a statement's
    one-line order and the connector's executions of it both went in, and the
    position doubled. This finds those leftovers so the plan can drop them:
    a fill that equals the sum of other fills, imported at a *different* time
    (one file never carries both shapes, so fills that came in together are
    genuinely separate). The executions are kept and the summary line goes;
    for a one-to-one repeat, the later import goes. Returns fill keys.
    """
    fills = [f for f in ledger_fills
             if f.get("source") == "ibkr" and f.get("imported_at")]
    # Biggest first so an order line is tested before its pieces; among equals
    # the later import first, so that's the one dropped.
    fills.sort(key=lambda f: f["imported_at"], reverse=True)
    fills.sort(key=lambda f: -f["qty"])
    drop, used = set(), set()
    for whole in fills:
        if whole["fill_key"] in used:
            continue
        pool = [f for f in fills
                if f["fill_key"] not in drop and f["fill_key"] != whole["fill_key"]
                and f["imported_at"] != whole["imported_at"]]
        parts = _find_parts(whole, pool)
        if parts:
            drop.add(whole["fill_key"])
            used.update(p["fill_key"] for p in parts)
    return drop


# ----------------------------------------------------------------- planner ---

_COMPARE_FIELDS = [
    ("entry_date", None), ("entry_price", 6), ("shares", 8), ("entry_fee", 6),
    ("exit_date", None), ("exit_price", 6), ("exit_fee", 6),
]


def _rounded(value, digits):
    if value is None:
        return None
    if digits is None:
        return value
    return round(float(value), digits)


def _diff(current, derived):
    """Field-by-field difference between the stored row and the derived one."""
    out = {}
    for field, digits in _COMPARE_FIELDS:
        was = _rounded(current.get(field) if current else None, digits)
        now = _rounded(derived.get(field), digits)
        if was in ("", None) and now in ("", None):
            continue
        if was != now:
            out[field] = {"was": was, "now": now}
    return out


def build_plan(parsed, existing_trades, known_fill_keys, fee_schedule=None,
               resolutions=None):
    """Work out what this file would change, without changing anything.

    `existing_trades` is every row of `trades` (dicts) with a `fill_count`;
    `known_fill_keys` is every fingerprint already in the ledger. `resolutions`
    maps an action key to the choice a human made about it last time round, so
    the same plan can be rebuilt on apply with the questions answered.
    """
    resolutions = resolutions or {}
    file_fills = parsed["fills"]
    period = parsed["period"]

    # Duplicates an older import left in the ledger come out first. Their keys
    # stop counting as known, so a file line that *is* one of them gets matched
    # again — to the copy that stays.
    all_ledger = parsed.get("ledger_fills", [])
    dupes = _ledger_duplicates(all_ledger)
    ledger_fills = [f for f in all_ledger if f["fill_key"] not in dupes]
    known_fill_keys = set(known_fill_keys) - dupes
    dupes_by_ticker = defaultdict(list)
    for f in all_ledger:
        if f["fill_key"] in dupes:
            dupes_by_ticker[f["ticker"]].append(f)

    _match_ledger_keys(file_fills, ledger_fills, known_fill_keys)

    by_ticker = defaultdict(list)
    for f in file_fills:
        by_ticker[f["ticker"]].append(f)

    trades_by_ticker = defaultdict(list)
    trade_index = {}
    by_import_key = defaultdict(list)
    for t in existing_trades:
        trades_by_ticker[(t.get("ticker") or "").upper()].append(t)
        trade_index[t["id"]] = t
        if t.get("import_key"):
            by_import_key[t["import_key"]].append(t)

    # Fills already in the ledger, so a group can be rebuilt from the union.
    ledger_by_ticker = defaultdict(list)
    for f in ledger_fills:
        ledger_by_ticker[f["ticker"]].append(f)

    actions = []
    # A ticker whose only news is a duplicate in the ledger still needs
    # planning, or the doubled row would never be put right.
    for ticker in sorted(set(by_ticker) | set(dupes_by_ticker)):
        new_fills = [f for f in by_ticker[ticker] if f["fill_key"] not in known_fill_keys]
        ledger = ledger_by_ticker.get(ticker, [])
        ledger_keys = {f["fill_key"] for f in ledger}

        # Union: what's already recorded, plus what this file adds.
        union = list(ledger) + [f for f in by_ticker[ticker] if f["fill_key"] not in ledger_keys]

        # Hand-logged rows that have no fills of their own join as baselines,
        # unless the file plainly contains the very fills they stand for.
        for t in trades_by_ticker.get(ticker, []):
            # A row with fills, or one the importer created, is already spoken
            # for. The second test matters for the open half of a split: its
            # fills hang off the *other* half, so it looks fill-less while being
            # fully accounted for, and a baseline would double the position.
            if t.get("fill_count") or t.get("import_key"):
                continue
            for b in _baseline_fills(t):
                superseding = _superseding_fills(b, by_ticker[ticker])
                if superseding:
                    # The file describes the very fills this row was typed from.
                    # Drop the baseline so the position isn't doubled, but mark
                    # the fills as belonging to the row — otherwise the position
                    # would look brand new and get logged a second time.
                    for f in superseding:
                        f.setdefault("adopt_trade_id", t["id"])
                    continue
                union.append(b)

        if not new_fills and ticker not in dupes_by_ticker:
            # Everything here is already recorded — nothing to do for this ticker.
            actions.append({
                "key": f"{ticker}:settled",
                "ticker": ticker,
                "action": "skip",
                "reason": "Already imported — every fill in this file is already logged.",
                "new_fill_count": 0,
                "fills": [],
            })
            continue

        for idx, group in enumerate(_group_positions(union)):
            group_new = [f for f in (group["buys"] + group["sells"])
                         if f["fill_key"] not in known_fill_keys and f["source"] == "ibkr"]
            if not group_new and not _touches(group, dupes_by_ticker.get(ticker)):
                continue  # this position predates the file's new rows

            key = f"{ticker}:{idx}"
            choice = resolutions.get(key) or {}
            actions.append(_plan_group(ticker, key, group, group_new, choice,
                                       fee_schedule, period, trade_index,
                                       by_import_key))

    # A skip row per ticker is noise when something else on that ticker moved.
    moved = {a["ticker"] for a in actions if a["action"] != "skip"}
    actions = [a for a in actions if a["action"] != "skip" or a["ticker"] not in moved]

    for a in actions:
        extra = dupes_by_ticker.get(a["ticker"])
        if extra and a["action"] in ("create", "update"):
            a["reason"] += (f" Drops {len(extra)} duplicate fill(s): the same order was on "
                            f"file twice, once per execution and once as the statement's "
                            f"single line.")

    return {
        "period": period,
        "account": parsed.get("account"),
        "portfolio": parsed.get("portfolio"),
        "fills_in_file": len(file_fills),
        "fills_new": len([f for f in file_fills if f["fill_key"] not in known_fill_keys]),
        "fills_known": len([f for f in file_fills if f["fill_key"] in known_fill_keys]),
        "ignored": parsed.get("ignored", {}),
        "notices": _notices(parsed, existing_trades),
        "actions": actions,
        "needs_input": [a["key"] for a in actions if a["action"] == "ambiguous"],
        "holdings_check": _holdings_check(parsed, actions, existing_trades, trade_index),
        "working_orders": parsed.get("working_orders") or [],
        "ledger_dupes": [{"ticker": f["ticker"], "date": f["trade_date"],
                          "side": f["side"], "qty": f["qty"], "price": f["price"]}
                         for t in sorted(dupes_by_ticker) for f in dupes_by_ticker[t]],
        "_dupe_keys": {t: [f["fill_key"] for f in fs] for t, fs in dupes_by_ticker.items()},
    }


def _touches(group, dropped):
    """Did any of `dropped` sit inside this position's run of dates?"""
    if not dropped:
        return False
    fills = group["buys"] + group["sells"]
    lo = min(f["trade_date"] for f in fills)
    still_open = not group["buys"] or group["qty"] > QTY_EPS
    hi = "9999-12-31" if still_open else max(f["trade_date"] for f in fills)
    for d in dropped:
        day = d["trade_date"]
        if lo <= day <= hi or (_days_apart(day, lo) or 9) <= 1 \
                or (_days_apart(day, hi) or 9) <= 1:
            return True
    return False


# Positions are stated to 4 decimal places; anything finer is rounding.
_HOLDING_EPS = 5e-5


def _holdings_check(parsed, actions, existing_trades, trade_index):
    """Will Horizon's open positions match the broker's once this is applied?

    The broker's positions are live (connector) or as at the statement's last
    day, while the trade window can miss fills — a buy older than 90 days, an
    import skipped for months, a fill too fresh for the statement. Comparing
    share counts catches every one of those without having to know which.
    Tickers with Horizon activity after a statement's date are left out: the
    statement is simply older than the log there.
    """
    holdings = parsed.get("holdings")
    if not holdings:
        return None
    as_of = holdings["as_of"]

    open_shares = defaultdict(float)
    newer = set()
    for t in existing_trades:
        ticker = (t.get("ticker") or "").upper()
        if not t.get("exit_date"):
            open_shares[ticker] += float(t.get("shares") or 0)
        if max(t.get("entry_date") or "", t.get("exit_date") or "") > as_of:
            newer.add(ticker)
    for f in parsed.get("ledger_fills", []):
        if (f.get("trade_date") or "") > as_of:
            newer.add(f["ticker"])

    # What Apply will do: each create/update replaces the open rows it owns
    # with the open rows it derives. Unanswered questions change nothing yet.
    pending = set()
    for a in actions:
        if a["action"] == "ambiguous":
            pending.add(a["ticker"])
        if a["action"] not in ("create", "update"):
            continue
        for tid in a.get("trade_ids", []):
            t = trade_index.get(tid)
            if t and not t.get("exit_date"):
                open_shares[a["ticker"]] -= float(t.get("shares") or 0)
        for target in a.get("targets", []):
            d = target["derived"]
            if not d.get("exit_date"):
                open_shares[a["ticker"]] += d.get("shares") or 0

    broker = holdings["positions"]
    mismatches = []
    for ticker in sorted(set(broker) | {k for k, v in open_shares.items() if v > _HOLDING_EPS}):
        if ticker in newer:
            continue
        want, have = broker.get(ticker, 0.0), max(open_shares.get(ticker, 0.0), 0.0)
        if abs(want - have) > _HOLDING_EPS:
            mismatches.append({
                "ticker": ticker,
                "broker": round(want, 6),
                "horizon": round(have, 6),
                "pending_answer": ticker in pending,
            })
    return {"as_of": as_of, "checked": len(broker), "mismatches": mismatches}


def position_key(ticker, group):
    """Stable name for a position: the ticker plus the date it was opened.

    Written onto both the trade rows and their fills, so a position that became
    *two* rows (a partial sale split into a closed and an open half) can still be
    found as one thing next time a CSV lands.
    """
    if group["buys"]:
        return f"{ticker}|{min(f['trade_date'] for f in group['buys'])}"
    return f"{ticker}|sell|{min(f['trade_date'] for f in group['sells'])}"


def _plan_group(ticker, key, group, group_new, choice, fee_schedule, period,
                trade_index, by_import_key):
    """Decide what one position group means for the trade log."""
    pkey = position_key(ticker, group)

    # Rows this position already owns: whatever its fills point at, plus
    # anything still carrying the position key (the split's other half, whose
    # fills all hang off the primary row).
    linked = []
    for f in group["buys"] + group["sells"]:
        for tid in (f.get("trade_id"), f.get("adopt_trade_id")):
            if tid is not None and tid not in linked:
                linked.append(tid)
    for t in by_import_key.get(pkey, []):
        if t["id"] not in linked:
            linked.append(t["id"])

    fills_view = [{
        "date": f["trade_date"], "side": f["side"], "qty": f["qty"],
        "price": f["price"], "commission": f.get("commission"),
        "known": f["fill_key"] not in {n["fill_key"] for n in group_new},
        "source": f["source"],
    } for f in sorted(group["buys"] + group["sells"],
                      key=lambda f: (f["trade_date"], 0 if f["side"] == BUY else 1))]

    base = {
        "key": key,
        "ticker": ticker,
        "position_key": pkey,
        "new_fill_count": len(group_new),
        "fills": fills_view,
        "trade_ids": linked,
        # Raw fills for the writer. Stripped before the plan goes over the wire
        # (see strip_internals) — apply rebuilds the plan server-side rather
        # than trusting numbers that made a round trip through the browser.
        "_fills": group["buys"] + group["sells"],
    }

    # --- a sale with no position behind it -------------------------------
    if not group["buys"]:
        sold = sum(f["qty"] for f in group["sells"])
        first_sell = min(f["trade_date"] for f in group["sells"])
        if choice.get("mode") == "entry" and choice.get("entry_price"):
            synthetic = {
                "fill_key": f"resolved:{key}:entry",
                "ticker": ticker, "side": BUY, "qty": sold,
                "price": float(choice["entry_price"]),
                "trade_date": choice.get("entry_date") or first_sell,
                "commission": None,
                "currency": group["sells"][0]["currency"],
                "description": group["sells"][0]["description"],
                "source": "resolved", "row": -3,
            }
            filled = {"buys": [synthetic], "sells": group["sells"], "qty": 0.0}
            rows = derive_rows(filled, fee_schedule)
            return dict(base, action="create", reason="Entry supplied by you.",
                        targets=[{"slot": r["slot"], "trade_id": None,
                                  "derived": _public(r), "diff": _diff(None, r)}
                                 for r in rows],
                        _fills=[synthetic] + group["sells"])
        if choice.get("mode") == "ignore":
            return dict(base, action="skip",
                        reason="You chose to leave this sale out of the log.")
        return dict(
            base, action="ambiguous", question="orphan_sell",
            reason=(f"{ticker}: {_fmt_qty(sold)} shares sold on {first_sell}, but this "
                    f"file has no matching buy and there's no open {ticker} position "
                    f"in Horizon. The shares were bought before "
                    f"{period.get('start') or 'this window'}."),
            options=[
                {"mode": "entry", "label": "Enter what you paid",
                 "detail": "Give the entry date and average price; the round trip gets logged in full.",
                 "needs": ["entry_date", "entry_price"], "recommended": True},
                {"mode": "ignore", "label": "Leave it out",
                 "detail": "No row is created. Re-run with a wider CSV and the buy will fill itself in."},
            ],
            suggestion={"entry_date": None, "entry_price": None},
        )

    # --- more sold than this window bought -------------------------------
    if group.get("oversold", 0) > QTY_EPS and choice.get("mode") != "as_is":
        return dict(
            base, action="ambiguous", question="oversold",
            reason=(f"{ticker}: the sells here exceed the buys by "
                    f"{_fmt_qty(group['oversold'])} shares, so part of the position "
                    f"was opened before this file starts."),
            options=[
                {"mode": "as_is", "label": "Log what's in the file",
                 "detail": "Records the buys and sells present; the missing shares are ignored.",
                 "recommended": True},
                {"mode": "ignore", "label": "Skip this position",
                 "detail": "Leave it alone and import a longer CSV instead."},
            ],
        )
    if choice.get("mode") == "ignore":
        return dict(base, action="skip", reason="Skipped at your request.")

    # --- a partial sale needs a shape ------------------------------------
    bought = sum(f["qty"] for f in group["buys"])
    sold = sum(f["qty"] for f in group["sells"])
    partial = sold > QTY_EPS and (bought - sold) > QTY_EPS
    split = choice.get("mode") != "reduce"

    rows = derive_rows(group, fee_schedule, split_partial=split)
    if not rows:
        return dict(base, action="skip", reason="Nothing to record.")

    # --- line the derived rows up with the rows already in the log -------
    targets, used = [], set()
    for r in rows:
        match = _match_row(r, linked, used, trade_index)
        if match is not None:
            used.add(match["id"])
        targets.append({
            "slot": r["slot"],
            "trade_id": match["id"] if match else None,
            "derived": _public(r),
            "diff": _diff(match, r),
        })

    orphaned = [tid for tid in linked if tid not in used]
    changed = any(t["diff"] or t["trade_id"] is None for t in targets)

    action = "create" if all(t["trade_id"] is None for t in targets) else (
        "update" if changed else "skip")
    reason = _reason_for(action, ticker, group, partial, split, orphaned)

    out = dict(base, action=action, reason=reason, targets=targets,
               orphaned_trade_ids=orphaned)
    if action == "skip" and group_new:
        # The row is right but the fills behind it aren't on file (a row whose
        # ledger was lost to a delete, say). Apply files them, so the next
        # import stops calling them new.
        out["files_only"] = True
        out["reason"] = (f"Already matches what's logged, but {len(group_new)} fill(s) "
                         f"behind it weren't on file. Apply records them; the row "
                         f"doesn't change.")
    if partial:
        out["question"] = "partial_exit"
        out["options"] = [
            {"mode": "split", "label": "Split it",
             "detail": "A closed row for the shares sold (keeping the realised P/L) "
                       "plus an open row for what you still hold.",
             "recommended": True, "selected": split},
            {"mode": "reduce", "label": "Just shrink the position",
             "detail": "One open row at the smaller size. The realised P/L isn't logged.",
             "selected": not split},
        ]
    return out


def _match_row(derived, linked_ids, used, trade_index):
    """Which existing trade row, if any, this derived row should overwrite.

    Prefer a row whose open/closed state already matches the derived one — that
    keeps a split's open half on the row that was open — then fall back to any
    unused linked row.
    """
    for tid in linked_ids:
        row = trade_index.get(tid)
        if tid in used or row is None:
            continue
        if (derived["slot"] == "open") == (not row.get("exit_date")):
            return row
    for tid in linked_ids:
        row = trade_index.get(tid)
        if tid not in used and row is not None:
            return row
    return None


def _reason_for(action, ticker, group, partial, split, orphaned):
    n_buy = len(group["buys"])
    n_sell = len(group["sells"])
    if action == "create":
        if n_sell:
            return f"New round trip: {n_buy} buy fill(s), {n_sell} sell fill(s)."
        return f"New position from {n_buy} buy fill(s)."
    if action == "skip":
        return "Already matches what's logged."
    bits = []
    if n_sell and not partial:
        bits.append("closes the position")
    elif partial:
        bits.append("partly sold" + (" — splitting into a closed and an open row" if split else ""))
    if n_buy > 1:
        bits.append("entry re-averaged across the added fills")
    if orphaned:
        bits.append(f"{len(orphaned)} existing row(s) folded in")
    return f"Updates the logged {ticker} position: " + ", ".join(bits or ["figures refreshed"]) + "."


def _public(row):
    """The derived row as the UI and the writer both want it."""
    return {
        "ticker": row["ticker"],
        "currency": row["currency"],
        "entry_date": row["entry_date"],
        "entry_price": _rounded(row["entry_price"], 6),
        "shares": _rounded(row["shares"], 8),
        "entry_fee": _rounded(row["entry_fee"], 6),
        "exit_date": row.get("exit_date"),
        "exit_price": _rounded(row.get("exit_price"), 6),
        "exit_fee": _rounded(row.get("exit_fee"), 6),
        "company_name": _clean_name(row.get("description")),
    }


def _clean_name(desc):
    """IBKR descriptions are shouty and occasionally carry the class suffix."""
    if not desc:
        return ""
    return re.sub(r"\s+", " ", desc).strip()


def _fmt_qty(q):
    return f"{q:.4f}".rstrip("0").rstrip(".")


def strip_internals(plan):
    """A JSON-safe copy of the plan: the raw fill objects the writer needs are
    of no use to the browser and shouldn't be trusted coming back from it."""
    out = {k: v for k, v in plan.items() if not k.startswith("_")}
    out["actions"] = [{k: v for k, v in a.items() if not k.startswith("_")}
                      for a in plan["actions"]]
    return out


def _notices(parsed, existing_trades):
    """Context worth showing but not acting on."""
    out = []
    held = {(t.get("ticker") or "").upper() for t in existing_trades if not t.get("exit_date")}
    traded = {f["ticker"] for f in parsed["fills"]}
    for d in parsed.get("dividends", []):
        where = "" if d["ticker"] in held or d["ticker"] in traded else \
                " — no position on file, so you may be holding it outside Horizon"
        out.append(f"{d['ticker']}: dividend on {d['date'] or 'an unknown date'}{where}. "
                   f"Dividends aren't part of the trade log.")
    return out
