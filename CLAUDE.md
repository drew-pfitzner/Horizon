# Horizon — Investment Research & Trading Dashboard

Local web app for consolidated research, valuation, trading, and smart money tracking. Access from Mac or iPhone via Tailscale.

## Quick Start

**Local development (Mac/Linux):**
```bash
cd Horizon
source venv/bin/activate
python app.py
# Open http://localhost:5001
```

**Docker (Mac/Linux/Windows):**
```bash
cd Horizon
bash install.sh          # First time: builds image, starts container
# Open http://localhost:5001
bash update.sh           # After code changes: rebuild + restart
```

**Windows Docker:**
```powershell
cd Horizon
.\Install-Horizon.ps1    # First time
.\Update-Horizon.ps1     # After updates
```

**Via Tailscale**: Once running, access from any device via your Tailscale IP (e.g., http://100.xx.x.xx:5001).

---

## Your Workflow

1. **Market Check** (daily) — 6 indicators (Fed, VIX, RSI, Stochastic, S5FI, Fear/Greed) → outputs CAN TRADE? + position size %. **Fetch live data** fills all six from public sources; optional auto-fill does it on a schedule (see *Live market data*).
2. **Research** (as needed) — Checklist (fundamentals + technicals) → Valuation → Smart money lookup → Label (Candidate / Written off, set by Prefill)
3. **Trades** (when it happens) — Log entries/exits → System auto-calculates ROI, win/loss, performance
4. **Smart Money** (reference) — Search by ticker (who holds it, %) or guru (full portfolio)

---

## Tech Stack

- **Backend**: Flask (Python)
- **Frontend**: Vue 3.5.13 + Vue Router 4.5.0, pinned prod builds served from
  `static/js/vendor/` (no CDN). See *Design system & app frame*.
- **Databases**: 
  - `horizon.db` — your journal, research, trades, valuations
  - `smart_money.db` (imported) — guru holdings from SEC 13F filings
- **Deployment**: Local only (Tailscale for mobile access)

---

## Architecture

**Endpoints** (all in `routes/`)
- `/api/market-check` — Daily market gate input/output
- `/api/research` — Research checklist, valuation, smart money lookups
- `/api/trades` — Trade logging, performance tracking
- `/api/trades/import` — CSV preview/apply for the broker import
- `/api/smart-money` — Guru + ticker search (queries smart_money.db), 13F update + weekly schedule
- `/api/market-data` — Live indicator snapshot, S5FI rebuild, market-check auto-fill schedule
- `/api/research-import` — Terry PDF preview/apply, Waiting-for-Confirm list + confirm, weekly Prefill schedule/run (step 8)
- `/api/backtest/results` — the last `backtest.py run` (read-only; the page is `/#/backtest`, linked from Alerts)
- `/api/valuation` — Equity multiple calculator (inputs: 5yr ROE, payout ratio, equity, shares; outputs: valuation + discount %)

**Components** (Vue.js in `static/js/views/`)
- Home, Market Check, Research (+ ResearchImport), Valuation, Trades (+ TradeImport), Alerts, Smart Money, Settings
- Each has forms + real-time preview; results stored to horizon.db

**Database** (`db.py`)
- Schema: market_check, researched_stocks, valuations, trades, trade_fills (the
  broker-fill ledger the CSV import derives positions from), trade_imports
- All via SQLite; no external dependencies

---

## Key Features

### Home
The daily glance (§9.3). Nothing on it is typed in. Every number is read from
the tab that owns it, and every card is a way through to that tab.

- **Gate banner**: tone icon badge (green check / amber warn / red stop / grey
  clock), headline, then risk · A$/lot · cap. It also holds a **next alert** box
  from `/api/alerts/settings` → `next_check_at` / `next_check_mode` (see below),
  saying whether the slot runs before or after the close, or that push alerts
  are off.
- **Tiles**:
  - **Invested**: a ring against the 40–60% band. Open trades' cost × fx ÷
    portfolio, with `bandNote` text such as "8 pts under band".
  - **Positions · lots**: open trades, and lots at today's lot % via `lotsFor`.
  - **Avg ROI** and **Return on capital**: both from `/api/trades/performance`
    (`avg_roi`, `return_on_capital`). Avg ROI is per trade, so it measures the
    method. ROC is money-weighted for the year, so it measures the account.
- **Recent alerts**: the last 5 BUY/ADD/SELL from `/api/alerts/log` that were
  actually sent (`ok = 0` rows are dropped). Each row has an action pill
  (BUY green, ADD blue, SELL red, EXIT amber) and a provisional pill.
- **Data freshness**: Terry import (age of the newest PDF applied, from
  `/api/research-import/info`, plus the Waiting-for-Confirm count; taps through
  to Research → Import), 13F age pill (green ≤8 days, amber ≤15, red after —
  Terry uses the same bands) plus the weekly auto-update state.
- **Technicals**: rule cards, collapsed by default (`horizon.home.rulesOpen`).

One parallel batch on mount; each call may fail on its own; no price fetches.
Not built yet:
- Today's actions with Done ticks, and the Account vs SPY chart (later steps).

### Market Check
- 6 indicators once per day → get YES/NO to trade + position size %
- **Fetch live data** button fills all six; or turn on the daily auto-fill in Settings
- Persists for the day; update if changed
- Notes field for context
- **Lot % by account size** (`lot_pct()` in `routes/market_check.py`, read by
  `compute_gate`): the risk level picks a column, the stored `portfolio` value
  picks the table — under 20,000 (AUD) LOW/MED/HIGH = 2 / 1.5 / 1%, at or above
  it 1 / 0.75 / 0.5%. An unset (0) portfolio sizes as small. The % is stamped on
  the day's row when it's saved, so a NAV change crossing 20k shows from the next
  save. Cap stays `max_position_pct` (5%).

### Research
- **Edit view, numbered sections (§9.4)**:
  1. Prefill
  2. Checklist: score meter, Quality rows (7 of 10, no veto) with Value/Swing,
     smart money
  3. Valuation
  4. Label: Candidate / Written off seg + notes

  A sticky **action bar** shows the live verdict (CANDIDATE / WRITTEN OFF, plus
  Value/Swing) with Discard / Confirm. On phone it sits above the tab bar.
- **`/research?ticker=X`** (what the top-bar search pushes) opens that ticker's
  latest entry, or a new form prefilled with it, then clears the query.
- Checklist template (fundamentals + technicals)
- **Valuation calculator**: Enter 5yr ROE, payout ratio (%), required return → get valuation, equity multiplier, over/undervalued %
  - Uses equity multiple method (no discounted cash flow)
  - MOS (10% margin of safety) for conservative valuation
  - Shows average/median/MOS across 5 years
- Smart money lookup (which gurus hold, %, QoQ changes)
- **Label (spec §1, `labels.py`)**: the `decision` column now holds
  `CANDIDATE` / `WRITTEN_OFF`. Prefill sets it (`/api/prefill` returns
  `quality_score` + `label`: at least 7 of 10 fundamentals and no veto —
  negative equity, median ROE > 50%, financial SIC); the seg overrides it.
  `init_db` maps the old words on every boot (TRADE/INVEST → Candidate,
  NO_ACTION/NULL → Written off), and `labels.is_candidate` still accepts them.
- **Import tab** (`ResearchImport.js`, `?tab=import`): Terry's PDFs → Prefill →
  Waiting for Confirm. See *Research automation* below.
- Candidates feed the Alerts Buy list automatically (no watch button). The list's
  Price column is Value/Swing at the valuation's price; alerts re-decide it daily
  from the close.

### Trades
- **Open positions as cards (§9.5)**, largest first. Each card shows lots at
  today's lot %, "X% of 5%", a meter toward the cap (amber over it), and shares @
  price. Click a card to edit it; Delete is in the edit modal. Closed trades stay
  a table.
- Log entry (ticker, date, price, shares)
- Log exit → auto-calculates ROI, P&L, win/loss
- View historical trades + monthly performance
- **Import** tab: choose (or drop) an IBKR CSV and the log updates itself (see
  *Importing from the broker* below)

### Smart Money
- Search by ticker → see all gurus holding, weights, QoQ changes
- Search by guru name → see full portfolio (47 holdings)
- Top holdings across all gurus
- Color-coded: green=new/increased, red=decreased/exited, yellow=5%+ weight

---

## Design Principles

- **Research is async** — research stocks anytime; only *trade* when market gate = YES
- **Smart money is validation, not a gate** — can trade stocks with no guru holdings
- **No external APIs** — no keys, no accounts, no paid feeds. The indicator fetch uses only public endpoints (FRED, Yahoo, CNN); everything else is local.
- **Tailscale for privacy** — no public internet exposure

---

## Development Workflow

**Quick iteration (local venv):**
```bash
source venv/bin/activate
python app.py
# Edit code → browser refresh (auto-reload on debug=True)
# Static assets (.js/.css) reload instantly
```

**Production (Docker):**
```bash
git add . && git commit -m "msg"
bash update.sh           # Rebuilds image, restarts container, ./data/ preserved
# Or on Windows: .\Update-Horizon.ps1
```

**Inspect container:**
```bash
docker compose logs -f          # Stream logs
docker compose exec horizon bash # Shell into running container
docker compose down             # Stop
```

**Share with others:** Push to repo, they run `install.sh` or `Install-Horizon.ps1` on their machine.

## Implementation Notes

- **Background jobs:** `sm_job.py` spawns `python cli.py update` in a thread inside `smart_money/`, streams stdout to a ring buffer (max 200 lines), exposed via `/api/smart-money/update/status`
- **Vendored smart_money:** The smart_money ETL package lives at `Horizon/smart_money/` (vendored, not a sibling repo). Its `smart_money/config.py` honors `SMART_MONEY_DB_PATH` / `SMART_MONEY_DATA_DIR` env vars so the ETL writes to the same DB Flask reads from
- **Data paths:** All DB/config paths accept env vars (`HORIZON_DB_PATH`, `SMART_MONEY_DB_PATH`, `SMART_MONEY_DIR`) for flexibility between dev/Docker
- **Docker context:** Build context is `Horizon/` itself; single `requirements.txt` installs both Horizon and smart_money deps
- **Flask debug:** Set `FLASK_DEBUG=0` in Docker so auto-reloader doesn't kill background threads; defaults to `1` (true) locally
- **Schedulers:** five daemon threads, all started in `app.py` behind the `WERKZEUG_RUN_MAIN` guard so the dev reloader doesn't double them — `alert_job` (daily signal check + before-close follow-up, on the NYSE calendar), `sm_job` (weekly 13F update), `market_data_job` (daily market-check fill), `prefill_job` (weekly research Prefill), `update_job` (nightly app update). Each wakes at most hourly so a settings change lands without waiting out the full interval, and each catches up on boot if the box was off through its slot. Only the alert slots are NYSE-relative; the other four run on the **device's clock** (`update_job._zone()`: `HORIZON_TZ`, Sydney in compose), and Settings labels each time with that zone. `fmtDateTime` shows any offset-bearing stamp on the viewer's clock.
- **Alert boot catch-up is for missed slots only** (`alert_job.missed_slot`): `run_checks` stamps `alert_last_run_at`; on boot a check runs only if the latest check slot (`alert_schedule.prev_slot`, follow-ups excluded) passed after that stamp. Before Dec 2026 every restart (2am auto-update, Windows reboot) ran a full check: pushes at odd hours, and the real slot then had nothing new to say. No stamp → baseline, no run.
- **Alerts watch lists are derived** (`watch_sync.sync()`, run on every list read, check and "Signal now"): open trades → Held (kind from strategy), latest *confirmed* research per ticker labelled Candidate → Buy (rows with `confirmed = 0` are ignored here and in `research_state()`), skipping research older than `alert_research_max_months` (default 6, 0 = no limit; set on the Alerts tab). Nothing is added/removed by hand. Dropped tickers are soft-deleted; one that returns after more than 7 days has its watermark cleared so it re-arms instead of pushing an old catch-up signal.
- **Alerts dedupe:** each watch carries a `last_checked_bar` watermark; a ticker with a NULL watermark is *armed* at the current bar and fires nothing (no stale back-fill). Removing a watch is therefore a **soft delete** (`active = 0`) — a hard delete dropped the watermark, so remove/re-add re-armed the ticker and swallowed the signal in progress. Re-adding revives the same row.
- **Alerts catch-up window** (`alert_catchup_days`, default 2, set on the Alerts settings card): for boxes that aren't on 24/7. The boot run already evaluates every bar past the watermark, but unbounded that means a machine off for a month pushes a month-old edge. A signal more than N **US business days** older than the latest completed bar is logged as `stale` and skipped, and the watermark still advances so it never resurfaces. Weekends don't age a signal — a Friday close is one business day old on Monday, which is the case this exists for; market holidays do count (erring toward "too old" beats pushing something you can't act on). `0` = only the most recent completed bar. A catch-up push that isn't from the latest bar carries `· from Fri 11 Sep close` in the body so it can't be read as today's.
- **Alert timing (spec §5, `alert_schedule.py`)**: Settings → Alert Notifications → **When** = Before close / After close / Auto (`alert_when`), **Offset** minutes from the close (`alert_offset_min`, default 15, 1–120), **Usually up by** (`alert_up_by`, device-local, default 07:00, Auto only). Every slot is the NYSE close in America/New_York ± offset, from `market_calendar.py`, so DST on both sides is zoneinfo's job. Auto picks *before* when close − offset on the device clock (`HORIZON_TZ`/`TZ`, else `/etc/localtime`'s IANA name — a bare `astimezone()` offset froze DST) is at or after up-by; in Sydney that's before the close Nov–Mar (close 08:00) and after it in winter (06:00). Until `alert_when` is saved, the legacy `alert_check_time` seeds it (< 16:00 → before). `GET /api/alerts/timing-preview` gives the next slot for unsaved values; Settings shows "Mon 30 Nov, 7:45 am Sydney (before close)" (`fmtNextAlert`).
- **NYSE calendar (`market_calendar.py`)**: a per-year table of holidays and 13:00 early closes (2025–2028). **Extend it each year**; a missing year falls back to weekdays-only and the job log says so. No runs on holidays; an early-close day's slots and `_completed_bars` use 13:00. The catch-up window still counts holidays as business days (unchanged).
- **Before close** (`provisional` slot): `run_checks(provisional=True)` also evaluates today's still-open bar at its live price (`_check_open_bar`); those items are tagged `(provisional)` and logged with `alert_log.provisional = 1`. The watermark stays at the last *completed* bar. A **follow-up** slot at close + offset runs `run_followup()`: it settles each unsettled provisional row (`alert_log.followup` = `held` / `faded` / `expired`) and sends one short "did not hold" message only if something faded, moving no watermark and sending no new signal. If the box missed the follow-up, the next normal run includes the "did not hold" line instead (said once). On the next slot a held signal is found by `_already_sent` and not resent; one that formed only at the close goes out as a catch-up tagged `from <day> close`. Boot catch-up and "Check now" never run provisionally. Caveat: the volume filter compares a partial day's volume with the 10-bar MA, so it under-reads intraday.
- **One push per run** (`notify.push_summary`): every action is one line of a single ntfy message, e.g. `BUY MNST US$105 · ADD NFLX lot 3 (US$105, 0.5% room) · SELL DECK 2 lots +6.1%`. `alert_job._summary_context` supplies the lot (latest market check × stored portfolio, converted to `lot_currency`: `USD` by default or `BASE` = the portfolio's currency, Settings → Position Sizing; no FX rate → base currency). The same setting drives the gate pill, Home banner and Market Check via `utils.lotAmount`, each open position's % of portfolio (cost × `fx_rates`) and weighted entry; anything unknown is just left out. Title `Horizon: N actions` (+ `(before close)`), priority 4 if a SELL/EXIT is in it. Each action is still its own `alert_log` row with the push's outcome, so dedupe and the bell are unchanged; a failed push holds the watermark of every ticker with a closed-bar action in it. Quiet run: nothing, unless `alert_all_quiet` is on (scheduled slots only, never boot/Check now). **Tap** opens `<ntfy_click_url>/#/alerts` via ntfy's `Click` header (set the Tailscale address in Settings).
- **Alerts never double-send:** beyond the watermark, every push is checked against `alert_log` for an existing `ok = 1` row on the same (ticker, `bar_date`, `signal_dir`). The watermark normally makes a repeat impossible, but it can be lost — watch_sync clears it when a dropped ticker returns after a week, a restored backup can be behind — and `alert_log` is the record of what the phone actually received, so it gets the last word.
- **Signal engine (spec §3/§4, step 5; `signals.py`; mirrored in the Pine scripts, step 7)**: one rule for every stock,
  no Trade/Invest split (`kind` is accepted and ignored). **BUY** edge = *armed*
  (RSI closed < `buy_rsi_arm` 35 on one of the last `arm_window` 5 bars, today
  included) + RSI above yesterday's (exactly 1 bar; `rsi_rising_bars` is gone)
  + %D < 20 and %K > %D + volume ≥ `vol_tolerance_pct` 80% of its 10-bar MA.
  **SELL** edge = RSI > `sell_rsi` 60 (`sell_rsi_high` 55 when market risk is
  HIGH) and below yesterday's + %D > 80 and %K < %D. `evaluate(bars, params,
  risk=)` takes the level as a string or a `{date: level}` map (for the
  backtest); alert_job passes the latest market check's level. A stored
  pre-step-5 `alert_signal` still loads, its old keys just drop.
- **What an edge does (`alert_job.decide()`)** — returns `(action, reason)`:
  - BUY edge, not held → **BUY**. Held → **ADD** only if **Value** (latest
    close ≤ the latest `valuations.valuation_mos` for the ticker; no valuation =
    no add) and position % + lot % ≤ the 5% cap (unknown % → allowed).
    Latest market check `NO_TRADE` blocks both.
  - SELL edge, held → **EXIT** if the latest research is Written off (even at a
    loss); else **SELL** all lots if the combined position is in profit after
    fees (`in_profit`: shares × price − Tiered exit fee > Σ cost + entry fees,
    a NULL entry fee estimated); else nothing, "held: in loss". A ticker with
    no research is not "written off".
  - A held-back edge is logged in the job log with its reason, nothing goes to
    `alert_log`, and the watermark still moves past it. EXIT rows log
    `action = EXIT`, `signal_dir = SELL` (dedupe unchanged). Signal now rows
    carry `label`, `price_label`, and `note` + `delivery = "none"` for a held-back
    edge. The context (`_summary_context`) is built once per run and shared by
    `decide` and the summary push.
- **Alerts "Signal now"** (`GET /api/alerts/now` → `alert_job.current_state()`): read-only snapshot of every active watch at the latest closed bar, ignoring the watermark and sending nothing. Reports the edge on that bar plus the most recent signal in the 2y window, tagged `sent` / `missed` (watermark was already past it) / `stale` (older than the catch-up window, so the next check would skip it too) / `pending`, with `business_days_old`. Use it when an expected alert never arrived — a normal check can't tell you, since an armed or already-fired ticker is silent by design.
- **Signal now is persisted** (`alert_job.refresh_snapshot()` → setting `alert_snapshot = {at, rows}`). Every `run_checks()` stores it at the end, reusing the bars it already fetched (taken after the sends commit, so this run's pushes read `sent`); the daily slot refreshes it even with push alerts off; `GET /now` (Refresh) recomputes and stores. The tab reads `GET /api/alerts/snapshot` on mount, so it opens filled in with no network. The card is collapsed by default (`horizon.alerts.nowOpen` in `localStorage`) with a one-line header summary — count, latest signal, as-of time — and sorts by last-signal date (newest first, no-signal rows last) or by ticker.

## Maintenance Notes

- SEC identity: set via `SEC_IDENTITY` env var (or on first ETL run, the CLI prompts and saves to `~/.smart_money/settings.json`)
- Valuation formula: Equity Multiplier = (r/req)² + (d/req)×(1+r/req) where r=reinvested%, d=distributed%, req=required_return%
- Payout inputs: Accept percentages (27, not 0.27); frontend converts ÷100 before API
- MOS: Applies 10% discount to ROE only; payout stays at median

## Design system & app frame (step 3, spec §9)

**Tokens** live on `:root` in `static/css/main.css`:
- Colours: `--bg`, `--surface`, `--card`, `--raised`, `--field`, `--line`,
  `--text`, `--muted`, `--accent`, `--btn`, `--green`, `--red`, `--amber`,
  `--yellow`, plus `-tint` variants.
- Spacing `--s-1..7`, radii `--r-card/ctl/field/pill`, type `--fs-*`, frame
  `--sidebar-w`, `--tabbar-h`, `--safe-top/bottom`.

The pre-redesign names (`--bg-2`, `--border`, `--text-2`, `--orange`, `--radius`…)
are kept as aliases, so the old markup in the views still themes correctly. Use
the new names in new code.

Shared components are CSS classes:
- Containers: `.card`, `.stat-tile`, `.list`/`.list-row`, `.callout`,
  `.action-bar` (sticky).
- Status: `.status-pill` (green/red/amber/blue/grey/yellow), `.icon-badge`,
  `.dot`.
- Controls: `.toggle-row` and `.check-inline` (a checkbox styled as a switch),
  `.seg`/`.subtabs`.
- Sections and gauges: `.sec-head` + `.sec-num` (numbered section), `.meter`,
  `.ring`.
- `.hide-phone` drops restating table columns on phone.

Colour is never used alone: every tone comes with an icon or a label.

**`static/js/ui.js`** holds pure helpers (no Vue, no DOM) so they're testable
under Node:
- `ICONS`: the mock-up's stroke icons, rendered by the global
  `<hz-icon name>` component.
- `NAV`/`TAB_COUNT`, `navActive`, `navTitle`.
- `gateTone`/`gateIcon`/`gatePill`, `riskTone`, `actionTone`.
- `lotsFor`, `capFill`, `ringGeometry`, `bandNote`, `fmtLocalWhen`.

**Frame** (`templates/index.html` + root component in `app.js`):
- **Desktop (≥900px)**: icon sidebar (Home · Market · Research · Trades · Alerts
  · Smart Money, Settings at the bottom) with a filled-pill active state.
- **Top bar**: ticker search (pushes `/research?ticker=`), the gate pill
  (`CAN TRADE · MED · A$163/lot`, popover with the detail) and the bell.
- **Bell**: last 5 sent alerts. "New" counts those since it was last opened,
  stored in `localStorage` `horizon.bell.seen`.
- **Phone (<900px)**: bottom tab bar of the first five, with **More** (Smart
  Money, Settings) as a sheet. The gate pill shortens to `MED · A$163`. Inputs
  are 16px so iOS doesn't zoom. Route changes scroll to top and close popovers.

**Pinned prod Vue matters.** The old unpkg dev build only *warned* on a template
compile error; the prod build throws, and the tab renders blank. One such error
was already in the code (a `v-else` whose `v-if` sat on the `<table>` inside
`.table-wrap`), and it blanked Smart Money. The template-compile test exists to
catch the next one.

**Home Screen web app (§9.2)**:
- Meta tags: `apple-mobile-web-app-capable`, status bar `black-translucent`,
  `viewport-fit=cover`.
- `/manifest.webmanifest` (served as `application/manifest+json`, standalone,
  theme `#121826`).
- Icons in `static/icons/` (180 apple-touch, 192, 512, maskable 512; white H on
  `#2f6fe8`).
- `env(safe-area-inset-*)` padding under the top bar, tab bar, sticky action bar
  and sheets/modals.

**`next_check_at`** (`alert_job.next_check()`, on `GET /api/alerts/settings` with
`next_check_mode` = before/after and `local_tz`): the next check (not the
follow-up) as an aware ET datetime, on NYSE trading days only. Home shows it via
`fmtLocalWhen` ("Tue 1 Dec, 8:20 am"), Settings via `fmtNextAlert`.

## Importing from the broker (`ibkr_import.py`, `routes/trade_import.py`)

Trades → **Import**: choose an IBKR CSV (or drop it on the panel), or **Paste
CSV**, look at what it would change, apply it. Nothing is written until you press
Apply, and every row is shown with its before → after before you do.

**Pasting a copied file (phone).** In the IBKR app, Share → **Copy** puts the
CSV *file* on the iOS clipboard, not its text, so an ordinary paste into the box
landed nothing. `onPaste` in `TradeImport.js` takes the clipboard's file (or its
text, under any text/CSV type) and previews at once, no Preview tap. Paste CSV
focuses the box so a long-press brings up Paste.

