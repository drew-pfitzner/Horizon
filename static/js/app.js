import { Home } from "./views/Home.js";
import { MarketCheck } from "./views/MarketCheck.js";
import { Research } from "./views/Research.js";
import { Valuation } from "./views/Valuation.js";
import { Alerts } from "./views/Alerts.js";
import { Trades } from "./views/Trades.js";
import { SmartMoney } from "./views/SmartMoney.js";
import { Settings } from "./views/Settings.js";
import { Backtest } from "./views/Backtest.js";
import { get, isoToday, fmtCcy, fxRate, fmtDaysSince, lotAmount } from "./utils.js";
import { ICONS, NAV, TAB_COUNT, navActive, navTitle, gateTone, gateIcon, gatePill, actionTone } from "./ui.js";

const BELL_ROWS = 5;
const BELL_KEY = "horizon.bell.seen";
function readSeen() { try { return localStorage.getItem(BELL_KEY) || ""; } catch (e) { return ""; } }

const { createApp } = Vue;
const { createRouter, createWebHashHistory } = VueRouter;

const router = createRouter({
  history: createWebHashHistory(),
  scrollBehavior(to, from, saved) { return saved || { top: 0 }; },
  routes: [
    { path: "/", component: Home },
    { path: "/market-check", component: MarketCheck },
    { path: "/research", component: Research },
    { path: "/research/:id", component: Research, props: true },
    { path: "/valuation", component: Valuation },
    { path: "/valuation/:ticker", component: Valuation, props: true },
    { path: "/alerts", component: Alerts },
    { path: "/trades", component: Trades },
    { path: "/smart-money", component: SmartMoney },
    { path: "/settings", component: Settings },
    { path: "/backtest", component: Backtest },
  ],
});

