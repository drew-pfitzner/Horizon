import { get, post, put, del, isoToday, fmtDate, fmtMoney, fmtPct, fmtNum, fmtShares, sortRows, toggleSortState } from "../utils.js";
import { TradeImport } from "./TradeImport.js";
import { lotsFor, capFill } from "../ui.js";

const MONTHS = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];

export const Trades = {
  components: { TradeImport },
  props: ["gate"],
  data() {
    return {
      tab: "log",
      trades: [],
      perf: null,
      year: new Date().getFullYear(),
      modalMode: null,   // 'new' | 'edit' | 'exit' | null
      form: this._emptyTrade(),
      saving: false,
      message: null,
      messageClass: "",
      pendingDelete: null,
      logSort: { key: null, dir: "asc" },
      perfSort: { key: null, dir: "asc" },
      portfolio: { value: 0, currency: "AUD" },
      portfolioDraft: { value: 0, currency: "AUD" },
      editingPortfolio: false,
      savingPortfolio: false,
      portfolioMsg: null,
      portfolioMsgClass: "",
      maxPositionPct: 5,
      commission: { per_share: 0.0035, minimum: 0.35, max_pct: 1.0, fees_per_share: 0.0002 },
      fxRates: {},
    };
  },
  async mounted() {
    await Promise.all([this.loadTrades(), this.loadPerf(), this.loadPortfolio(), this.loadMax(),
                       this.loadCommission(), this.loadFx()]);
    const q = this.$route.query;
    if (q.tab === "import" || q.tab === "perf") this.tab = q.tab;
    if (q.new === "1") {
      this.modalMode = "new";
      this.form = {
        ...this._emptyTrade(),
        ticker: q.ticker || "",
        company_name: q.company || "",
        strategy: q.strategy || "TRADE",
        entry_price: q.price ? Number(q.price) : null,
        position_size_pct: q.position ? Number(q.position) : null,
      };
    }
  },
  watch: {
    year() { this.loadPerf(); },
  },
  computed: {
    // Open positions render as cards (§9.5); the table below is closed trades.
    openPositions() {
      return this.trades.filter(t => !t.exit_date)
        .sort((a, b) => (this.livePosPct(b) || 0) - (this.livePosPct(a) || 0));
    },
    closedTrades() { return this.sortedTrades.filter(t => t.exit_date); },
    lotPct() {
      const g = this.gate;
      return g && g.crash_risk === "OK" && g.position_size_pct ? Number(g.position_size_pct) : null;
    },
    sortedTrades() {
      if (this.logSort.key) return sortRows(this.trades, this.logSort.key, this.logSort.dir);
      return [...this.trades].sort((a, b) => {
        const aOpen = !a.exit_date, bOpen = !b.exit_date;
        if (aOpen !== bOpen) return aOpen ? -1 : 1;
        return (b.entry_date || "").localeCompare(a.entry_date || "");
      });
    },
    sortedMonths() {
      if (!this.perf) return [];
      const months = this.perf.months.map((m, i) => ({ ...m, _idx: i, _label: MONTHS[i] }));
      if (!this.perfSort.key) return months;
      return sortRows(months, this.perfSort.key, this.perfSort.dir);
    },
    monthsList() { return MONTHS; },
    formFxRate() {
      const tradeCcy = (this.form.currency || "USD").toUpperCase();
      const baseCcy = (this.portfolio.currency || "AUD").toUpperCase();
      return this.fxRate(tradeCcy, baseCcy);
    },
    formEntryNotional() {
      const p = Number(this.form.entry_price), s = Number(this.form.shares);
      if (!p || !s) return null;
      return p * s;
    },
    formEntryFee() {
      if (this.formEntryNotional == null) return null;
      return this.resolveFee(Number(this.form.entry_price), Number(this.form.shares), this.form.entry_fee);
    },
    formExitNotional() {
      const p = Number(this.form.exit_price), s = Number(this.form.shares);
      if (!p || !s) return null;
      return p * s;
    },
    formExitFee() {
      if (this.formExitNotional == null) return null;
      return this.resolveFee(Number(this.form.exit_price), Number(this.form.shares), this.form.exit_fee);
    },
    // What the position actually cost — commission included, matching the basis
    // the server uses for ROI.
    formCostTradeCcy() {
      if (this.formEntryNotional == null) return null;
      return this.formEntryNotional + (this.formEntryFee || 0);
    },
    // Net P/L preview for a closed trade, both commissions taken out.
    formNetPl() {
      if (this.formExitNotional == null || this.formCostTradeCcy == null) return null;
      return (this.formExitNotional - (this.formExitFee || 0)) - this.formCostTradeCcy;
    },
    formNetRoi() {
      if (this.formNetPl == null || !this.formCostTradeCcy) return null;
      return this.formNetPl / this.formCostTradeCcy * 100;
    },
    formCostBaseCcy() {
      if (this.formCostTradeCcy == null || this.formFxRate == null) return null;
      return this.formCostTradeCcy * this.formFxRate;
    },
    formPosPct() {
      if (!this.portfolio.value || this.formCostBaseCcy == null) return null;
      return this.formCostBaseCcy / this.portfolio.value * 100;
    },
    formPosOverMax() {
      return this.formPosPct != null && this.formPosPct > this.maxPositionPct;
    },
    sizeReference() {
      if (!this.portfolio.value) return [];
      const baseCcy = (this.portfolio.currency || "AUD").toUpperCase();
      const tradeCcy = (this.form.currency || "USD").toUpperCase();
      const fxBaseToTrade = this.fxRate(baseCcy, tradeCcy);
      const tiers = [1, 2, 3, this.maxPositionPct].filter((v, i, a) => a.indexOf(v) === i).sort((a, b) => a - b);
      return tiers.map(pct => {
        const inBase = this.portfolio.value * pct / 100;
        const inTrade = fxBaseToTrade != null ? inBase * fxBaseToTrade : null;
        return { pct, inBase, inTrade, baseCcy, tradeCcy, isMax: pct === this.maxPositionPct };
      });
    },
  },
  methods: {
    _emptyTrade() {
      return {
        id: null, ticker: "", company_name: "", sector: "", industry: "",
        strategy: "TRADE", currency: "USD",
        entry_date: isoToday(), entry_price: null, shares: null, position_size_pct: null,
        exit_date: null, exit_price: null,
        entry_fee: null, exit_fee: null,   // null = derive from the commission %
        notes: "",
      };
    },
    async loadTrades() {
      try { this.trades = await get("/api/trades"); } catch (e) { console.error(e); }
    },
    async loadPerf() {
      try { this.perf = await get(`/api/trades/performance?year=${this.year}`); } catch (e) { console.error(e); }
    },
    async loadPortfolio() {
      try {
        const p = await get("/api/settings/portfolio");
        this.portfolio = { value: Number(p.value) || 0, currency: p.currency || "AUD" };
        this.portfolioDraft = { ...this.portfolio };
      } catch (e) { console.error(e); }
    },
    async loadMax() {
      try { this.maxPositionPct = Number(await get("/api/settings/max-position-pct")) || 5; } catch (e) { console.error(e); }
    },
    async loadCommission() {
      try {
        const c = await get("/api/settings/commission");
        if (c) this.commission = c;
      } catch (e) { console.error(e); }
    },
    // Mirrors _fee() in routes/trades.py and fees.tiered_commission: an
    // explicit value wins, otherwise the IBKR Tiered estimate for the order.
    resolveFee(price, shares, stored) {
      if (stored !== null && stored !== undefined && stored !== "" && !isNaN(stored)) return Number(stored);
      const q = Math.abs(Number(shares) || 0), value = q * Math.abs(Number(price) || 0);
      if (!q || !value) return 0;
      const c = this.commission;
      const base = Math.min(Math.max(q * c.per_share, c.minimum), value * c.max_pct / 100);
      return base + q * c.fees_per_share;
    },
    async loadFx() {
      try { this.fxRates = await get("/api/settings/fx-rates") || {}; } catch (e) { console.error(e); }
    },
    fmtCcy(n, ccy) {
      if (n == null || isNaN(n)) return "—";
      try {
        return Number(n).toLocaleString("en-US", {
          style: "currency", currency: ccy || "USD",
          minimumFractionDigits: 2, maximumFractionDigits: 2,
        });
      } catch (e) {
        return `${ccy} ${Number(n).toFixed(2)}`;
      }
    },
    fxRate(from, to) {
      from = (from || "USD").toUpperCase();
      to = (to || "USD").toUpperCase();
      if (from === to) return 1;
      const entry = this.fxRates[`${from}_${to}`];
      if (entry && entry.rate) return Number(entry.rate);
      const inv = this.fxRates[`${to}_${from}`];
      if (inv && inv.rate) return 1 / Number(inv.rate);
      return null;
    },
    livePosPct(t) {
      if (!this.portfolio.value || !t.entry_price || !t.shares) return null;
      const fx = this.fxRate(t.currency || "USD", this.portfolio.currency);
      if (fx == null) return null;
      const notional = t.entry_price * t.shares;
      const cost = notional + this.resolveFee(t.entry_price, t.shares, t.entry_fee);
      return (cost * fx) / this.portfolio.value * 100;
    },
    posLots(t) { return lotsFor(this.livePosPct(t), this.lotPct); },
    posFill(t) { return capFill(this.livePosPct(t), this.maxPositionPct) * 100; },
    posTone(t) {
      const p = this.livePosPct(t);
      if (p == null) return "blue";
      return p > this.maxPositionPct ? "amber" : "blue";
    },
    posCellClass(t) {
      const pct = this.livePosPct(t);
      if (pct == null) return "";
      return pct > this.maxPositionPct ? "pos-warn" : "";
    },
    editPortfolio() {
      this.portfolioDraft = { ...this.portfolio };
      this.editingPortfolio = true;
      this.portfolioMsg = null;
      this.$nextTick(() => {
        if (this.$refs.portfolioInput) this.$refs.portfolioInput.focus();
      });
    },
    cancelEditPortfolio() {
      this.editingPortfolio = false;
      this.portfolioMsg = null;
    },
    async savePortfolio() {
      this.savingPortfolio = true;
      this.portfolioMsg = null;
      try {
        const r = await put("/api/settings/portfolio", {
          value: Number(this.portfolioDraft.value) || 0,
          currency: (this.portfolioDraft.currency || "AUD").toUpperCase(),
        });
        this.portfolio = { value: Number(r.value) || 0, currency: r.currency };
        this.editingPortfolio = false;
        await Promise.all([this.loadTrades(), this.loadFx()]);
        this.portfolioMsg = `Saved · recalculated ${r.recomputed || 0} open trades`;
        this.portfolioMsgClass = "text-green";
        setTimeout(() => { this.portfolioMsg = null; }, 3500);
      } catch (e) {
        this.portfolioMsg = `Error: ${e.message}`;
        this.portfolioMsgClass = "text-red";
      } finally {
        this.savingPortfolio = false;
      }
    },
    // An import rewrites rows underneath the log and the monthly figures, so
    // both are reloaded rather than patched.
    async onImported() {
      await Promise.all([this.loadTrades(), this.loadPerf(), this.loadFx()]);
    },
    sortLog(col) { toggleSortState(this.logSort, col); },
    sortPerf(col) { toggleSortState(this.perfSort, col); },
    openNew() { this.modalMode = "new"; this.form = this._emptyTrade(); },
    openEdit(t) { this.modalMode = "edit"; this.form = { ...this._emptyTrade(), ...t }; },
    async onTickerBlur() { await this.prefillCompany(false); },
    async prefillCompany(force) {
      const t = (this.form.ticker || "").trim().toUpperCase();
      if (!t) return;
      try {
        const data = await get(`/api/company/${t}${force ? "?refresh=1" : ""}`);
        if (!data) return;
        if (force || !this.form.company_name) this.form.company_name = data.company_name || this.form.company_name;
        if (force || !this.form.sector) this.form.sector = data.sector || this.form.sector;
        if (force || !this.form.industry) this.form.industry = data.industry || this.form.industry;
      } catch (e) { console.error(e); }
    },
    closeModal() { this.modalMode = null; this.message = null; },
    payload() {
      const p = { ...this.form };
      ["entry_price", "shares", "position_size_pct", "exit_price",
       "entry_fee", "exit_fee"].forEach(k => {
        if (p[k] === "" || p[k] == null) p[k] = null;
        else p[k] = Number(p[k]);
      });
      p.ticker = (p.ticker || "").toUpperCase();
      return p;
    },
    async save() {
      if (!this.form.ticker) { this.message = "Ticker required"; this.messageClass = "text-red"; return; }
      this.saving = true;
      this.message = null;
      try {
        if (this.form.id) {
          await put(`/api/trades/${this.form.id}`, this.payload());
        } else {
          await post("/api/trades", this.payload());
        }
        this.message = "Saved";
        this.messageClass = "text-green";
        await Promise.all([this.loadTrades(), this.loadPerf(), this.loadFx()]);
        setTimeout(() => this.closeModal(), 600);
      } catch (e) {
        this.message = `Error: ${e.message}`;
        this.messageClass = "text-red";
      } finally {
        this.saving = false;
      }
    },
    askDelete(t) { this.pendingDelete = t; },
    cancelDelete() { this.pendingDelete = null; },
    async confirmDelete() {
      const t = this.pendingDelete;
      if (!t) return;
      try {
        await del(`/api/trades/${t.id}`);
        this.pendingDelete = null;
        await Promise.all([this.loadTrades(), this.loadPerf()]);
      } catch (e) {
        alert(e.message);
        this.pendingDelete = null;
      }
    },
    winLossClass(s) {
      if (s === "WIN") return "badge green";
      if (s === "LOSS") return "badge red";
      return "badge";
    },
    monthCell(month) {
      if (!this.perf) return null;
      return this.perf.months.find(m => m.month === month);
    },
  },
  template: `
    <div>
      <div class="portfolio-bar">
        <div v-if="!editingPortfolio" class="portfolio-display" @click="editPortfolio" title="Click to edit portfolio value">
          <div class="portfolio-label">Portfolio</div>
          <div class="portfolio-amount" v-if="portfolio.value">
            {{ fmtMoney(portfolio.value) }}
            <span class="portfolio-currency">{{ portfolio.currency }}</span>
          </div>
          <div class="portfolio-amount placeholder" v-else>
            Click to set portfolio value
          </div>
          <div v-if="portfolioMsg" :class="portfolioMsgClass" class="portfolio-msg">{{ portfolioMsg }}</div>
        </div>
        <div v-else class="portfolio-editor">
          <div class="portfolio-label">Portfolio</div>
          <div class="portfolio-editor-row">
            <input
              ref="portfolioInput"
              type="number"
              step="0.01"
              v-model.number="portfolioDraft.value"
              class="portfolio-input"
              @keydown.enter="savePortfolio"
              @keydown.esc="cancelEditPortfolio">
            <select v-model="portfolioDraft.currency" class="portfolio-currency-select">
              <option value="AUD">AUD</option>
              <option value="USD">USD</option>
              <option value="EUR">EUR</option>
              <option value="GBP">GBP</option>
              <option value="NZD">NZD</option>
              <option value="CAD">CAD</option>
            </select>
          </div>
          <div class="portfolio-actions">
            <button class="btn-primary" :disabled="savingPortfolio" @click="savePortfolio">
              {{ savingPortfolio ? 'Saving…' : 'Save' }}
            </button>
            <button class="btn-ghost" @click="cancelEditPortfolio">Cancel</button>
          </div>
        </div>
      </div>

      <div class="toolbar">
        <h1 style="margin: 0;">Trades</h1>
        <div class="spacer"></div>
        <button class="btn-primary" @click="openNew">+ Log Trade</button>
      </div>

      <div class="subtabs">
        <button :class="{ active: tab === 'log' }" @click="tab = 'log'">Trade Log</button>
        <button :class="{ active: tab === 'perf' }" @click="tab = 'perf'">Performance</button>
        <button :class="{ active: tab === 'import' }" @click="tab = 'import'">Import</button>
      </div>

      <trade-import v-if="tab === 'import'" @imported="onImported"></trade-import>

      <div v-if="tab === 'log'">
        <div class="section-title" v-if="openPositions.length">
          <h2>Open positions</h2><span class="status-pill sm grey">{{ openPositions.length }}</span>
        </div>
        <div class="positions" v-if="openPositions.length">
          <div v-for="t in openPositions" :key="'o' + t.id" class="card position-card" role="button" tabindex="0"
               @click="openEdit(t)" @keyup.enter="openEdit(t)">
            <div class="pos-head">
              <span class="pos-ticker">{{ t.ticker }}</span>
              <span class="pos-co">{{ t.company_name }}</span>
              <span class="badge">{{ t.strategy }}</span>
            </div>
            <div class="pos-line">
              <template v-if="posLots(t) != null">{{ posLots(t) }} lot{{ posLots(t) === 1 ? '' : 's' }} · </template>
              <template v-if="livePosPct(t) != null"><strong :class="{ 'text-orange': livePosPct(t) > maxPositionPct }">{{ livePosPct(t).toFixed(1) }}%</strong> of {{ maxPositionPct }}%</template>
              <span v-else class="muted">set a portfolio value to size it</span>
              <span v-if="livePosPct(t) != null && livePosPct(t) > maxPositionPct" class="text-orange"> · over cap</span>
            </div>
            <div class="meter" role="img" :aria-label="livePosPct(t) != null ? livePosPct(t).toFixed(1) + '% of the ' + maxPositionPct + '% cap' : 'size unknown'">
              <div class="meter-fill" :class="posTone(t)" :style="{ width: posFill(t) + '%' }"></div>
            </div>
            <div class="pos-meta">
              <span>{{ fmtShares(t.shares) }} @ {{ fmtMoney(t.entry_price) }} <span class="badge">{{ t.currency || 'USD' }}</span></span>
              <span>since {{ fmtDate(t.entry_date) }}</span>
            </div>
          </div>
        </div>

        <div class="section-title" v-if="closedTrades.length">
          <h2>Closed trades</h2><span class="status-pill sm grey">{{ closedTrades.length }}</span>
        </div>
        <div class="card" v-if="closedTrades.length">
          <div class="table-wrap"><table class="table">
            <thead>
              <tr>
                <sort-th col="ticker" :sort="logSort" @sort="sortLog">Ticker</sort-th>
                <sort-th col="strategy" :sort="logSort" @sort="sortLog">Strat</sort-th>
                <sort-th col="currency" :sort="logSort" @sort="sortLog">Cur</sort-th>
                <sort-th col="entry_date" :sort="logSort" @sort="sortLog">Entry</sort-th>
                <sort-th col="entry_price" :sort="logSort" @sort="sortLog" :num="true">Px In</sort-th>
                <sort-th col="shares" :sort="logSort" @sort="sortLog" :num="true">Shares</sort-th>
                <sort-th col="position_size_pct" :sort="logSort" @sort="sortLog" :num="true">Pos %</sort-th>
                <sort-th col="exit_date" :sort="logSort" @sort="sortLog">Exit</sort-th>
                <sort-th col="exit_price" :sort="logSort" @sort="sortLog" :num="true">Px Out</sort-th>
                <sort-th col="pl_dollar" :sort="logSort" @sort="sortLog" :num="true">P/L</sort-th>
                <sort-th col="roi_pct" :sort="logSort" @sort="sortLog" :num="true">ROI</sort-th>
                <sort-th col="win_loss" :sort="logSort" @sort="sortLog">W/L</sort-th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="t in closedTrades" :key="t.id" class="clickable" @click="openEdit(t)">
                <td>
                  <strong>{{ t.ticker }}</strong>
                  <div class="text-muted" style="font-size: 0.8rem;">{{ t.company_name }}</div>
                </td>
                <td><span class="badge">{{ t.strategy }}</span></td>
                <td><span class="badge">{{ t.currency || 'USD' }}</span></td>
                <td>{{ fmtDate(t.entry_date) }}</td>
                <td class="num">{{ fmtMoney(t.entry_price) }}</td>
                <td class="num">{{ fmtShares(t.shares) }}</td>
                <td class="num" :class="posCellClass(t)" :title="livePosPct(t) != null && livePosPct(t) > maxPositionPct ? 'Above max ' + maxPositionPct + '%' : ''">
                  <template v-if="livePosPct(t) != null">{{ livePosPct(t).toFixed(2) }}%</template>
                  <template v-else-if="t.position_size_pct">{{ t.position_size_pct }}%</template>
                  <template v-else>—</template>
                </td>
                <td>{{ t.exit_date ? fmtDate(t.exit_date) : '—' }}</td>
                <td class="num">{{ fmtMoney(t.exit_price) }}</td>
                <td class="num" :class="{ 'text-green': t.pl_dollar > 0, 'text-red': t.pl_dollar < 0 }">
                  {{ fmtMoney(t.pl_dollar) }}
                </td>
                <td class="num" :class="{ 'text-green': t.roi_pct > 0, 'text-red': t.roi_pct < 0 }">
                  {{ t.roi_pct != null ? t.roi_pct.toFixed(2) + '%' : '—' }}
                </td>
                <td><span :class="winLossClass(t.win_loss)">{{ t.win_loss || 'HOLD' }}</span></td>
                <td>
                  <button class="btn-danger sm" @click.stop="askDelete(t)" title="Delete">Delete</button>
                </td>
              </tr>
            </tbody>
          </table></div>
        </div>
        <div class="empty" v-if="!trades.length">No trades yet. Click "+ Log Trade" to start.</div>
      </div>

      <div v-if="tab === 'perf' && perf">
        <div class="card">
          <div class="toolbar">
            <label style="margin: 0;">Year:</label>
            <input type="number" v-model.number="year" style="width: 100px;">
          </div>

          <div class="grid-6">
            <div class="stat">
              <div class="label">Open</div>
              <div class="value">{{ perf.overall.open }}</div>
            </div>
            <div class="stat">
              <div class="label">Closed</div>
              <div class="value">{{ perf.overall.closed }}</div>
            </div>
            <div class="stat">
              <div class="label">Win Rate</div>
              <div class="value">{{ perf.overall.win_rate }}%</div>
            </div>
            <div class="stat">
              <div class="label">Avg ROI</div>
              <div class="value" :class="{ 'text-green': perf.overall.avg_roi > 0, 'text-red': perf.overall.avg_roi < 0 }">
                {{ perf.overall.avg_roi }}%
              </div>
            </div>
            <div class="stat" :title="year + ' realized P/L (' + fmtCcy(perf.overall.year_pl_base, perf.overall.portfolio_currency) + ') ÷ portfolio value (' + fmtCcy(perf.overall.portfolio_value, perf.overall.portfolio_currency) + ')'">
              <div class="label">Return on Capital · {{ year }}</div>
              <div class="value" v-if="perf.overall.return_on_capital != null" :class="{ 'text-green': perf.overall.return_on_capital > 0, 'text-red': perf.overall.return_on_capital < 0 }">
                {{ perf.overall.return_on_capital }}%
              </div>
              <div class="value text-muted" v-else style="font-size: 1rem;">Set portfolio</div>
            </div>
            <div class="stat" title="All-time compound annual growth rate — annualized growth of implied starting equity (portfolio value minus all realized gains) to the current portfolio value, since your first trade.">
              <div class="label">CAGR · all-time</div>
              <div class="value" v-if="perf.overall.cagr != null" :class="{ 'text-green': perf.overall.cagr > 0, 'text-red': perf.overall.cagr < 0 }">
                {{ perf.overall.cagr }}%
              </div>
              <div class="value text-muted" v-else style="font-size: 1rem;">—</div>
            </div>
          </div>

          <h3 style="margin-top: 1rem;">{{ perf.year }} by Month</h3>
          <div class="table-wrap"><table class="table">
            <thead>
              <tr>
                <sort-th col="month" :sort="perfSort" @sort="sortPerf">Month</sort-th>
                <sort-th col="open_count" :sort="perfSort" @sort="sortPerf" :num="true">Opened</sort-th>
                <sort-th col="closed_count" :sort="perfSort" @sort="sortPerf" :num="true">Closed</sort-th>
                <sort-th col="wins" :sort="perfSort" @sort="sortPerf" :num="true">Wins</sort-th>
                <sort-th col="losses" :sort="perfSort" @sort="sortPerf" :num="true">Losses</sort-th>
                <sort-th col="total_pl" :sort="perfSort" @sort="sortPerf" :num="true">P/L</sort-th>
                <sort-th col="total_roi" :sort="perfSort" @sort="sortPerf" :num="true">ROI</sort-th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="m in sortedMonths" :key="m.month">
                <td>{{ m._label }}</td>
                <td class="num">{{ m.open_count }}</td>
                <td class="num">{{ m.closed_count }}</td>
                <td class="num text-green">{{ m.wins }}</td>
                <td class="num text-red">{{ m.losses }}</td>
                <td class="num" :class="{ 'text-green': m.total_pl > 0, 'text-red': m.total_pl < 0 }">
                  {{ fmtMoney(m.total_pl) }}
                </td>
                <td class="num" :class="{ 'text-green': m.total_roi > 0, 'text-red': m.total_roi < 0 }">
                  {{ m.total_roi.toFixed(2) }}%
                </td>
              </tr>
            </tbody>
          </table></div>
        </div>
      </div>

      <div v-if="modalMode" class="modal-backdrop" @click.self="closeModal">
        <div class="modal">
          <h2>
            <span v-if="modalMode === 'new'">Log Trade</span>
            <span v-else-if="modalMode === 'exit'">Log Exit — {{ form.ticker }}</span>
            <span v-else>Edit Trade — {{ form.ticker }}</span>
          </h2>

          <div class="grid-2">
            <div class="field">
              <label>Ticker</label>
              <input type="text" v-model="form.ticker" @blur="onTickerBlur">
            </div>
            <div class="field">
              <label>Company <button type="button" class="btn-ghost" style="font-size: 0.75rem; padding: 0 0.4rem; margin-left: 0.4rem;" :disabled="!form.ticker" @click="prefillCompany(true)" title="Refetch company/sector/industry from SEC/local sources">Prefill</button></label>
              <input type="text" v-model="form.company_name">
            </div>
            <div class="field">
              <label>Sector</label>
              <input type="text" v-model="form.sector">
            </div>
            <div class="field">
              <label>Industry</label>
              <input type="text" v-model="form.industry">
            </div>
            <div class="field">
              <label>Strategy</label>
              <select v-model="form.strategy">
                <option value="TRADE">Trade</option>
                <option value="INVEST">Invest</option>
              </select>
            </div>
            <div class="field">
              <label>Currency</label>
              <select v-model="form.currency">
                <option value="USD">USD</option>
                <option value="AUD">AUD</option>
              </select>
            </div>
            <div class="field">
              <label>Entry Date</label>
              <input type="date" v-model="form.entry_date">
            </div>
            <div class="field">
              <label>Entry Price</label>
              <input type="number" step="0.0001" v-model.number="form.entry_price">
            </div>
            <div class="field">
              <label>Shares</label>
              <input type="number" step="0.0001" v-model.number="form.shares">
            </div>
            <div class="field">
              <label>Entry Fee
                <span class="text-muted" style="font-weight: 400; font-size: .75rem;">— blank = IBKR Tiered estimate</span>
              </label>
              <input type="number" step="0.0001" v-model.number="form.entry_fee"
                     :placeholder="formEntryFee != null ? formEntryFee.toFixed(4) : 'auto'"
                     title="Buy commission in trade currency. Leave blank to estimate it from the IBKR Tiered schedule in Settings; enter 0 if the entry price already includes it.">
            </div>
            <div class="field">
              <label>Exit Date</label>
              <input type="date" v-model="form.exit_date">
            </div>
            <div class="field">
              <label>Exit Price</label>
              <input type="number" step="0.0001" v-model.number="form.exit_price">
            </div>
            <div class="field">
              <label>Exit Fee
                <span class="text-muted" style="font-weight: 400; font-size: .75rem;">— blank = IBKR Tiered estimate</span>
              </label>
              <input type="number" step="0.0001" v-model.number="form.exit_fee"
                     :placeholder="formExitFee != null ? formExitFee.toFixed(4) : 'auto'"
                     title="Sell commission in trade currency. Leave blank to estimate it from the IBKR Tiered schedule in Settings.">
            </div>
          </div>

          <div class="position-summary" v-if="formEntryNotional != null">
            <div class="position-summary-main">
              <div class="position-stat" v-if="!portfolio.value">
                <div class="stat-label">Cost incl. fee</div>
                <div class="stat-value">{{ fmtCcy(formCostTradeCcy, (form.currency || 'USD').toUpperCase()) }}</div>
              </div>
              <div class="position-stat" v-if="formExitNotional != null">
                <div class="stat-label">Net proceeds</div>
                <div class="stat-value">
                  {{ fmtCcy(formExitNotional - (formExitFee || 0), (form.currency || 'USD').toUpperCase()) }}
                </div>
                <div class="stat-note text-muted">
                  {{ fmtCcy(formExitNotional, (form.currency || 'USD').toUpperCase()) }}
                  − {{ fmtCcy(formExitFee, (form.currency || 'USD').toUpperCase()) }} fee
                </div>
              </div>
              <div class="position-stat" v-if="formNetPl != null">
                <div class="stat-label">Net P/L</div>
                <div class="stat-value" :class="{ 'text-green': formNetPl > 0, 'text-red': formNetPl < 0 }">
                  {{ fmtCcy(formNetPl, (form.currency || 'USD').toUpperCase()) }}
                </div>
                <div class="stat-note" :class="formNetPl > 0 ? 'text-green' : 'text-red'">
                  {{ formNetRoi != null ? formNetRoi.toFixed(2) + '%' : '' }}
                </div>
              </div>
            </div>
          </div>

          <div class="position-summary" v-if="portfolio.value">
            <div class="position-summary-main">
              <div class="position-stat">
                <div class="stat-label">Position Size</div>
                <div class="stat-value" :class="{ 'pos-warn-text': formPosOverMax }">
                  <template v-if="formPosPct != null">{{ formPosPct.toFixed(2) }}%</template>
                  <template v-else>—</template>
                </div>
                <div v-if="formPosOverMax" class="stat-note text-orange">
                  Above max {{ maxPositionPct }}%
                </div>
              </div>
              <div class="position-stat">
                <div class="stat-label">Trade Cost ({{ (form.currency || 'USD').toUpperCase() }})</div>
                <div class="stat-value">{{ fmtCcy(formCostTradeCcy, (form.currency || 'USD').toUpperCase()) }}</div>
                <div class="stat-note text-muted" v-if="formEntryFee">
                  incl. {{ fmtCcy(formEntryFee, (form.currency || 'USD').toUpperCase()) }} fee
                </div>
              </div>
              <div class="position-stat" v-if="(form.currency || 'USD').toUpperCase() !== (portfolio.currency || 'AUD').toUpperCase()">
                <div class="stat-label">Trade Cost ({{ (portfolio.currency || 'AUD').toUpperCase() }})</div>
                <div class="stat-value">
                  {{ fmtCcy(formCostBaseCcy, (portfolio.currency || 'AUD').toUpperCase()) }}
                </div>
                <div v-if="formFxRate != null" class="stat-note text-muted">
                  {{ (form.currency || 'USD').toUpperCase() }}/{{ (portfolio.currency || 'AUD').toUpperCase() }} @ {{ (1 / formFxRate).toFixed(4) }}
                </div>
              </div>
            </div>

            <div class="position-reference" v-if="sizeReference.length">
              <div class="reference-label">Reference — what each tier is worth:</div>
              <table class="reference-table">
                <thead>
                  <tr>
                    <th>%</th>
                    <th class="num">{{ (portfolio.currency || 'AUD').toUpperCase() }}</th>
                    <th class="num" v-if="(form.currency || 'USD').toUpperCase() !== (portfolio.currency || 'AUD').toUpperCase()">
                      {{ (form.currency || 'USD').toUpperCase() }}
                    </th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="r in sizeReference" :key="r.pct" :class="{ 'tier-max': r.isMax }">
                    <td><strong>{{ r.pct }}%</strong><span v-if="r.isMax" class="text-orange" style="font-size: .75em; margin-left: .3rem;">max</span></td>
                    <td class="num">{{ fmtCcy(r.inBase, r.baseCcy) }}</td>
                    <td class="num" v-if="r.tradeCcy !== r.baseCcy">
                      {{ r.inTrade != null ? fmtCcy(r.inTrade, r.tradeCcy) : '—' }}
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>

          <div class="field">
            <label>Notes</label>
            <textarea v-model="form.notes"></textarea>
          </div>

          <div class="modal-actions">
            <span :class="messageClass" style="margin-right: auto;">{{ message }}</span>
            <button v-if="modalMode === 'edit' && form.id" class="btn-danger" @click="askDelete(form); closeModal()">Delete</button>
            <button @click="closeModal">Cancel</button>
            <button class="btn-primary" :disabled="saving" @click="save">
              {{ saving ? 'Saving...' : 'Save' }}
            </button>
          </div>
        </div>
      </div>

      <div class="modal-backdrop" v-if="pendingDelete" @click.self="cancelDelete">
        <div class="modal">
          <h3>Delete trade?</h3>
          <p>This will permanently remove the trade entry for <strong>{{ pendingDelete.ticker }}</strong>.</p>
          <div class="toolbar">
            <button class="btn-danger" @click="confirmDelete">Delete</button>
            <button class="btn-ghost" @click="cancelDelete">Cancel</button>
          </div>
        </div>
      </div>
    </div>
  `,
  setup() { return { fmtDate, fmtMoney, fmtPct, fmtNum, fmtShares }; },
};