**Paste route (IBKR connector).** The paste box has a **Copy Claude prompt**
button (`CLAUDE_PROMPT` in `TradeImport.js`): it asks Claude, with the IBKR
connector on, to run `get_account_trades` (DAYS_90) and return one CSV block with
the connector's own column names — `trade_id,trade_time,symbol,company_name,
sec_type,side,size,price,commission,currency`. The parser maps those by alias
(`size`→qty, `sec_type`→asset, `trade_time`→date). `trade_time` is UTC; ISO stamps
with a zone are converted to New York before the date is taken, so an
after-hours fill stays on its session day. The copy falls back to
`execCommand("copy")` because `navigator.clipboard` doesn't exist over
Tailscale's plain http.

The prompt also asks for `get_account_positions` and `get_account_orders`, so the
paste is one IBKR-style sectioned CSV: `Trades`, `Open Positions`, `Working
Orders`. Positions feed the **holdings check**, and working orders are listed as
**Waiting to fill**. A paste with only a `Trades` block, or a flat one, still works.

**Holdings check.** `_holdings_check()` works out each ticker's open shares as they
will be *after* Apply and compares them with the broker's positions. Those come
live from the connector, or from an Activity Statement's Open Positions section
(as at its last day). Any mismatch is listed. That catches every way a fill can
be missed (older than the window, months between imports, too fresh for the
statement) without knowing which one happened, and a mismatched position is one
whose ADD/SELL alerts are working off the wrong share count. For a statement,
tickers the log has moved past its date are skipped.

**Statement clock.** An Activity Statement stamps fills in the account's zone,
named only by the abbreviation on `WhenGenerated` (`AEST`/`AEDT`). From October
Sydney is UTC+11, so the 9:30 New York open reads 00:30 *the next day*. Until
Oct 2026 the importer kept that date, so statement and connector disagreed by a
day on every open fill and never matched. `_parse_date(raw, zone)` now moves
local stamps to New York. `_match_ledger_keys` takes same-day matches first, then
±1 day, so fills an older import dated late are still recognised.

**Transaction History is in AUD.** Its Gross Amount and Commission are in base
currency next to a USD price. The commission is scaled back to USD by
`qty × price / |gross|`. Before that fix every TH fee came in about 40% high.

**Mixing sources.** The connector keys fills by exec id; Transaction History and
Activity Statements carry no id and key by economics. `_match_ledger_keys()`
bridges them: a file fill with an unseen key that matches a ledger fill on
ticker/day/side/qty/price (±0.005 or 0.01%) takes the ledger's key and counts as
already imported, one-to-one so identical fills stay distinct. Without it,
alternating file and paste would log every fill twice.

**One order, two shapes.** An Activity Statement prints an order as *one* line at
its average price (GNTX `3.1124 @ 21.2054`); the connector lists each execution
(`3.0 @ 21.20` + `0.1124 @ 21.35`). One-to-one matching missed that, and until Nov
2026 the order went in twice. GNTX, CMCSA, DECK, BLBD and NKE all showed double
the shares IBKR held. `_match_ledger_keys` now has a last pass that matches a line
to a *set* of fills (`_find_parts`: same ticker/side, ±1 day, quantities summing,
weighted price equal) in either direction. `_ledger_duplicates` cleans up what
older imports left. A ledger fill that equals the sum of other fills imported at a
*different* time (one file never carries both shapes) is a duplicate: the plan
leaves it out, so the row's update shows the share count halving, it's listed in
`ledger_dupes`, and Apply deletes it along with that row's update.

**Fills missing behind a correct row.** A delete can cascade away a position's
fills while another row for it survives (PNR: a doubled buy looked partly sold,
the split's open half owned the fills and was deleted). The survivor still
matches the file, so the plan said "already matches" and never filed the fills,
and every import called them new. Such a group is now `skip` with
`files_only: true`, and any Apply files its fills against the row
("Record N fill(s)" on the Nothing to do card).

**The shape problem.** `trades` is one row per *position* — a single entry price,
a single share count, one optional exit. IBKR's CSV is one row per *fill*: a $100
DECK order comes back as two lines at different prices, and a position you scale
into over three weeks is six lines. So rows can't map to rows.

**The fix is a fills ledger.** `trade_fills` records every fill the importer has
ever seen, fingerprinted and linked to its trade row. A position row is then
*derived* from its fills — weighted-average entry, summed commission,
weighted-average exit — and re-derived from scratch whenever new fills land.
That gives:

- **Idempotence.** A fill whose fingerprint is already in the ledger contributes
  nothing. Re-pasting last month's file is a no-op; pasting a 1-month file and
  then an all-time file only moves what's genuinely new.
- **Order independence.** Derivation is sums and weighted averages over the
  *union* of ledger and file, so importing an older window after a newer one
  lands on the same numbers as the other order.
- **Scale-ins and sell-outs.** Adding to a live position is just more buy fills
  (entry price becomes the weighted average); selling out flattens it and closes
  the row.

**The fingerprint** is the broker's own `TransactionID`/`TradeID` when the file
has one, otherwise `ticker|date|side|qty|price` plus an occurrence counter so two
identical fills in one order stay distinct. A Flex Query is therefore the most
reliable input — see below.

**Hand-logged rows are folded in, not duplicated.** A row with no fills of its
own gets a synthetic *baseline* fill built from what it already says, so a CSV
holding only the sell can close a position you typed in by hand. If the file
plainly contains the fills that row was typed from (same quantity, same date),
the baseline is dropped and the row is *adopted* instead — corrected in place with
the broker's real price and commission rather than logged twice.

**What it ignores**: forex legs, dividends, adjustments, withholding, anything
that isn't a Buy or a Sell. Dividends are surfaced as a notice, since one on a
ticker with no position on file usually means you hold it outside Horizon.

**Commission** comes from the CSV per fill, so imported trades carry IBKR's
actual charge rather than the Tiered estimate the hand-entry form falls back to.

**It asks rather than guesses.** Three cases stop for a decision and block Apply
until answered:

| Question | When | Choices |
|---|---|---|
| `orphan_sell` | a sale whose buy predates the file, with no matching open position | supply the entry date + price, or leave it out |
| `oversold` | more sold than the window shows bought | log what's there, or skip and paste a longer file |
| `partial_exit` | sold down but not out | **split** (a closed row for the shares sold, keeping the realised P/L, plus an open row for the rest — entry commission apportioned) or **reduce** (one smaller open row, realised P/L not logged) |

A "leave it out" answer is recorded in the ledger under `source='ignored'`, so the
same sale doesn't raise the same question every month.

**Which report to export.** The Transaction History report works and is what the
feature was built against. A **Trades Flex Query** (Performance & Reports → Flex
Queries → Activity, CSV) is better and also supported: it carries `TradeID`,
which makes the dedupe exact rather than fingerprint-based, plus
`openCloseIndicator` and `fifoPnlRealized`. Add the **Open Positions** section and
a wide date range ("Last 365 days") and most of the ambiguity above disappears,
because the file itself says what you were holding before the window opened.
Activity Statement exports parse too — the parser matches columns by alias, not
position, so the three layouts all land in the same place. One wrinkle they
forced: a single section can change its columns partway down (the Trades section
emits a Stocks block with `Comm/Fee`, then a Forex block with `Comm in AUD`), so
`_split_sections` returns a **list of (header, rows) blocks per section**, each
read with its own column map. Folding them onto one header silently mis-read the
commission of every stock fill — it fell back to the commission estimate
and looked plausible. `DataDiscriminator` is honoured too: only `Order` rows are
fills, never the SubTotal/Total restatements.

**Portfolio value.** An Activity Statement also states what the account is worth,
and the position-size maths needs that number. `_portfolio_from_statement()` reads
Net Asset Value → the `Total` row's **Current Total**, with the base currency from
Account Information (falling back to Change in NAV's `Ending Value`), and hangs it
on the plan as `portfolio = {value, currency, as_of, stored}`. The panel shows it
next to the value currently stored with an **Update on apply** tick (on by
default); it's written by `_save_portfolio()` on Apply only, before the trade rows,
so new positions size against the NAV the statement describes. Transaction History
and Flex Query files say nothing about account value, so no card appears. A file
whose trades are all already imported can still push just the NAV, via a button on
the "Nothing to do" card.

**If an import gets a position wrong**, delete the row in the trade log and import
the file again. Deleting cascades the row's fills out of the ledger, so the next
import sees them as new and rebuilds the position from scratch. Editing a row by
hand also works, but the next CSV that touches that position will re-derive the
columns the importer owns (entry/exit dates, prices, share count, fees) — notes,
strategy and sector are never overwritten.

**Tests**: `venv/bin/python -m unittest discover -s tests -t .` — 210 cases across
the importer, the alert catch-up and sizing (`tests/test_sizing.py`: lot tier,
Tiered fees, Account Summary NAV). The importer's cover re-imports, overlapping
windows, both import orders, scale-ins, sell-outs, partial exits in both shapes,
adoption of hand-logged rows, delete-and-rebuild, each question, and the Activity
Statement (Order rows only, per-block commissions, NAV extraction and its
fallback). `tests/test_signal_catchup.py` covers the alert window: a weekend-old
signal pushed, an out-of-window one skipped with the watermark still advancing, a
duplicate refused, and a failed send left to retry. `tests/test_signal_delivery.py` (step 4) covers the
calendar (holidays, early closes, the Sydney close through both DSTs), Before/After/Auto
slots, the summary line, the Click header, one push per run, the failed-push
watermark, all quiet, and the follow-up. `tests/test_signal_engine.py` (step 5) covers
arming and its window, RSI rising 1, the volume tolerance, the sell rule's falling
RSI and HIGH threshold (string and per-day map), every `decide()` branch (NO TRADE,
Value/Swing, the cap, profit after fees, EXIT), held-back runs, the snapshot note,
the label migration, the Buy list from Candidates, and the research/prefill routes.
`tests/test_backtest.py` (step 6, no DB, no network) covers Terry's PDF rows (unicode
minus, blank Position Size, open rows, file names, the AU→US date), the legacy rule
set, the Value proxy, every simulator rule (BUY, ADD on Value under the cap, profit-only
SELL, cash limit, lot tier, Swing stop, Value exit 70), Terry's replay, buy-and-hold,
the metrics, near-Terry, the plateau rule both ways, and the results route.
`tests/test_research_automation.py` (step 8, no network, PDF text inline) covers the
Weekly Summary and ST/LT Current parsers (status, currency, ETF by industry or name,
BF.B → BF-B), file kinds and dates, merge (Summary wins the same day, a newer Current
outdates an old Summary), every plan action, the writer (new → waiting with a
valuation, same-label re-run stays confirmed and refreshes the date in place, a
changed label waits, veto/financial, failures write nothing), waiting rows kept off
the Buy list, weekly targets, the busy lock and update_job, form save = Confirm,
the schedule (defaults, first-boot baseline, missed slot, next slot) and every route.
Test modules that touch the DB must sort
after `test_ibkr_import.py` (it sets `HORIZON_DB_PATH` outright; the others
`setdefault`). `tests/test_ui.py` (step 3)
covers the following:
- It compiles every view template and the `#app` frame with the vendored prod
  Vue (`tests/js/compile_views.mjs`).
