# Horizon Signal System: Spec v4

Agreed 2026-11-28. This is the reference for the build. Work through **§10 Build order** one step at a time and tick steps off here as they land.

**Goal:** a simple automated phone-alert system with minimal research that matches or beats Terry Tran's (The Freedom Trader) short-term book.

**Success, measured out-of-sample after fees:**
- **Return:** at least as good as Terry's ST trades replayed at his position sizes.
- **Drawdown:** the biggest drop from a peak is no worse than his.
- **Invested:** an average of 40–60%.

---

## 0. Background (why this exists)

Review in Jarvis: `Notes/Freedom Trader Performance Review 2026-11-28.md`.

**Account (IBKR, base AUD):**
- NAV A$10,895.
- Time-weighted return +1.3% from 10 Apr to 27 Nov 2026. SPY about +7% over the same period.

**Trading so far:**
- 17 closed trades: 14 wins, average win +9.3%, average loss −3.7%.
- Realised +US$83, open positions −US$92.

**Cause:**
- **Under-invested.** About 8% invested on average (13% now). Terry's ST book is about 47% and his LT book about 80%.
- **Not lot size.** Buys followed the course table (1–1.5% of NAV at the time).
- **Too few positions, and lots rarely added.** Terry adds 0.5–0.75% lots as a stock falls, up to about 5% per stock, and sells **every lot together** once the combined position is in profit.

**Losses:** concentrated in stocks Terry doesn't hold. CRS (bought three times while it fell) and AGX.

**Fees:** about 1% per side on IBKR Fixed pricing. The user switched to **Tiered** on 2026-11-28.

**Course rules** are in Jarvis `Notes/Module 2 - Protection.md` and `Notes/Module 5 - Technicals.md`; the slide images are in `Assets/`.
- **Entry:** RSI was below 35 and is now ticking up. Either still below 35, or back above it and rising. Preferably below 30 first.
- **Trading exit:** RSI above 60 then turning down; above 55 when market risk is HIGH.
- **Alternative exit:** RSI above 70, then back below.
- **Position size:** under $20k, 2 / 1.5 / 1% for LOW / MED / HIGH market risk. $20k or more, 1 / 0.75 / 0.5%. Max 5% in any one stock.
- **7% stop:** for *speculative* trades only. **Dropped** in this spec (see §4).
- **Checklist:** 7 of 10 is enough.

## 1. Universe and research

**Sources:**
- **Terry's PDFs**, uploaded on a new Research → Import tab:
  - **Weekly Summary:** has text. The Status/List column reads e.g. `Bought (Invest+Trade)`, `Watch (Trade)`.
  - **ST and LT Current portfolio:** have text. Each row is `Open SYMBOL Name Industry Currency EntryDate $Price Pos% Total% Days`.
- **Your own tickers**, added by hand.
- **Not importable:** `To_Buy_US` and `Bought_US` are image-only "Microsoft Print to PDF" files and would need OCR.
- **Library:** use `pdfplumber` or `pypdf`, added to `requirements.txt`.

**Labels:**

| Label | Rule | When it updates |
|---|---|---|
| **Candidate** | Quality: at least 7 of 10 checklist points and no veto (negative equity, median ROE above 50%, financial-sector SIC skip) | Prefill |
| **Written off** | fails Quality | Prefill |
| **Value** | price at or below the stored margin-of-safety valuation | daily, from price only. No research or network beyond the price |
| **Swing** | price above it | daily, from price only |

**Weekly Prefill re-run:**
- **Holdings and Candidates only.** Written-off stocks are re-researched only when they reappear in an import or you run Prefill by hand.
- **Research age:** the re-run refreshes the research date, so `alert_research_max_months` never ages a live Candidate out.

**Your step:** check each new import and press **Confirm**.

**Change to Research:** the TRADE/INVEST/NO ACTION decision becomes the automatic **Candidate / Written off** label (you can still override it). `watch_sync` builds the Buy list from Candidates.