const app = createApp({
  data() {
    return { gate: undefined, gatePopOpen: false, moreOpen: false,
             bellOpen: false, alerts: [], bellSeen: readSeen(),
             searchQ: "",
             portfolio: { value: 0, currency: "AUD", lot_currency: "USD" }, maxPositionPct: 5, fxRates: {} };
  },
  computed: {
    path() { return this.$route.path; },
    navMain() { return NAV.filter(n => n.to !== "/settings"); },
    navSettings() { return NAV.find(n => n.to === "/settings"); },
    navTabs() { return NAV.slice(0, TAB_COUNT); },
    navMore() { return NAV.slice(TAB_COUNT); },
    moreActive() { return this.navMore.some(n => this.isActive(n)); },
    pageTitle() { return navTitle(this.path); },

    gateTone() { return gateTone(this.gate); },
    gateIcon() { return gateIcon(this.gate); },
    gatePillParts() {
      const l = this.gateLot;
      const lot = l ? fmtCcy(l.main[0], l.main[1]) : null;
      return gatePill(this.gate, lot);
    },
    gatePill() { return this.gatePillParts.long; },
    gatePillShort() { return this.gatePillParts.short; },
    gateHeadline() {
      if (!this.gate) return "NO CHECK";
      if (this.gate.crash_risk === "OK") return "CAN TRADE";
      if (this.gate.crash_risk === "CAUTION") return "CAUTION";
      if (this.gate.crash_risk === "NO_TRADE") return "NO TRADE";
      return "—";
    },
    gateSub() {
      if (!this.gate) return "Run today's Market Check to set the gate.";
      if (this.gate.crash_risk === "OK") {
        const lvl = this.gate.position_size_level;
        return lvl ? `${lvl} — ${this.gate.position_size_pct}% per stock (max ${this.maxPositionPct}%)` : "Cleared to trade.";
      }
      if (this.gate.crash_risk === "CAUTION") return "Crash signals mixed — proceed with care.";
      if (this.gate.crash_risk === "NO_TRADE") return "Crash conditions — sit on your hands.";
      return "";
    },
    gateBaseCcy() { return (this.portfolio.currency || "AUD").toUpperCase(); },
    gateLot() { return lotAmount(this.gateSizeBase, this.portfolio, this.fxRates); },
    gateMaxLot() { return lotAmount(this.gateMaxBase, this.portfolio, this.fxRates); },
    gateShowQuote() { return this.gateBaseCcy !== "USD"; },
    gateRate() { return fxRate(this.fxRates, this.gateBaseCcy, "USD"); },
    gatePct() {
      if (!this.gate || this.gate.crash_risk !== "OK") return null;
      const p = Number(this.gate.position_size_pct);
      return p || null;
    },
    gateSizeBase() {
      if (this.gatePct == null || !this.portfolio.value) return null;
      return this.portfolio.value * this.gatePct / 100;
    },
    gateSizeQuote() {
      if (this.gateSizeBase == null || this.gateRate == null) return null;
      return this.gateSizeBase * this.gateRate;
    },
    gateMaxBase() {
      if (this.gatePct == null || !this.portfolio.value || !this.maxPositionPct) return null;
      return this.portfolio.value * this.maxPositionPct / 100;
    },
    gateMaxQuote() {
      if (this.gateMaxBase == null || this.gateRate == null) return null;
      return this.gateMaxBase * this.gateRate;
    },

    // Bell: the last BUY/ADD/SELL the phone was actually sent (failed price
    // fetches carry no action and stay on the Alerts tab). "New" = sent since the
    // bell was last opened on this device.
    bellRows() {
      return (this.alerts || [])
        .filter(r => r.ok && r.action)
        .sort((a, b) => String(b.sent_at || "").localeCompare(String(a.sent_at || "")))
        .slice(0, BELL_ROWS);
    },
    bellNew() {
      return this.bellRows.filter(r => String(r.sent_at || "") > this.bellSeen).length;
    },
  },
  watch: {
    $route() { this.gatePopOpen = false; this.bellOpen = false; this.moreOpen = false; },
  },
  methods: {
    isActive(item) { return navActive(item, this.path); },
    actionTone,
    fmtDaysSince,
    searchTicker() {
      const t = (this.searchQ || "").trim().toUpperCase();
      if (!t) return;
      this.searchQ = "";
      document.activeElement && document.activeElement.blur && document.activeElement.blur();
      this.$router.push({ path: "/research", query: { ticker: t } });
    },
    toggleBell() {
      this.bellOpen = !this.bellOpen;
      if (this.bellOpen && this.bellRows.length) {
        this.bellSeen = String(this.bellRows[0].sent_at || "");
        try { localStorage.setItem(BELL_KEY, this.bellSeen); } catch (e) { /* private mode */ }
      }
    },
    async loadGate() {
      try {
        const data = await get(`/api/market-check/today?date=${isoToday()}`);
        this.gate = data;
      } catch (e) {
        console.error("loadGate", e);
        this.gate = null;
      }
    },
    async loadAlerts() {
      try { this.alerts = await get(`/api/alerts/log?limit=${BELL_ROWS * 4}`) || []; }
      catch (e) { this.alerts = []; }
    },
    async loadPortfolioFx() {
      try {
        const [portfolio, maxPct, fx] = await Promise.all([
          get("/api/settings/portfolio"),
          get("/api/settings/max-position-pct"),
          get("/api/settings/fx-rates"),
        ]);
        this.portfolio = { value: Number(portfolio.value) || 0, currency: portfolio.currency || "AUD",
                           lot_currency: portfolio.lot_currency || "USD" };
        this.maxPositionPct = Number(maxPct) || 5;
        this.fxRates = fx || {};
      } catch (e) { console.error("loadPortfolioFx", e); }
    },
  },
  setup() { return { fmtCcy }; },
  async mounted() {
    await Promise.all([this.loadGate(), this.loadPortfolioFx(), this.loadAlerts()]);
  },
});

// <hz-icon name="bell"> — the mock-up's stroke icons, inheriting currentColor.
// Decorative by default (aria-hidden); pass `small` for the 16px size.
app.component("hz-icon", {
  props: { name: { type: String, required: true }, small: { type: Boolean, default: false } },
  computed: { paths() { return ICONS[this.name] || ""; } },
  template: `<svg class="i" :class="{ 'i-sm': small }" viewBox="0 0 24 24" aria-hidden="true" focusable="false" v-html="paths"></svg>`,
});

// Global sortable table header component.
// Usage: <sort-th col="ticker" :sort="sort" @sort="toggleSort">Ticker</sort-th>
//        - `sort` is a reactive object { key, dir }
//        - emits `sort` with the column name; parent toggles state
//        - add :num="true" for right-aligned numeric columns
app.component("sort-th", {
  props: {
    col: { type: String, required: true },
    sort: { type: Object, required: true },
    num: { type: Boolean, default: false },
  },
  emits: ["sort"],
  computed: {
    active() { return this.sort && this.sort.key === this.col; },
    indicator() {
      if (!this.active) return " "; // em-space placeholder keeps width stable
      return this.sort.dir === "desc" ? "↓" : "↑";
    },
  },
  template: `
    <th :class="['sortable', num ? 'num' : '', active ? 'sort-active' : '']"
        @click="$emit('sort', col)">
      <span class="sort-label"><slot></slot></span>
      <span class="sort-ind">{{ indicator }}</span>
    </th>
  `,
});

app.use(router);
app.mount("#app");