- It runs the `ui.js` helpers (`tests/js/ui_cases.mjs`); both of these need
  Node and are skipped without it.
- It checks there are no CDN scripts, the pinned versions, the manifest and its
  icon sizes, the web-app meta tags, the safe-area insets and the `:root` tokens,
  the manifest route, and `next_check_at` skipping weekends.

**Live NAV from the connector.** `CLAUDE_PROMPT` also asks for
`get_account_summary`, emitted as an `Account Summary,Header,net_liquidation,currency`
section. `_portfolio_from_summary()` reads it (dated today) and it takes priority
over a statement's NAV, so a phone paste refreshes the portfolio value the same
way a statement does (same card, same **Update on apply** tick).

**Commission estimate = IBKR Tiered** (`fees.py`, setting `commission_tiered`,
Settings → Brokerage Commission). Per order: US$0.0035/share, US$0.35 minimum,
capped at 1% of trade value (the cap wins on a tiny fractional order), plus
~US$0.0002/share exchange/regulatory fees. It's only the fallback, for a
hand-logged trade with a blank fee (`routes/trades._fee(price, shares, stored)`)
or a file fill with no commission column (`ibkr_import._sum_commission`).
`Trades.js resolveFee` mirrors it for the form preview. It replaced the flat
`commission_pct = 1.0`, which `init_db` now deletes; the account moved from IBKR
Fixed to Tiered on 2026-11-28.