## 2. Market gate (as now, plus account-size tier)

- **The six indicators** set the risk level: LOW / MED / HIGH (`routes/market_check.py`, `compute_gate`).
- **Lot % by portfolio value** (the stored `portfolio` setting), in the account currency (AUD):
  - under 20,000: LOW 2%, MED 1.5%, HIGH 1%
  - 20,000 or more: 1%, 0.75%, 0.5%
- **Today:** `market_check.py:62` hard-codes the under-20k column.
- **Cap:** 5% per stock (`max_position_pct`).
- **NO TRADE** blocks BUY and ADD. SELL and EXIT always send.
- **Portfolio value** is refreshed on every IBKR import:
  - Activity Statement NAV (already works)
  - add `get_account_summary` to `CLAUDE_PROMPT` in `TradeImport.js` and parse its net liquidation value
- **The stored value is stale:** set it to the current NAV (A$10,895 on 2026-11-28).
- **Commission estimate:** replace the flat `commission_pct = 1.0` with IBKR Tiered:
  - US$0.0035 per share, US$0.35 minimum, capped at 1% of trade value
  - plus about US$0.0002 per share in exchange and regulatory fees

## 3. Buy signal (one rule for every stock)

On the same daily close, all of these:

1. **Armed:** RSI(14) closed below 35 on at least one of the last **5** trading days, today included. The window is a setting, default 5, and is tested in §7.
2. **RSI rising:** RSI today is **above yesterday's RSI**. Exactly 1 bar, no setting.
   - Replaces `rsi_rising_bars`. Alerts had it at 0, which let a buy fire while RSI was still falling. The Pine default of 2 buys a day late.
   - The same-day `rsi < 35` requirement goes. Arming covers the course's "back above 35 and rising" entry, which `signals.py:151` currently misses.
3. **Stochastic:** slow (%D) below 20 **and** fast (%K) above slow (%D). Stochastic 14 / 1 / 3 (unchanged).
4. **Volume:** at least **90%** of its 10-day average. Tolerance is a setting, tested in §7. Today the filter is strictly above.

Edge-triggered as now: the alert fires on the first bar where the condition becomes true.

| Situation | Alert |
|---|---|
| Not held | **BUY** one lot |
| Held, **Value**, total after the lot stays at or under 5% | **ADD** one lot |
| Held, **Swing**, or Value already at the cap | none (logged) |

## 4. Sell signal (one rule for every stock)

**SELL signal:**
- RSI above **60** (**55** when market risk is HIGH) and RSI below yesterday's
- **and** stochastic slow (%D) above 80
- **and** fast (%K) below slow (%D)

There is no Trade/Invest split any more. What the signal produces depends on the position:

| Position when the signal fires | Alert |
|---|---|
| In profit after fees, combined across all lots | **SELL** all lots. No partial exits |
| At a loss, still a Candidate | none, logged "held: in loss" |
| Failed Quality at the weekly re-check | **EXIT** all lots, even at a loss |

Value and Swing only differ on **adds** (§3).

**Fixed by the backtest (§7), then hard-coded:**
- **(a) Value exit:** whether Value stocks use the alternative exit (RSI above 70, then back below) instead.
- **(b) Swing emergency stop:** none / 15% / 25% below the combined entry price.

**Why there's no 7% stop:**
- The user's own backtests lost money with it.
- The system buys oversold dips, where a 7% move is normal noise.
- Terry's ST book uses no stops.

**Risk is controlled instead by:**
- the 5% cap
- adds only on Value stocks
- the thesis EXIT

## 5. Alert delivery

**Settings → Alerts:**
- **When:** `Before close` / `After close` / `Auto`
- **Offset:** minutes, default 15
- **Usually up by:** a local time, used by Auto
- **Preview:** "Next alert: Mon 7:45 am Sydney (before close)"

