import { get, fmtDate, fmtDaysSince, fmtDateTime, fmtCcy, fxRate, lotAmount } from "../utils.js";
import { gateTone, gateIcon, riskTone, actionTone, lotsFor, ringGeometry, bandNote, fmtLocalWhen } from "../ui.js";

// The technicals cards are reference material, not a daily read — the alerts job
// checks these conditions itself now. Collapsed by default, with the thresholds
// that matter summarised on the header line; the choice is remembered.
const RULES_KEY = "horizon.home.rulesOpen";

const RECENT_ALERTS = 5; // enough to see the week without turning Home into a log

// §1 of the spec: average invested 40–60%.
const BAND_LO = 40;
const BAND_HI = 60;

function readRulesOpen() {
  try { return localStorage.getItem(RULES_KEY) === "1"; } catch (e) { return false; }
}

export const Home = {
  props: ["gate"],
  data() {
    return {
      trades: null,
      perf: null,
      alerts: null,
      alertSettings: null,
      smSchedule: null,
      research: null,
      portfolio: { value: 0, currency: "AUD" },
      maxPositionPct: 5,
      fxRates: {},
      rulesOpen: readRulesOpen(),
    };
  },
  computed: {
    // ── Greeting ────────────────────────────────────────────────────────────
    today() {
      return new Date().toLocaleDateString("en-AU", { weekday: "long", day: "numeric", month: "long" });
    },
    greeting() {
      const h = new Date().getHours();
      return h < 12 ? "Good morning" : (h < 18 ? "Good afternoon" : "Good evening");
    },

    // ── Gate banner ─────────────────────────────────────────────────────────
    tone() { return gateTone(this.gate); },
    toneIcon() { return gateIcon(this.gate); },
    headline() {
      if (!this.gate) return "NO CHECK YET";
      return { OK: "CAN TRADE", CAUTION: "CAUTION", NO_TRADE: "NO TRADE" }[this.gate.crash_risk] || "—";
    },
    riskLevel() { return this.gate && this.gate.position_size_level; },
    riskTone() { return riskTone(this.riskLevel); },
    lotPct() {
      if (this.gate && this.gate.crash_risk === "OK" && this.gate.position_size_pct) {
        return Number(this.gate.position_size_pct);
      }
      return null;
    },
    baseCcy() { return (this.portfolio.currency || "AUD").toUpperCase(); },
    lotBase() {
      if (this.lotPct == null || !this.portfolio.value) return null;
      return this.portfolio.value * this.lotPct / 100;
    },
    capBase() {
      if (!this.portfolio.value) return null;
      return this.portfolio.value * this.maxPositionPct / 100;
    },
    nextAlert() {
      const s = this.alertSettings;
      if (!s || !s.next_check_at) return null;
      const when = fmtLocalWhen(s.next_check_at);
      const note = s.next_check_mode === "before" ? "before the close" : "after the close";
      return { when, note: s.alert_enabled ? note : "push alerts are off" };
    },

    // ── Tiles ───────────────────────────────────────────────────────────────
    openTrades() { return this.trades ? this.trades.filter(t => !t.exit_date) : null; },
    // Each open position's cost in the portfolio currency, as % of portfolio.
    openPcts() {
      if (!this.openTrades || !this.portfolio.value) return null;
      return this.openTrades.map(t => {
        const fx = fxRate(this.fxRates, t.currency || "USD", this.baseCcy);
        if (fx == null || !t.entry_price || !t.shares) return null;
        return (t.entry_price * t.shares + (Number(t.entry_fee) || 0)) * fx / this.portfolio.value * 100;
      });
    },
    investedBase() {
      if (!this.openPcts) return null;
      return this.openPcts.reduce((a, p) => a + (p || 0), 0) * this.portfolio.value / 100;
    },
    investedPct() {
      if (this.investedBase == null) return null;
      return this.investedBase / this.portfolio.value * 100;
    },
    ring() { return ringGeometry(this.investedPct ?? 0, BAND_LO, BAND_HI); },
    band() { return bandNote(this.investedPct, BAND_LO, BAND_HI); },
    bandLo() { return BAND_LO; },
    bandHi() { return BAND_HI; },
    lotCount() {
      if (!this.openPcts || this.lotPct == null) return null;
      return this.openPcts.reduce((a, p) => a + (lotsFor(p, this.lotPct) || 0), 0);
    },

    // Two different questions, which is why both are here: avg ROI weights every
    // closed trade equally (is the *method* working?), ROC weights by money
    // (what did the account actually earn this year?).
    overall() { return this.perf ? this.perf.overall : null; },
    avgRoi() { return this.overall ? this.overall.avg_roi : null; },
    closedCount() { return this.overall ? this.overall.closed : null; },
    winCount() { return this.overall ? this.overall.wins : null; },
    roc() { return this.overall ? this.overall.return_on_capital : null; },
    yearPl() { return this.overall ? this.overall.year_pl_base : null; },
    perfYear() { return this.perf ? this.perf.year : new Date().getFullYear(); },

    // ── Recent alerts ───────────────────────────────────────────────────────
    // Failure rows (a price fetch that didn't land) carry no action and aren't
    // something to act on, so they stay on the Alerts tab.
    recentAlerts() {
      if (!this.alerts) return null;
      return this.alerts
        .filter(r => r.ok && r.action)
        .sort((a, b) => String(b.sent_at || "").localeCompare(String(a.sent_at || "")))
        .slice(0, RECENT_ALERTS);
    },

    smLastRun() {
      if (!this.smSchedule) return null;
      return this.smSchedule.last_run || this.smSchedule.last_auto_run || null;
    },
    // Terry import: dated by the newest PDF applied. He publishes weekly, so the
    // same bands as the 13F.
    terryAsOf() { return (this.research && this.research.last_import && this.research.last_import.as_of) || null; },
    terryAge() {
      if (!this.terryAsOf) return null;
      const d = Math.floor((Date.now() - new Date(this.terryAsOf + "T00:00:00")) / 86400000);
      return isNaN(d) ? null : d;
    },
    terryTone() {
      if (this.terryAge == null) return "amber";
      return this.terryAge <= 8 ? "green" : (this.terryAge <= 15 ? "amber" : "red");
    },
    researchPending() { return (this.research && this.research.pending) || 0; },
    smAge() {
      if (!this.smLastRun) return null;
      const d = Math.floor((Date.now() - new Date(this.smLastRun)) / 86400000);
      return isNaN(d) ? null : d;
    },
    // Weekly job: a week old is expected, two weeks means it stopped.
    smTone() {
      if (this.smAge == null) return "amber";
      return this.smAge <= 8 ? "green" : (this.smAge <= 15 ? "amber" : "red");
    },
  },
  async mounted() {
    // One parallel batch; each call may fail on its own and only blanks its own
    // tile. Nothing here fetches prices.
    const settle = (p) => p.catch(e => { console.error(e); return null; });
    const [trades, perf, alerts, alertSettings, sm, portfolio, maxPct, fx, research] = await Promise.all([
      settle(get("/api/trades")),
      settle(get(`/api/trades/performance?year=${new Date().getFullYear()}`)),
      settle(get(`/api/alerts/log?limit=${RECENT_ALERTS * 4}`)),
      settle(get("/api/alerts/settings")),
      settle(get("/api/smart-money/schedule")),
      settle(get("/api/settings/portfolio")),
      settle(get("/api/settings/max-position-pct")),
      settle(get("/api/settings/fx-rates")),
      settle(get("/api/research-import/info")),
    ]);
    this.research = research;
    this.trades = trades;
    this.perf = perf;
    this.alerts = alerts || [];
    this.alertSettings = alertSettings;
    this.smSchedule = sm;
    if (portfolio) {
      this.portfolio = { value: Number(portfolio.value) || 0, currency: portfolio.currency || "AUD",
                         lot_currency: portfolio.lot_currency || "USD" };
    }
    this.maxPositionPct = Number(maxPct) || 5;
    this.fxRates = fx || {};
  },
  methods: {
    go(path) { this.$router.push(path); },
    toggleRules() {
      this.rulesOpen = !this.rulesOpen;
      try { localStorage.setItem(RULES_KEY, this.rulesOpen ? "1" : "0"); } catch (e) { /* private mode */ }
    },
    signClass(n) {
      if (n == null) return "";
      return n > 0 ? "text-green" : (n < 0 ? "text-red" : "");
    },
    signed(n, digits = 1) {
      if (n == null) return "—";
      const v = Number(n);
      return `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(digits)}%`;
    },
    money(n) { return fmtCcy(n, this.baseCcy); },
    // A lot or cap in the lot currency (Settings → Position Sizing), US$ by default.
    lotMoney(n) {
      const l = lotAmount(n, this.portfolio, this.fxRates);
      return l ? fmtCcy(l.main[0], l.main[1]) : "—";
    },
    actionTone,
    alertSub(r) {
      const where = r.bucket === "HELD" ? "held" : "watchlist";
      return `${fmtDaysSince(r.sent_at)} · ${where}${r.kind ? ` · ${r.kind}` : ""}`;
    },
  },
  setup() { return { fmtDate, fmtDaysSince, fmtDateTime }; },
  template: `
    <div>
      <div class="greeting">
        <p class="eyebrow">{{ today }}</p>
        <h1>{{ greeting }}</h1>
      </div>

      <!-- Gate banner: status, risk, lot in dollars, next alert. -->
      <section class="card gate-banner" aria-label="Market gate">
        <span class="icon-badge lg" :class="tone"><hz-icon :name="toneIcon"></hz-icon></span>
        <div class="gate-main">
          <p class="eyebrow">Market gate</p>
          <p class="big" :class="tone">{{ headline }}</p>
          <p class="muted" v-if="!gate">Run today's Market Check to set the gate.</p>
          <p class="muted" v-else-if="lotPct != null">
            Risk <strong :class="'text-' + (riskTone === 'amber' ? 'orange' : riskTone)">{{ riskLevel }}</strong>
            · lot {{ lotPct }}%<template v-if="portfolio.value"> of {{ money(portfolio.value) }} = <strong style="color: var(--text)">{{ lotMoney(lotBase) }}</strong></template>
            · cap {{ maxPositionPct }}% per stock<template v-if="capBase != null"> ({{ lotMoney(capBase) }})</template>
          </p>
          <p class="muted" v-else-if="gate.crash_risk === 'CAUTION'">Crash signals are mixed — proceed with care.</p>
          <p class="muted" v-else-if="gate.crash_risk === 'NO_TRADE'">Crash conditions — sit on your hands today.</p>
        </div>
        <div class="next-alert" v-if="nextAlert">
          <hz-icon name="clock"></hz-icon>
          <div>
            <p class="eyebrow">Next alert</p>
            <p style="font-weight: 600">{{ nextAlert.when }}</p>
            <p class="muted small">{{ nextAlert.note }}</p>
          </div>
        </div>
        <router-link to="/market-check" class="btn">Market Check</router-link>
      </section>

      <!-- Stat tiles: each is a way through to the tab that owns the number. -->
      <section class="tiles" aria-label="Stats">
        <div class="card stat-tile ring-tile wide" role="link" tabindex="0"
             @click="go('/trades')" @keyup.enter="go('/trades')">
          <svg class="ring" width="112" height="112" viewBox="0 0 140 140" role="img"
               :aria-label="(investedPct != null ? Math.round(investedPct) + '% invested' : 'Invested unknown') + ', target band ' + bandLo + ' to ' + bandHi + '%'">
            <circle class="track" cx="70" cy="70" r="52" fill="none" stroke-width="12"></circle>
            <circle class="band" cx="70" cy="70" r="64" fill="none" stroke-width="5"
                    :stroke-dasharray="ring.band" :stroke-dashoffset="ring.bandOffset" transform="rotate(-90 70 70)"></circle>
            <circle class="value" cx="70" cy="70" r="52" fill="none" stroke-width="12" stroke-linecap="round"
                    :stroke-dasharray="ring.value" transform="rotate(-90 70 70)"></circle>
            <text x="70" y="78" text-anchor="middle" font-size="26">{{ investedPct != null ? Math.round(investedPct) + '%' : '—' }}</text>
          </svg>
          <div>
            <p class="eyebrow">Invested</p>
            <p style="margin: 4px 0 0; font-weight: 600" v-if="investedBase != null">{{ money(investedBase) }} of {{ money(portfolio.value) }}</p>
            <p style="margin: 4px 0 0" class="muted" v-else>Set a portfolio value</p>
            <p class="note"><span class="text-green" aria-hidden="true">━</span> target {{ bandLo }}–{{ bandHi }}%</p>
            <p v-if="band" class="note" :class="band.tone === 'green' ? 'text-green' : 'text-orange'">{{ band.arrow }} {{ band.text }}</p>
          </div>
        </div>

        <div class="card stat-tile" role="link" tabindex="0" @click="go('/trades')" @keyup.enter="go('/trades')">
          <span class="icon-badge blue"><hz-icon name="layers"></hz-icon></span>
          <div>
            <p class="eyebrow">Positions · lots</p>
            <p class="big">{{ openTrades ? openTrades.length : '—' }}
              <small v-if="lotCount != null">· {{ lotCount }} lot{{ lotCount === 1 ? '' : 's' }}</small></p>
          </div>
        </div>

        <div class="card stat-tile" role="link" tabindex="0" @click="go('/trades')" @keyup.enter="go('/trades')"
             title="Mean ROI across every closed trade — each trade counts once, regardless of size.">
          <span class="icon-badge" :class="avgRoi < 0 ? 'red' : 'green'"><hz-icon name="trend"></hz-icon></span>
          <div>
            <p class="eyebrow">Avg ROI</p>
            <p class="big" :class="signClass(avgRoi)">{{ signed(avgRoi) }}</p>
            <p class="note">{{ closedCount != null ? closedCount + ' closed' : 'all-time' }}<template v-if="winCount != null"> · {{ winCount }} wins</template></p>
          </div>
        </div>

        <div class="card stat-tile wide" role="link" tabindex="0" @click="go('/trades')" @keyup.enter="go('/trades')"
             title="Realised P/L this year as a share of portfolio value.">
          <span class="icon-badge amber"><hz-icon name="percent"></hz-icon></span>
          <div>
            <p class="eyebrow">Return on capital</p>
            <p class="big" v-if="roc != null" :class="signClass(roc)">{{ signed(roc) }}</p>
            <p class="big muted" v-else style="font-size: 18px">Set portfolio</p>
            <p class="note">{{ perfYear }} realised<template v-if="yearPl != null"> · {{ money(yearPl) }}</template></p>
          </div>
        </div>
      </section>

      <div class="home-cols">
        <!-- Recent alerts — the BUY / ADD / SELL the phone was actually sent. -->
        <section class="card span-2" aria-labelledby="h-alerts">
          <div class="card-head">
            <h2 id="h-alerts">Recent alerts</h2>
            <div class="spacer"></div>
            <router-link to="/alerts" class="small" style="font-weight: 600">All alerts</router-link>
          </div>
          <ul v-if="recentAlerts && recentAlerts.length" class="list">
            <li v-for="r in recentAlerts" :key="r.id" class="list-row clickable" tabindex="0"
                @click="go('/alerts')" @keyup.enter="go('/alerts')">
              <span class="dot" :class="actionTone(r.action)" aria-hidden="true"></span>
              <span class="status-pill action" :class="actionTone(r.action)">{{ r.action }}</span>
              <div class="list-main">
                <p class="list-title">{{ r.ticker }}</p>
                <p class="list-sub">{{ alertSub(r) }}</p>
              </div>
              <span v-if="r.provisional" class="status-pill sm amber">Provisional</span>
              <span class="chev" aria-hidden="true">›</span>
            </li>
          </ul>
          <p v-else-if="recentAlerts" class="empty">
            No alerts yet. Research a stock or open a trade and the check watches it from then on.
          </p>
          <p v-else class="empty">Loading…</p>
        </section>

        <!-- Data freshness: the one thing that silently goes stale. -->
        <section class="card" aria-labelledby="h-fresh">
          <h2 id="h-fresh" style="margin-bottom: 6px">Data freshness</h2>
          <ul class="list">
            <li class="list-row clickable" tabindex="0" @click="go('/research?tab=import')" @keyup.enter="go('/research?tab=import')">
              <span class="icon-badge sm" :class="terryTone"><hz-icon name="download"></hz-icon></span>
              <div class="list-main">
                <p class="list-title">Terry import</p>
                <p class="list-sub" v-if="terryAsOf">files of {{ fmtDate(terryAsOf) }}<template v-if="researchPending"> · {{ researchPending }} waiting for Confirm</template></p>
                <p class="list-sub" v-else>no import yet — Research → Import</p>
              </div>
              <span class="status-pill sm" :class="terryTone">{{ terryAsOf ? fmtDaysSince(terryAsOf) : 'never' }}</span>
            </li>
            <li class="list-row clickable" tabindex="0" @click="go('/smart-money')" @keyup.enter="go('/smart-money')">
              <span class="icon-badge sm" :class="smTone"><hz-icon name="people"></hz-icon></span>
              <div class="list-main">
                <p class="list-title">Smart money 13F</p>
                <p class="list-sub" v-if="smLastRun">{{ fmtDateTime(smLastRun) }}</p>
                <p class="list-sub" v-else>no run recorded — update from Smart Money</p>
              </div>
              <span class="status-pill sm" :class="smTone">{{ smLastRun ? fmtDaysSince(smLastRun) : 'never' }}</span>
            </li>
            <li class="list-row clickable" tabindex="0" @click="go('/settings')" @keyup.enter="go('/settings')">
              <span class="icon-badge sm" :class="smSchedule && smSchedule.enabled ? 'green' : 'amber'"><hz-icon name="refresh"></hz-icon></span>
              <div class="list-main">
                <p class="list-title">Weekly auto-update</p>
                <p class="list-sub" v-if="smSchedule && smSchedule.enabled">next {{ fmtDateTime(smSchedule.next_run) }} · {{ smSchedule.timezone }}</p>
                <p class="list-sub" v-else>off — 13Fs land in bursts, weekly keeps it current</p>
              </div>
              <span class="status-pill sm" :class="smSchedule && smSchedule.enabled ? 'green' : 'grey'">{{ smSchedule && smSchedule.enabled ? 'On' : 'Off' }}</span>
            </li>
          </ul>
        </section>
      </div>

      <!-- Technicals reference. The alerts job checks these itself, so it stays
           folded away until you want to read the thresholds. -->
      <section class="card rules-card">
        <div class="card-head collapsible" role="button" tabindex="0" :aria-expanded="rulesOpen ? 'true' : 'false'"
             @click="toggleRules" @keyup.enter="toggleRules">
          <h2>Technicals <span class="chev">{{ rulesOpen ? '▾' : '▸' }}</span></h2>
          <span v-if="!rulesOpen" class="rules-summary">
            <span class="text-green">Buy</span> RSI &lt; 35 · STO &lt; 20 · fast over slow
            <span class="rules-sep">|</span>
            <span class="text-red">Sell</span> RSI &gt; 70 · STO &gt; 80 · slow over fast
            <span class="rules-sep">|</span>
            <span class="text-orange">Stop</span> 7%
          </span>
        </div>

        <div v-if="rulesOpen" class="grid-2 rules-body">
          <div>
            <h3 class="text-green">Buy technicals</h3>
            <ul class="rule-list">
              <li>RSI &lt; 35 <span class="muted">(preferably &lt; 30)</span></li>
              <li>RSI ticking up</li>
              <li>STO Fast &lt; 20</li>
              <li>STO Crossover: Fast over Slow</li>
            </ul>
          </div>
          <div>
            <h3 class="text-red">Sell technicals</h3>
            <ul class="rule-list">
              <li>RSI &gt; 70 then cross below 70</li>
              <li>STO Fast &gt; 80</li>
              <li>STO Crossover: Slow over Fast</li>
            </ul>
            <h4 style="margin: 14px 0 4px">Risk management</h4>
            <ul class="rule-list">
              <li>Stop Loss &gt; 7% from Buy Price</li>
            </ul>
          </div>
        </div>
      </section>
    </div>
  `,
};