## Live market data (`market_data.py`)

Fetches all six Market Check indicators, so none of them have to be copied off a
screen. Free public endpoints only — no API keys, no accounts.

| Indicator | Source | Notes |
|---|---|---|
| St. Louis Fed (STLFSI4) | FRED CSV download | weekly series, so the latest value is normally Friday-dated and a few days old |
| VIX | Yahoo `^VIX` | last *completed* daily bar |
| RSI | computed from `^GSPC` | `signals.compute_indicators`, same engine as the alerts |
| Stochastic | computed from `^GSPC` | reports **%D** (the line the gate thresholds describe); %K rides along in the response |
| S5FI | computed from the 500 constituents | see below |
| Fear & Greed | CNN `production.dataviz.cnn.io` | needs browser-ish headers (UA + `Referer`/`Origin`), else CNN answers "I'm a teapot. You're a bot." |

**RSI / Stochastic are computed, not scraped.** `signals.py` is already a faithful
port of the TradingView indicators, so feeding it `^GSPC` bars reproduces the chart's
Data Window exactly — verified against a live chart: close 7656.98, RSI 50.00,
%K 40.18, %D 20.65, all matching to 2dp.

**S5FI is rebuilt from the index.** TradingView's `INDEX:S5FI` is licensed and has no
free feed, so we recompute it: S&P 500 constituent list from Wikipedia (cached a week,
falls back to the last good cache if the markup changes), then 6 months of daily closes
per member via Yahoo's multi-symbol `spark` endpoint, counting how many closed above
their own 50-day SMA. Verified at 38.77 against TradingView's 38.76 on the same bar —
the 0.01 is the 503-listed-tickers vs 500-index-members difference.