**Timing:**
- **Anchor:** times are measured from the **NYSE close in America/New_York**, so daylight saving on both sides is automatic.
- **US close in Sydney:**
  - 06:00 from April to early October
  - 07:00 in the mid-March to early-April and early-October to early-November changeover weeks
  - 08:00 from November to mid-March
- **Auto:** "before" when close minus offset, in local time, is at or after "usually up by". Otherwise "after".
- **Local timezone:** `HORIZON_TZ` / `TZ`, as `update_job` already does.

**Market calendar:**
- **Built in:** NYSE holidays and early closes (13:00) as a per-year table.
- **Runs:** none on holidays. Early-close days use 13:00.

**Before close:**
- **How:** reuse the existing provisional mechanism (`run_checks(provisional=True)`, `_check_open_bar`), driven by the new setting instead of `alert_check_time < 16:00`.
- **Pushes:** marked *provisional*.
- **Follow-up:** after the close, a short message only if a signal that was sent did **not** hold.

**After close:** confirmed signals only.

**One push per run:** a single ntfy message summarising every action, e.g. `BUY MNST A$163 · ADD NFLX lot 3 (A$163, 2.0% room) · SELL DECK 2 lots +6.1%`.
- **Tap:** opens Horizon's Alerts tab, using an ntfy click URL (a Tailscale address setting).
- **Quiet days:** nothing is sent unless the optional "all quiet" toggle is on.
- **Unchanged:** the dedupe, watermark and catch-up rules in the root `CLAUDE.md`.

**TradingView** alerts can only fire at bar close, so **Horizon is the only phone alert source**.

## 6. TradingView (Pine)

`horizon_signal.pine` and `horizon_strategy.pine` implement §3 and §4 exactly, and must match `signals.py`.

**Inputs:**
- **Valuation price:** the margin-of-safety value. Sets Value or Swing.
- **Quality passed:** a bool.
- **Market risk:** Auto or manual.
  - Auto uses `request.security` on CBOE:VIX, SP:SPX RSI/stochastic and INDEX:S5FI.
  - Fear & Greed isn't available in TradingView, so manual overrides.

**Strategy version:**
- **Fees:** IBKR Tiered (per-share commission). Today's 0% commission and 10% of equity per buy are why earlier TradingView backtests flattered.
- **Sizing:** course lot % of equity, the 5% cap.
- **Lots:** adds only for Value stocks.
- **Exits:** all lots only when the combined position is in profit, plus the §4 options.

## 7. Backtest (to avoid overfitting)

**Code:** `backtest.py` (CLI) on the **same `signals.py` engine** the alerts use. It already matches the TradingView Data Window to 2 decimal places.

**Data:**
- **Stocks:** every ticker in Terry's ST/LT Past History plus Current PDFs.
- **Bars:** daily, from Yahoo. Respect the rate limits in `CLAUDE.md` (20 symbols per spark call, pause between calls). Cache to disk.