Constraints learned the hard way:
- `spark` accepts at most **20 symbols per call** — 25+ returns HTTP 400.
- Firing the ~26 batches back-to-back trips a Yahoo **429 cooldown** that then blocks
  *every* Yahoo endpoint for a couple of minutes. `SPARK_PAUSE` (1.5s) plus the
  escalating retry backoff keeps it under the limit. A full rebuild takes ~1–2 minutes.
- Because it's slow, S5FI never runs inline in a request: `market_data.snapshot()`
  returns the cached value with a `stale` flag, and `market_data_job` recomputes it in
  a background thread (`POST /api/market-data/s5fi/refresh`, poll `/s5fi/status`).
- FRED times out serving the full series; the fetch asks for a 180-day window.
- FRED's Akamai edge drops requests whose User-Agent isn't a recognised HTTP tool
  (`Horizon market-check` and browser UAs both hang until timeout; Python's default,
  curl and wget pass). `fetch_stl_fed` therefore sends `FRED_UAS`, never the app UA.

**Auto-fill** (`market_data_job.auto_fill`): fetches all six and upserts the day's
`market_check` row via the shared `routes.market_check.upsert_values`, so scheduled
and hand-entered rows are identical. It refuses to save a partial set (any indicator
that failed → nothing written, the reason is in the job log), and `notes_if_new`
means an automated fill never overwrites a note you typed. Off by default; enable
with a time in Settings → Market Check Auto-Fill. The slot is **device-local**
(`mc_auto_local_time`, default 05:30, so the gate is ready before the trading
morning; the old ET `mc_auto_time` is ignored) and rows are dated by the **local
date**, the same date a hand fetch on the Market Check tab uses.

## Smart Money weekly auto-update (`sm_job.start_scheduler`)

Runs the same `cli.py update` the button runs, once a week (default Saturday 07:00
**device-local**, `sm_local_day`/`sm_local_time`; the old ET `sm_update_day`/`_time`
are ignored), ahead of the 09:00 Prefill that reads the holdings. Configurable in
Settings → Smart Money Auto-Update. Weekly is the right cadence: 13Fs
land in bursts around the 45-day post-quarter deadline, so most runs are no-ops and
nothing is ever more than a week stale.

- **Boot catch-up:** if the slot passed while the machine was off, the run happens at
  next startup (`_due()` compares `sm_last_auto_run` against the most recently passed slot).
- **Switching it on stamps a baseline** rather than firing immediately — with no
  recorded run, every past slot would look "missed" and enabling it would kick off a
  full SEC pull on the next restart. The manual button is there for an immediate run.
- A scheduled run that collides with a manual one simply skips; next week catches it.
- **`sm_last_run` vs `sm_last_auto_run`.** The latter is the scheduler's own slot
  bookkeeping — it records when a *scheduled* run went out and is what `_due()`
  compares against, so pressing Update doesn't move it. That makes it the wrong
  answer to "how old is this data?", which is what Home asks. `sm_last_run` is
  stamped by `_run()` on success from **both** paths, and `schedule_info()` exposes
  it as `last_run` (falling back to `last_auto_run` for installs that predate it).
  Written on success only: a run that errors leaves the stamp alone, because the
  data really is still as old as it was.