**Simulation:**
- A$10k start, FX ignored.
- §2 sizing (assume the MED tier if the gate can't be rebuilt for past dates), 5% cap.
- Tiered fees.
- Value/Swing approximated, since past valuations aren't available. Document the method used.

**Benchmarks:**
- Terry's actual ST trades replayed at his position sizes.
- SPY buy-and-hold.

**Settings compared:**
- **Current Horizon settings (= the user's TradingView settings):** RSI buy 35 (trade) / 40 (invest), rising 0, sell 60/60, stochastic 14/1/3, buy %D below 20, sell %D above 80, volume strictly above its 10-day MA.
- **The spec defaults.**
- **The open choices only:**
  - armed window: 3 / 5 / 8
  - volume tolerance: 80 / 90 / 100%
  - Value exit: 60 vs 70
  - Swing emergency stop: none / 15 / 25%

**Method:**
- Choose on **2016–2023**.
- Run the chosen set **once** on **2024 to Nov 2026**.
- Keep a choice only if neighbouring values perform about as well.

**Metrics:** CAGR after fees, max drawdown, average % invested, number of trades, win rate, and how often a buy fires near Terry's actual entry dates.

**Output:** a results page in the new style. The winning choices become the defaults in `signals.py`, the settings and both Pine scripts.

## 8. Research automation

- **Terry PDF import:** see §1. New tickers are auto-Prefilled and land as Candidate or Written off, waiting for **Confirm**.
- **Weekly Prefill job:** holdings plus Candidates.
  - **Scheduler:** a fifth scheduler thread, following the existing pattern in the root `CLAUDE.md` (hourly wake, boot catch-up, behind the `WERKZEUG_RUN_MAIN` guard).
  - **Restarts:** register it with `update_job`'s never-restart-over-a-running-job check.

## 9. Look and feel (dark, clean)

Inspiration: three dark dashboard mock-ups the user supplied. Take the **direction**, not a copy:
- slate-navy background with lighter rounded cards
- an icon sidebar with a filled-pill active state
- stat tiles with coloured icon badges and large numbers
- a ring gauge
- activity rows with a status dot and an action button
- numbered form sections
- a sticky bottom action bar with Confirm
- toggle rows in settings

**9.1 Design system:**
- **Tokens:** all colour, spacing and radius values on `:root` in `static/css/main.css`.
  - Today's palette is GitHub-dark: `--bg #0e1117`, radius 6px.
  - New: blue-grey canvas, raised cards, 14px radius, generous padding.
  - One bright blue accent. Green/red for P/L and BUY/SELL, amber for CAUTION. Never colour alone; always with an icon or label.
- **Type and numbers:** a clear type scale, tabular numerals, money right-aligned in tables.
- **Shared components:** card, stat tile, status pill, toggle row, numbered section, sticky action bar, list row.
- **Vue:** pin it and serve it from `static/js/vendor`. `templates/index.html` loads the unpinned `unpkg.com/vue@3` development build.
- **Phone first:** check everything at 390px.

**9.2 App frame:**
- **Desktop sidebar:** Home · Market · Research · Trades · Alerts · Smart Money · Settings.
- **Top bar:**
  - ticker search (jumps to Research)
  - gate pill (e.g. `CAN TRADE · MED · A$163/lot`)
  - bell with the last alerts
- **iPhone:** bottom tab bar (Home, Market, Research, Trades, Alerts, with the rest under More).
- **Home Screen web app:** the user runs it from the iPhone Home Screen, so it must work standalone (no Safari bars): web-app meta tags and manifest, and safe-area insets under the tab bar and sticky Confirm bar.

**9.3 Home:**
- **Gate banner:** status, risk level, lot size in dollars, next alert time.
- **Stat tiles:**
  - % invested, as a ring against the 40–60% target band
  - positions and lots
  - Avg ROI
  - Return on Capital
- **Today's actions:** BUY / ADD / SELL / EXIT with Done ticks.
- **Account value vs SPY:** line chart.
- **Data freshness:** Terry import and 13F.
- **Keep** the existing "one parallel batch, each tile fails on its own, no price fetches" rule.

**9.4 Research:**
- **Sections:** numbered 1 Prefill → 2 Checklist → 3 Valuation → 4 Label.
- **Sticky bar:** verdict plus **Confirm**.
- **Import → Apply** uses the same bar.

**9.5 Trades:**
- **Open positions:** cards with a lot bar filling toward the 5% cap (e.g. `NFLX · 3 lots · 2.9% of 5%`).
- **Closed trades:** a clean table.

**9.6 Alerts and Settings:**
- **Alerts:** activity rows.
- **Settings:** toggle rows. The §5 timing control shows the next local alert time.

**9.7 Process:**
1. **Mock-up first:** a static mock-up of Home and Research, at phone and desktop width, published as a private Artifact page for approval.
2. **Restyle:** only after approval.
3. **New screens:** built in the new style from the start.

## 10. Build order

One commit per step, each with tests (`venv/bin/python -m unittest discover -s tests -t .`) and an update to the root `CLAUDE.md`.

**End of every step:** the closing summary ends with the **next step's prompt** in a code block, ready to paste after `/clear`. Use this template, with N = the next unticked step:

```
Read docs/SPEC.md — it's the agreed spec for the Horizon signal system. Don't re-research or re-derive anything in it; the decisions are final unless I say otherwise.

Build step N only from §10. Read only the files you need. Add tests, run the suite, update the root CLAUDE.md, tick step N in the spec, and commit (spec included). Then stop, summarise in a few lines, and end with the prompt for the next step.
```

Exceptions: step 2's prompt says to stop for approval after publishing the mock-up (no commit until approved), and step 3's prompt names the approved mock-up's Artifact link.

- [x] **1. Sizing:**
  - account-size tier in `compute_gate`
  - portfolio value set to the current NAV
  - `get_account_summary` added to `CLAUDE_PROMPT` and parsed
  - Tiered commission estimate
- [x] **2. Mock-up:** Home and Research Artifact. Approved 2026-11-28: https://claude.ai/artifact/Rx5fy6DU8jUd5UvYYdnLTS
- [x] **3. Design system, app frame, restyle of existing views**
- [x] **4. Alert delivery:** timing modes, NYSE calendar, one summary push, ntfy click URL
- [x] **5. Signal engine:**
  - arming rule
  - RSI rising 1
  - volume tolerance
  - Value/Swing
  - ADD gating
  - profit-only SELL, thesis EXIT
  - Candidate / Written off
- [x] **6. Backtest:** harness and results page, then promote the winners to the defaults. Run 2026-11-28 (`backtest.py`, page `/#/backtest`):
  - **Final:** armed window 5, **volume 80%** (the user's call, best over 2016 → Nov 2026 in one run), **(a) no Value exit** (same SELL rule), **(b) no Swing stop**. Step 7's Pine uses these.
  - The grid's plateau rule had kept 90%. An invested cap and a loss time limit were tested and rejected by the user, to stay close to Terry's plan.
  - Out of sample (2024 → Nov 2026), chosen vs Terry ST vs SPY: CAGR 5.2% / 0.1% / 16.1%, max drawdown 23.3% / 9.9% / 19.0%, invested 96% / 33% / 100%.
- [x] **7. Pine:** both scripts to the final rules (signals.py engine, Value/Swing, Quality, Auto risk, Tiered fees, lot table, 5% cap, profit-only SELL, EXIT). `tests/test_pine.py` runs the Pine engine lines against `signals.evaluate`.
- [x] **8. Research automation:** Terry PDF import, weekly Prefill job. Research → Import reads the Weekly Summary and ST/LT Current PDFs (USD stocks, no ETFs); new and reappearing Written-off tickers are Prefilled with a valuation and wait for **Confirm** (`confirmed = 0`, ignored by the Buy list and decisions until then). Weekly Prefill (fifth scheduler, Sat 08:00 ET, on by default) re-runs holdings + confirmed Candidates in place and refreshes the research date; a changed label waits for Confirm. Home shows the Terry import's age.

## Open items

- **Backtest misses the §0 drawdown and invested targets:** the account sits ~95% invested, and its drawdown is about twice Terry's. Accepted by the user on 2026-11-28 to stay close to Terry's plan: no invested cap, no time limit.

- **Which Horizon instance is live:** this Mac's `data/horizon.db` has only 2 trades and no fills, and its nightly auto-update is failing (`cannot run ssh`). Confirm before relying on local trade data. IBKR (connector or statement) is the source of truth for trades.
- **ntfy:** app and topic already set up on the live instance. Still to do there: set **Open Horizon on tap** (`ntfy_click_url`, the Tailscale address) in Settings → Alert Notifications.