## Nightly app auto-update (`update_job.py`)

The Settings **Update & Restart** button on a timer; the manual Check / Update
buttons are still there. Both go through `routes.system.pull_and_restart()`:
refuse edited tracked files (untracked ones are ignored), `pull --ff-only`, `pip install -r requirements.txt` if it
changed (so a new dependency doesn't restart into an ImportError), then restart.

- **On by default**, daily at `auto_update_local_time` (default 02:00) in the
  **device's** timezone, like the Market Check fill, 13F update and Prefill (only
  the alert slots follow the NYSE close): `HORIZON_TZ` or
  `TZ` (compose sets `HORIZON_TZ=Australia/Sydney`, since the container clock is
  UTC), else the system zone, with a Sydney fallback in Docker. The old `auto_update_time` key
  was ET and is ignored. Settings → App Updates.
- Never restarts over a running alert check, 13F update, S5FI rebuild, market
  fill or research Prefill (`prefill_job.is_running()`); it leaves the slot unstamped and retries on the next hourly wake.
- Boot catch-up after a 2-minute settle if the slot passed while the box was off.
  `auto_update_last_check` is stamped *before* pulling, since a successful update
  kills the process; `auto_update_last_result` says what happened.
- A Dockerfile/compose change still needs `update.sh` from the host.

## Terminal research script (`research_cli.py`)

Standalone stdlib CLI (no Flask/deps) that reproduces the Research view from SEC EDGAR, for sanity-checking a ticker before finviz/TradingView. `python3 research_cli.py GOOG AAPL [--price N] [--required N] [--json]`.

Pulls XBRL company facts → 10-item Fundamentals checklist + score, SM holding (from local `smart_money.db`), and the equity-multiple valuation using the exact `routes/valuation.py` formula. Price from Yahoo chart API (Stooq fallback). Prints CAN TRADE / CAN INVEST / NO ACTION / VETOED / SKIP.

**Method details:**
- **ROE uses average equity** ((prior+current)/2), matching finviz/the app — not ending equity.
- **Shares = Yahoo `impliedSharesOutstanding`** (all classes) so dual-class names (GOOG/BRK/V) get the correct total. companyfacts only exposes undimensioned facts, so multi-class SEC share/EPS counts are stale/partial; Yahoo is the authoritative total. See memory `dual-class-shares-valuation`.
- **EPS growth** uses reported diluted EPS; falls back to net-income/diluted-shares, then net-income growth (tagged `(NI/sh)`/`(NI)`) for filers like VISA that report EPS only by share class.
- **EPS Growth Next Yr** is a forward analyst estimate from Yahoo `earningsTrend` (undocumented, crumb-auth, uneven coverage) — shown with `~` marker, **not scored, not in the trade gate**.

**Vetoes / skips (equity-multiple doesn't apply):**
- **Negative book equity** → VETOED.
- **Median ROE > 50%** → VETOED (buybacks shrink equity to a sliver, exploding the multiplier into nonsense, e.g. AAPL/NVDA/HD). Blunt cutoff: borderline names just under it (KO ~43%, V ~46%, NFLX ~38%) still produce shaky valuations — treat high-ROE-but-passing valuations with caution.
- **Financial sector (SIC 6000–6799: banks/insurers/brokers/REITs)** → SKIP. The equity-multiple model needs a dedicated bank valuation method. **Avoid trading financials via this tool until that method is defined** (user to provide). Detected by SIC from SEC submissions; software-for-banks (e.g. JKHY, SIC 7372) is correctly *not* flagged.

**Unsupported:** IFRS / foreign 20-F filers (e.g. SAP) report under `ifrs-full`, not `us-gaap` — returns a clear "not supported" message. Foreign filers that file 10-K in us-gaap (CHKP, ACN, GRMN) work fine.

**App integration (Prefill):** `research_cli.py` is also the shared engine behind the app's Prefill. `analyze()` returns a rich dict; `to_horizon_prefill()` maps it to Horizon form fields (checklist flags keyed by DB column name + `roe1..5`/`payout1..5` latest-first with payout as %). `routes/prefill.py` exposes `GET /api/prefill/<ticker>`. The **Prefill** button in the Research view fills the fundamentals checklist + Price<MOS and sets the label from Quality (leaves technicals/notes alone); the one in the Valuation view fills ROE/payout/equity/shares/price. Both show a banner with verdict + financial/veto warnings. Network-bound (SEC + Yahoo), so it's an explicit button click, not on-blur. Payout is emitted as % (form divides by 100 before the API), and non-dividend years are 0 (not omitted) so the 5-yr median isn't skewed.

## Research automation (`terry_import.py`, `prefill_job.py`, spec §1/§8, step 8)

**Terry PDF import** (Research → Import, `routes/research_import.py`). Choose or drop
PDFs; `POST /preview` (multipart) parses and plans, writing nothing; the sticky bar's
**Apply** sends the plan's tickers to `POST /apply`, which starts `prefill_job` and
stamps `terry_last_import` (`as_of` = newest file date, which Home shows).
- Read: **Weekly Summary** (`Watch (Trade) CMI CUMMINS INC. $414.93 …`, the Status /
  List cell kept as `terry_status`) and **ST/LT Current** (`backtest.OPEN_RE`, one row
  per lot → `Open (LT+ST)`). Date = the file name's `YYYYMMDD`, else the text's own.
- Skipped, with a reason: Past History (closed trades), image-only files (To_Buy /
  Bought / Sold: no text layer), non-USD (NAB), ETFs (`ETF:`/`EFT:` industry, or a
  `iShares:…`/`;ETF` name for rows whose industry is `#FIELD!`).
- Symbols: `.` → `-` plus `backtest.SYMBOL_ALIASES` (BF.B → BF-B, BRK → BRK-B).
- Merge: one entry per ticker; the Weekly Summary's word wins the same day, a newer
  Current file outdates an older Summary's.
- Plan per ticker: **new** (no research) and **refresh** (latest is Written off: §1
  re-research on reappearing) are Prefilled; **keep** = already a Candidate (the
  weekly job keeps it fresh) or already waiting; **skip** as above.

**One writer, `prefill_job.prefill_one`.** Runs the Prefill engine
(`research_cli.to_horizon_prefill(analyze())`; `prefill_job.fetch` is the seam tests
stub) and updates the ticker's *latest* research row in place, or inserts one: the 10
fundamentals + `price_below_mos`, score, Quality label, `date_researched` = today,
`prefilled_at`, Terry's status/date on an import. Technicals, notes and other checks
are left alone, as the Prefill button leaves them. A valuation is saved from the
Prefill inputs (payout % ÷ 100 → `routes.valuation.calculate`) and linked as
`latest_valuation_id`, so Value/Swing has a MOS. A failed Prefill (network, not in
SEC's index, IFRS) writes nothing.

**Waiting for Confirm** (`researched_stocks.confirmed`, default 1). A job-written row
that is new or whose label changed gets `confirmed = 0`; a re-run landing on the same
label keeps its state. Unconfirmed rows are ignored by `watch_sync.sync()` (Buy list)
and `research_state()` (label None, so no EXIT; the valuation's MOS still reads). They
show as **Waiting** in the Research list and on the Import tab, whose bar does
**Confirm all** (`POST /confirm {ids}`); saving the row from the edit form (its own
Confirm) sets `confirmed = 1` too.

**Weekly Prefill** (`prefill_job`, the fifth scheduler). Targets = open holdings +
confirmed latest Candidates (`weekly_targets()`); Written-off stocks only come back
via an import or a hand Prefill. Sat 09:00 **device-local** by default
(`prefill_local_day`/`prefill_local_time`; the old ET keys are ignored), **on by default** (`prefill_auto_enabled`); the first
boot stamps `prefill_last_auto_run` as a baseline instead of firing. Hourly wake, boot
catch-up of a missed slot, 0.5s between tickers, single-flight lock,
`prefill_last_run = {at, reason, ok, failed}`. Settings → Weekly Research Prefill
(day, time, toggle, **Run now** → `POST /run`). Its results land on Research →
Import like an import's.

## Backtest (`backtest.py`, spec §7, step 6)

`venv/bin/python backtest.py run [--terry-dir ~/Downloads] [--refresh]` (also
`fetch` for bars only, `show` to reprint). It runs the alert engine itself
(`signals.evaluate`), with `fees.tiered_commission` and the MED lot table. Output
goes to `results.json` in `HORIZON_BACKTEST_DIR` (default `data/backtest/`, so it
stays out of git with the bars cache). The Backtest page (`/#/backtest`) renders it.
The full method is the module docstring, shown on the page too. Key choices:

- **Universe**: every USD ticker in Terry's ST/LT PDFs (`YYYYMMDD_ST_…-Past_History.pdf`
  etc., parsed with `pypdf`, `pdftotext` fallback). Trades replayed = the latest ST
  Past History + Current. Terry's dates are Australian, so a trade maps to the last US
  session on or before the day before. `SYMBOL_ALIASES` maps his `BRK`/`BF` to the
  class-B symbols. About 48 delisted names have no Yahoo history (≈8% of his US trades).
  Run on 2026-11-28, Yahoo also returned only one bar for QRVO, WBD, EA, CMA and PSKY.
- **Bars**: Yahoo chart, one ticker per call, 0.6s pause, 429 backoff. Cached per
  ticker, refetched after 3 days. A generic UA is used, never the app's.
- **Sim**: A$10k per window, FX ignored. MED tier (no gate history). Fills at the
  signal close. Every stock counts as a Candidate, so EXIT never fires. **Value proxy**:
  close ≤ 90% of the trailing 252-bar median.
- **Selection**: score = CAGR ÷ max DD on 2016–2023. A non-default armed window, volume
  tolerance or stop is kept only if every neighbour is within 20%. The chosen set then
  runs once on 2024 → latest bar. Terry is replayed at his position sizes and prices.
- **Result (2026-11-28)**: the grid rule picked the spec defaults (arm 5, vol 90%, no
  Value exit, no Swing stop), and that's what `results.json` / the page show. The user
  then moved **volume to 80%**. On one continuous 2016 → Nov 2026 run it scored best:
  9.7%/yr with a 38% max drawdown, against 8.7% / 42.5% at 90%, with 75/85% close behind.
  `signals.DEFAULTS` is 80, and `init_db` moves a stored 90 to 80 once
  (`migrated_vol_tolerance_80` marker). `signals.VALUE_EXIT_RSI` /
  `SWING_STOP_PCT = None` record §4 (a)/(b). Out of sample:

  | Run | CAGR | Max drawdown | Invested | Near Terry's entries |
  |---|---|---|---|---|
  | Chosen | 5.2% | 23.3% | 96% | 66% |
  | Terry ST (replayed) | 0.1% | 9.9% | 33% | — |
  | SPY | 16.1% | 19.0% | — | — |

  Profit-only selling holds losers indefinitely, which is why the sim stays ~95%
  invested and its drawdown is twice Terry's. That fails the §0 goal on drawdown and the
  40–60% band. An invested cap (40–70%) and a loss time limit (3–12 months) were tested.
  They cut the drawdown to 13–25%, but returned ≈0% on 2024–26. **The user chose neither**,
  to stay close to Terry's plan (no stops, no portfolio cap).

## Pine Script (`horizon_signal.pine`, `horizon_strategy.pine`)

TradingView versions of the step-5 engine with the step-6 defaults (spec §6, step 7).
Both carry the same **Rules** block as `signals.DEFAULTS`: armed (RSI closed < 35 on
one of the last 5 bars, `ta.lowest`), RSI above yesterday's, %D < 20 and %K > %D,
volume ≥ 80% of its 10-bar MA; SELL = RSI > 60 (55 when risk is HIGH) and falling,
%D > 80 and %K < %D. Edge-triggered (`cond and not cond[1]`). Stochastic 14 / 1 / 3.
No Trade/Invest split, no `rsiTrendBars`, no stop, no Value exit (§4 (a)/(b) = none).

**Inputs** (both): **Valuation price (MOS)** → Value (close ≤ it) / Swing (0 = no
valuation, no adds); **Quality passed** (off = Written off: no buys, sell edge = EXIT);
**Market risk** Auto/LOW/MED/HIGH, Auto = `compute_gate`'s worst-of score on
`SP:SPX` RSI and %D, `INDEX:S5FI`, plus a manual **Fear & Greed** (-1 = leave out);
**Gate** Auto/CAN TRADE/NO TRADE, Auto = NO TRADE when `CBOE:VIX` ≥ 30 (STLFSI isn't
checked; set NO TRADE by hand). NO TRADE blocks BUY/ADD.

- **Signal**: plots BUY V / BUY S (Value/Swing), SELL or EXIT. It doesn't know the
  position, so ADD and the profit check are Horizon's (or the strategy's). Chart only:
  Horizon is the phone alert source (§5).
- **Strategy**: mirrors `backtest.simulate` / `alert_job.decide`. Lot = equity ×
  `lotPctFor(risk, equity)` (the `lot_pct` table, 20,000 tier), fractional shares, fills
  on close; sells checked before buys; ADD only when Value and cost + lot ≤ 5%
  (`capPct`); SELL all lots only if shares × close − Tiered fee > cost + entry fees;
  EXIT at any price when Quality is off. **Fees**: `strategy()` can't do a minimum or a
  cap, so the Tester charges US$0.35 per order (= Tiered under 100 shares); the profit
  check uses the exact Tiered formula (`TIER_*` constants = `fees.TIERED_DEFAULT`).

`tests/test_pine.py` reads the input defaults and constants out of both files and
checks them against `signals.DEFAULTS`, `fees.TIERED_DEFAULT`, `lot_pct` and the gate
thresholds, then runs each script's engine lines as Python (Pine `x[1]` history,
`ta.lowest`) on synthetic bars and requires the exact BUY/SELL/armed series of
`signals.evaluate`. **Change a rule in `signals.py` → change both `.pine` files**, or
this test fails.
