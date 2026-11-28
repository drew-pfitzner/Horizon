import { ResearchImport } from "./ResearchImport.js";
import { get, post, put, del, isoToday, fmtDate, daysSince, fmtDaysSince, decisionClass, decisionText, assessmentClass, statusClass, fmtPct, fmtMoney, sortRows, toggleSortState } from "../utils.js";

const FUND_FIELDS = [
  ["f_roa", "ROA > 8%"],
  ["f_roe", "ROE > 12%"],
  ["f_roi", "ROI > 8%"],
  ["f_npm", "Net Profit Margin > 0%"],
  ["f_eps_5yr", "EPS Growth Past 5 Yrs > 0%"],
  ["f_eps_1yr", "EPS Growth Past Yr > 0%"],
  ["f_eps_next", "EPS Growth Next Yr > 0%"],
  ["f_sales_5yr", "Sales Growth Past 5 Yrs > 0%"],
  ["f_current_ratio", "Current Ratio > 1"],
  ["f_debt_equity", "Debt to Equity < 0.4"],
];

// Spec §1 Quality label. Prefill sets it (7 of 10 and no veto → Candidate);
// the seg overrides it.
const DECISIONS = [
  { value: "CANDIDATE", label: "Candidate" },
  { value: "WRITTEN_OFF", label: "Written off" },
];
const QUALITY_MIN = 7;

export const Research = {
  props: ["id"],
  components: { ResearchImport },
  data() {
    return {
      tab: "list",    // 'list' | 'import' (list mode only)
      list: [],
      form: this._emptyForm(),
      mode: "list",   // 'list' | 'edit' | 'new'
      smHolders: null,
      smLoading: false,
      saving: false,
      saveError: null,
      pendingDelete: null,
      valuation: null,
      valuationPreview: false,
      prefillValuationInputs: null,  // stashed raw inputs; persisted when research is saved
      prefilling: false,
      prefillInfo: null,
      prefillError: null,
      listSort: { key: "updated_at", dir: "desc" },
      smSort: { key: "weight", dir: "desc" },
      picker: { open: false, ticker: "", match: null, checked: false },
    };
  },
  computed: {
    fundFields() { return FUND_FIELDS; },
    // Decorate each row with days_since and Value/Swing (price at the last
    // valuation vs its MOS; the alerts use the live close). signal_rank orders
    // Value → Swing → none, so the column's first click gives the useful order.
    listWithMeta() {
      return this.list.map(r => {
        const hasVal = r.valuation_mos != null && r.valuation_mos > 0 && r.current_price != null;
        const value = hasVal ? (r.current_price <= r.valuation_mos ? "Value" : "Swing") : null;
        return {
          ...r,
          days_since: daysSince(r.date_researched),
          signal: value,
          signal_rank: value === "Value" ? 0 : (value === "Swing" ? 1 : 2),
        };
      });
    },
    sortedList() { return sortRows(this.listWithMeta, this.listSort.key, this.listSort.dir); },
    // Rows a job wrote (Terry import, weekly Prefill) that wait for Confirm.
    pendingCount() { return this.list.filter(r => r.confirmed === 0).length; },
    // Days since the ticker currently open in the form was last researched.
    formDaysSince() { return daysSince(this.form.date_researched); },
    sortedHolders() {
      if (!this.smHolders) return [];
      return sortRows(this.smHolders.holders || [], this.smSort.key, this.smSort.dir);
    },
    sortedExited() {
      if (!this.smHolders) return [];
      return sortRows(this.smHolders.exited || [], this.smSort.key, this.smSort.dir);
    },
    fundamentalsScore() {
      return FUND_FIELDS.reduce((acc, [k]) => acc + (this.form[k] ? 1 : 0), 0);
    },
    isEdit() { return this.mode === "edit"; },
    isNew() { return this.mode === "new"; },
    // Map the CLI verdict string to a compact result pill (badge color + label).
    prefillBadge() {
      const v = (this.prefillInfo && this.prefillInfo.verdict) || "";
      if (v.startsWith("SKIP")) return { label: "Financial · Written off", color: "red" };
      if (v.startsWith("VETOED")) return { label: "Vetoed · Written off", color: "red" };
      if (this.prefillInfo && this.prefillInfo.label === "CANDIDATE") return { label: "Candidate", color: "green" };
      return { label: "Written off", color: "red" };
    },
    // Spec §1 Quality: at least 7 of 10 fundamentals and no veto (the veto
    // and financial-sector skip are only known after a Prefill).
    quality() {
      const p = this.prefillInfo;
      const veto = p && (p.financial ? `Financial sector (${p.sic_desc || "SIC 6000–6799"})`
                                     : (p.veto ? (p.veto_reason || "vetoed") : null));
      const pass = !veto && this.fundamentalsScore >= QUALITY_MIN;
      return { pass, veto, label: pass ? "CANDIDATE" : "WRITTEN_OFF" };
    },
    // Value / Swing from the valuation's price against its MOS. The alerts
    // re-decide this every day from the close.
    priceLabel() {
      const v = this.valuation;
      if (!v || v.valuation_mos == null || !(v.valuation_mos > 0) || v.current_price == null) return null;
      return v.current_price <= v.valuation_mos ? "Value" : "Swing";
    },
    decisions() { return DECISIONS; },
    decisionLabel() { return decisionText(this.form.decision); },
    decisionTone() { return this.form.decision === "CANDIDATE" ? "green" : "red"; },
    overridden() { return this.form.decision !== this.quality.label; },
    // The verdict on the sticky bar: what the checklist says, in words.
    verdict() {
      const q = this.quality;
      const v = this.valuation;
      const val = v && v.valuation_mos != null
        ? ` · price ${fmtMoney(v.current_price)} vs MOS ${fmtMoney(v.valuation_mos)}` : "";
      const pl = this.priceLabel ? ` · ${this.priceLabel}` : "";
      const feed = this.form.decision === "CANDIDATE" ? " · joins the Buy list" : "";
      const sub = `${this.fundamentalsScore}/10${q.veto ? " · " + q.veto : ""}${val}${pl}${feed}`;
      if (q.pass) return { tone: "green", icon: "check", title: "CANDIDATE", sub };
      return { tone: "red", icon: "x", title: "WRITTEN OFF", sub };
    },
  },
  methods: {
    _emptyForm() {
      const base = {
        id: null, ticker: "", company_name: "",
        date_researched: isoToday(),
        decision: "WRITTEN_OFF",
        notes: "",
      };
      [...FUND_FIELDS.map(x => x[0]),
       "market_cap_ok", "sm_holding_5pct", "sm_top3_increasing",
       "liquidity_ok", "tech_rsi_ok", "tech_sto_ok", "tech_cross_ok",
       "price_below_mos"].forEach(k => base[k] = false);
      return base;
    },
    setTab(t) {
      this.tab = t;
      this.$router.replace({ query: t === "import" ? { tab: "import" } : {} });
    },
    async openPending(r) {
      await this.loadList();
      const row = this.list.find(x => x.id === r.id);
      if (row) this.editForm(row);
    },
    async loadList() {
      try { this.list = await get("/api/research"); } catch (e) { console.error(e); }
    },
    // The Prefill banner (and any unsaved valuation preview) belongs to one
    // stock's editing session — drop it whenever we leave or re-enter the form,
    // otherwise the previous ticker's verdict/warnings linger on the next stock.
    clearPrefillState() {
      this.prefillInfo = null;
      this.prefillError = null;
      this.prefilling = false;
      this.valuationPreview = false;
      this.prefillValuationInputs = null;
    },
    newForm(prefillTicker) {
      this.form = this._emptyForm();
      if (prefillTicker) this.form.ticker = String(prefillTicker).trim().toUpperCase();
      this.clearPrefillState();
      this.smHolders = null;
      this.valuation = null;
      this.saveError = null;
      this.mode = "new";
      this.scrollTop();
      if (this.form.ticker) {
        // Kick off background lookups so company / valuation / SM data populate.
        this.fetchSmartMoney();
        this.fetchValuation();
        this.prefillCompany(false);
      }
    },
    sortList(col) { toggleSortState(this.listSort, col); },
    // Badge colour for the list's Value/Swing column: Value is where adds happen.
    signalClass(s) {
      if (s === "Value") return "badge green";
      if (s === "Swing") return "badge blue";
      return "badge";
    },
    decisionText,
    setDateToday() { this.form.date_researched = isoToday(); },
    // Colour the "Last Reviewed" cell/hint: muted when fresh, amber past ~90
    // days, red past ~180 — a nudge that the figures likely need another look.
    staleClass(n) {
      if (n == null) return "text-muted";
      if (n >= 180) return "text-red";
      if (n >= 90) return "text-orange";
      return "text-muted";
    },
    sortHolders(col) { toggleSortState(this.smSort, col); },
    openPicker() {
      this.picker = { open: true, ticker: "", match: null, checked: false };
      this.$nextTick(() => {
        const el = document.getElementById("research-picker-input");
        if (el) el.focus();
      });
    },
    closePicker() { this.picker.open = false; },
    onPickerInput() {
      const t = (this.picker.ticker || "").trim().toUpperCase();
      this.picker.match = t ? (this.list.find(r => (r.ticker || "").toUpperCase() === t) || null) : null;
      this.picker.checked = !!t;
    },
    pickerSubmit() {
      const t = (this.picker.ticker || "").trim().toUpperCase();
      if (!t) return;
      this.onPickerInput();
      const match = this.picker.match;
      this.picker.open = false;
      if (match) this.editForm(match);
      else this.newForm(t);
    },
    // Top-bar search lands here: the latest entry for the ticker, else a new one.
    // The query is dropped afterwards so Back / reload don't reopen it.
    openTicker(raw) {
      const t = String(raw || "").trim().toUpperCase();
      if (!t) return;
      const match = this.list.find(r => (r.ticker || "").toUpperCase() === t);
      if (match) this.editForm(match);
      else this.newForm(t);
      this.$router.replace({ path: this.$route.path, query: {} });
    },
    openExistingFromPicker() {
      if (!this.picker.match) return;
      const match = this.picker.match;
      this.picker.open = false;
      this.editForm(match);
    },
    startNewFromPicker() {
      const t = (this.picker.ticker || "").trim().toUpperCase();
      this.picker.open = false;
      this.newForm(t);
    },
    editForm(row) {
      this.form = { ...this._emptyForm(), ...row };
      this.clearPrefillState();
      Object.keys(this.form).forEach(k => {
        if (typeof row[k] === "number" && (k.startsWith("f_") || k.endsWith("_ok") || k === "price_below_mos" || k === "sm_holding_5pct" || k === "sm_top3_increasing" || k === "market_cap_ok")) {
          this.form[k] = row[k] === 1;
        }
      });
      this.smHolders = null;
      this.valuation = null;
      this.saveError = null;
      this.mode = "edit";
      this.scrollTop();
      this.fetchSmartMoney();
      this.fetchValuation();
    },
    scrollTop() {
      this.$nextTick(() => window.scrollTo({ top: 0, behavior: "auto" }));
    },
    cancel() { this.mode = "list"; this.smHolders = null; this.saveError = null; this.clearPrefillState(); },
    async onTickerBlur() {
      await Promise.all([this.fetchSmartMoney(), this.fetchValuation(), this.prefillCompany(false)]);
    },
    async prefillCompany(force) {
      const t = (this.form.ticker || "").trim().toUpperCase();
      if (!t) return;
      try {
        const data = await get(`/api/company/${t}${force ? "?refresh=1" : ""}`);
        if (!data) return;
        if (force || !this.form.company_name) this.form.company_name = data.company_name || this.form.company_name;
      } catch (e) { console.error(e); }
    },
    // Full SEC/EDGAR prefill: fills the objective checklist flags + company name,
    // and sets the label (Candidate / Written off) from Quality. Leaves
    // technicals and notes alone; the label seg can still override.
    async prefillResearch() {
      const t = (this.form.ticker || "").trim().toUpperCase();
      if (!t) return;
      this.prefilling = true;
      this.prefillError = null;
      this.prefillInfo = null;
      try {
        const d = await get(`/api/prefill/${t}`);
        // Bail if the form moved to another stock while the request was in flight,
        // so a stale response can't repaint the banner for the wrong ticker.
        if ((this.form.ticker || "").trim().toUpperCase() !== t) return;
        if (d.company_name) this.form.company_name = d.company_name;
        const flagKeys = [
          "f_roa", "f_roe", "f_roi", "f_npm", "f_eps_5yr", "f_eps_1yr", "f_eps_next",
          "f_sales_5yr", "f_current_ratio", "f_debt_equity",
          "market_cap_ok", "sm_holding_5pct", "price_below_mos",
        ];
        for (const k of flagKeys) {
          if (d.flags && k in d.flags) this.form[k] = !!d.flags[k];
        }
        this.prefillInfo = d;
        if (d.label) this.form.decision = d.label;
        await this.previewFromPrefill(d);
      } catch (e) {
        this.prefillError = e.message;
      } finally {
        this.prefilling = false;
      }
    },
    // Compute a live valuation from the prefill inputs so the Valuation Summary
    // shows the numbers Prefill used. The preview is stashed and persisted only
    // when you save the research (see _persistPrefilledValuation). Skipped for
    // financials and vetoes with no usable valuation (negative book equity); a
    // buyback-distorted veto still has a real valuation, so we show it with a
    // warning banner. The price_below_mos trade-gate flag stays false regardless.
    async previewFromPrefill(d) {
      const v = d && d.valuation;
      if (!v || d.financial || !d.has_valuation) return;
      const p = {
        current_price: v.current_price,
        required_return: v.required_return,
        total_equity_m: v.total_equity_m,
        shares_outstanding_m: v.shares_outstanding_m,
      };
      let hasRoe = false;
      for (let i = 1; i <= 5; i++) {
        p[`roe${i}`] = v[`roe${i}`];
        // prefill emits payout as % (e.g. 27); the API expects a decimal (0.27)
        p[`payout${i}`] = v[`payout${i}`] != null ? v[`payout${i}`] / 100 : null;
        if (v[`roe${i}`] != null) hasRoe = true;
      }
      if (!hasRoe || !(Number(p.shares_outstanding_m) > 0)) return;
      try {
        const result = await post("/api/valuation/preview", p);
        this.valuation = { ...result, current_price: v.current_price };
        this.valuationPreview = true;
        this.prefillValuationInputs = { ...p, company_name: d.company_name || this.form.company_name };
      } catch (e) { console.error(e); }
    },
    // Clear the objective/data-driven sections — fundamentals, company size /
    // smart money / liquidity flags, and the valuation summary — so you can
    // re-prefill or fill by hand from a clean slate. Keeps ticker, company name,
    // date, decision, notes and the smart-money lookup table untouched.
    clearFields() {
      FUND_FIELDS.forEach(([k]) => { this.form[k] = false; });
      ["market_cap_ok", "sm_holding_5pct", "sm_top3_increasing", "liquidity_ok", "price_below_mos"]
        .forEach(k => { this.form[k] = false; });
      this.valuation = null;
      this.clearPrefillState();
    },
    // Discard the prefilled (unsaved) valuation preview and restore any saved one.
    resetPrefilledValuation() {
      this.prefillValuationInputs = null;
      this.valuationPreview = false;
      this.fetchValuation();
    },
    // Persist a prefilled valuation preview when the research is saved, linking it
    // to the research record. No-op if nothing was prefilled or it's already saved.
    async _persistPrefilledValuation() {
      if (!this.prefillValuationInputs) return;
      const t = (this.form.ticker || "").trim().toUpperCase();
      if (!t) return;
      try {
        const body = {
          ...this.prefillValuationInputs,
          ticker: t,
          valuation_date: isoToday(),
        };
        if (this.form.id) body.research_id = this.form.id;
        const saved = await post("/api/valuation", body);
        this.valuation = saved || this.valuation;
        this.valuationPreview = false;
        this.prefillValuationInputs = null;
      } catch (e) { console.error(e); }
    },
    async fetchSmartMoney() {
      const t = (this.form.ticker || "").trim().toUpperCase();
      if (!t) { this.smHolders = null; return; }
      this.smLoading = true;
      try {
        const data = await get(`/api/smart-money/query/${t}?limit=10`);
        this.smHolders = data;
      } catch (e) {
        console.error(e);
        this.smHolders = null;
      } finally { this.smLoading = false; }
    },
    async fetchValuation() {
      const t = (this.form.ticker || "").trim().toUpperCase();
      if (!t) { this.valuation = null; return; }
      try {
        const data = await get(`/api/valuation/${t}`);
        this.valuation = data || null;
        this.valuationPreview = false;
      } catch (e) {
        console.error(e);
        this.valuation = null;
      }
    },
    payload() {
      const p = { ...this.form };
      Object.keys(p).forEach(k => {
        if (typeof p[k] === "boolean") p[k] = p[k] ? 1 : 0;
      });
      p.ticker = (p.ticker || "").toUpperCase();
      return p;
    },
    async _doSave() {
      if (!this.form.ticker) { this.saveError = "Ticker required"; return false; }
      this.saving = true;
      this.saveError = null;
      try {
        let data;
        if (this.mode === "edit" && this.form.id) {
          data = await put(`/api/research/${this.form.id}`, this.payload());
        } else {
          data = await post("/api/research", this.payload());
        }
        await this.loadList();
        // Update form id in case this was a new record, without full editForm reset
        this.form.id = data.id;
        this.mode = "edit";
        // Persist any prefilled valuation preview, now that we have a research id to link.
        await this._persistPrefilledValuation();
        return true;
      } catch (e) {
        this.saveError = e.message;
        return false;
      } finally {
        this.saving = false;
      }
    },
    async saveAndReturn() {
      const ok = await this._doSave();
      // _doSave has already persisted any prefilled valuation by this point.
      if (ok) { this.mode = "list"; this.smHolders = null; this.clearPrefillState(); }
    },
    askDelete(row) { this.pendingDelete = row; },
    cancelDelete() { this.pendingDelete = null; },
    async confirmDelete() {
      const row = this.pendingDelete;
      if (!row) return;
      try {
        await del(`/api/research/${row.id}`);
        this.pendingDelete = null;
        await this.loadList();
        if (this.form.id === row.id) this.cancel();
      } catch (e) {
        this.saveError = e.message;
        this.pendingDelete = null;
      }
    },
    async openValuation() {
      if (!this.form.ticker) { alert("Enter a ticker first."); return; }
      const ok = await this._doSave();
      if (!ok) return;
      const rid = this.form.id;
      const t = this.form.ticker.toUpperCase();
      this.$router.push(rid ? `/valuation/${t}?from_research=${rid}` : `/valuation/${t}`);
    },
  },
  watch: {
    "$route.query.ticker"(t) { if (t) this.openTicker(t); },
  },
  async mounted() {
    await this.loadList();
    if (this.id) {
      const row = this.list.find(r => String(r.id) === String(this.id));
      if (row) this.editForm(row);
    } else if (this.$route.query.ticker) {
      this.openTicker(this.$route.query.ticker);
    } else if (this.$route.query.tab === "import") {
      this.tab = "import";
    }
  },
  template: `
    <div>
      <div v-if="mode === 'list'">
        <div class="toolbar">
          <h1 style="margin: 0;">Research</h1>
          <div class="spacer"></div>
          <button class="btn-primary" @click="openPicker" v-if="tab === 'list'">+ New Research</button>
        </div>
        <div class="subtabs">
          <button :class="{ active: tab === 'list' }" @click="setTab('list')">Research</button>
          <button :class="{ active: tab === 'import' }" @click="setTab('import')">Import<template v-if="pendingCount"> · {{ pendingCount }}</template></button>
        </div>
        <research-import v-if="tab === 'import'" @changed="loadList" @open="openPending"></research-import>
        <template v-else>
        <div class="callout" v-if="pendingCount" style="margin-bottom: 12px">
          <hz-icon name="clock" small></hz-icon>
          {{ pendingCount }} waiting for Confirm — they don't feed the alerts until confirmed.
          <a href="#" @click.prevent="setTab('import')">Review</a>
        </div>
        <div class="card" v-if="list.length">
          <div class="table-wrap"><table class="table">
            <thead>
              <tr>
                <sort-th col="ticker" :sort="listSort" @sort="sortList">Ticker</sort-th>
                <sort-th col="date_researched" :sort="listSort" @sort="sortList">Date</sort-th>
                <sort-th col="days_since" :sort="listSort" @sort="sortList" :num="true">Last Reviewed</sort-th>
                <sort-th col="fundamentals_score" :sort="listSort" @sort="sortList">Score</sort-th>
                <sort-th col="decision" :sort="listSort" @sort="sortList">Label</sort-th>
                <sort-th col="signal_rank" :sort="listSort" @sort="sortList">Price</sort-th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="r in sortedList" :key="r.id" class="clickable" @click="editForm(r)">
                <td><strong>{{ r.ticker }}</strong> <span class="text-muted">{{ r.company_name }}</span></td>
                <td>{{ fmtDate(r.date_researched) }}</td>
                <td :class="staleClass(r.days_since)">{{ fmtDaysSince(r.date_researched) }}</td>
                <td><span class="score-pill">{{ r.fundamentals_score }}/10</span></td>
                <td><span :class="decisionClass(r.decision)">{{ decisionText(r.decision) }}</span>
                    <span class="status-pill sm amber" v-if="r.confirmed === 0" title="Written by a job; open it and Confirm">Waiting</span></td>
                <td>
                  <span :class="signalClass(r.signal)" v-if="r.signal"
                        :title="'At the valuation price · ' + (r.valuation_assessment || '—')">{{ r.signal }}</span>
                  <span class="text-muted" v-else>—</span>
                </td>
                <td>
                  <button class="btn-danger sm" @click.stop="askDelete(r)" title="Delete">Delete</button>
                </td>
              </tr>
            </tbody>
          </table></div>
        </div>
        <div class="empty" v-else>No research yet. Click "New Research" to start, or import Terry's PDFs.</div>
        </template>
      </div>

      <div v-else>
        <div class="research-head">
          <div class="title">
            <p class="eyebrow">
              {{ isEdit ? 'Research' : 'New research' }}<template v-if="form.date_researched"> · {{ fmtDaysSince(form.date_researched) }}</template>
            </p>
            <h1>{{ form.ticker || 'New ticker' }} <span class="co" v-if="form.company_name">{{ form.company_name }}</span></h1>
            <div class="pills">
              <span class="status-pill" :class="verdict.tone"><hz-icon :name="verdict.icon" small></hz-icon>{{ verdict.title }}</span>
              <span class="status-pill grey">{{ fundamentalsScore }}/10 fundamentals</span>
              <span class="status-pill" :class="decisionTone">{{ decisionLabel }}</span>
            </div>
          </div>
          <button class="btn-ghost" @click="cancel">‹ All research</button>
        </div>

        <!-- 1 · Prefill -->
        <section class="card" aria-labelledby="rs1">
          <div class="sec-head">
            <span class="sec-num" aria-hidden="true">1</span><h2 id="rs1">Prefill</h2>
            <div class="grow"></div>
            <button class="btn-ghost" @click="clearFields"
                    title="Clear fundamentals, company size / smart money / liquidity, and valuation (keeps ticker & company)">Clear</button>
            <button class="btn-primary" :disabled="!form.ticker || prefilling" @click="prefillResearch()"
                    title="Auto-fill fundamentals, company/SM/liquidity flags and valuation from SEC EDGAR">
              <hz-icon name="refresh" small></hz-icon>{{ prefilling ? 'Prefilling…' : 'Prefill' }}
            </button>
          </div>
          <div class="grid-4" style="margin-bottom: 4px">
            <div class="field">
              <label for="rs-ticker">Ticker</label>
              <input id="rs-ticker" type="text" v-model="form.ticker" @blur="onTickerBlur" placeholder="AAPL" autocapitalize="characters">
            </div>
            <div class="field">
              <label for="rs-co">Company</label>
              <input id="rs-co" type="text" v-model="form.company_name">
            </div>
            <div class="field">
              <label for="rs-date">Date researched
                <span v-if="formDaysSince != null" :class="staleClass(formDaysSince)" style="font-weight: 400;">· {{ fmtDaysSince(form.date_researched) }}</span>
              </label>
              <div style="display: flex; gap: 8px; align-items: stretch;">
                <input id="rs-date" type="date" v-model="form.date_researched" style="flex: 1; min-width: 0">
                <button type="button" class="btn-ghost" :disabled="formDaysSince === 0" @click="setDateToday"
                        title="Set the research date to today">Today</button>
              </div>
            </div>
          </div>

          <div class="callout red" v-if="prefillError"><hz-icon name="warn"></hz-icon><span class="text-red">Prefill: {{ prefillError }}</span></div>
          <div class="callout" v-if="prefillInfo" style="margin: 4px 0 0; flex-direction: column; gap: 4px">
            <div class="banner-head" style="display: flex; gap: 10px; align-items: center; flex-wrap: wrap">
              <strong>Prefilled</strong>
              <span class="badge" :class="prefillBadge.color">{{ prefillBadge.label }}</span>
            </div>
            <div v-if="prefillInfo.financial" class="text-red small">
              Financial sector ({{ prefillInfo.sic_desc }}) — equity-multiple model doesn't apply.
            </div>
            <div v-else-if="prefillInfo.veto && prefillInfo.has_valuation" class="text-red small">
              {{ prefillInfo.veto_reason }} — valuation shown below for reference, but
              treat any "undervalued" reading with caution. Price&lt;MOS stays unchecked.
            </div>
            <div v-else-if="prefillInfo.veto" class="text-red small">
              Valuation skipped — {{ prefillInfo.veto_reason }}.
            </div>
            <div class="muted small">
              Always double-check technicals, smart-money trend &amp; liquidity before trading.
            </div>
          </div>
        </section>

        <!-- 2 · Checklist -->
        <section class="card" aria-labelledby="rs2">
          <div class="sec-head">
            <span class="sec-num" aria-hidden="true">2</span><h2 id="rs2">Checklist</h2>
            <div class="grow"></div>
            <span class="status-pill" :class="fundamentalsScore >= 7 ? 'green' : (fundamentalsScore >= 5 ? 'amber' : 'red')">{{ fundamentalsScore }} of 10</span>
          </div>
          <div class="meter" role="img" :aria-label="fundamentalsScore + ' of 10 fundamentals pass'">
            <div class="meter-fill" :class="fundamentalsScore >= 7 ? '' : (fundamentalsScore >= 5 ? 'amber' : 'red')"
                 :style="{ width: (fundamentalsScore * 10) + '%' }"></div>
          </div>
          <div class="check-list">
            <label v-for="[key, label] in fundFields" :key="key" class="check-item" :class="{ checked: form[key] }">
              <input type="checkbox" v-model="form[key]">
              <span>{{ label }}</span>
            </label>
          </div>

          <h4 style="margin: 22px 0 10px">Company size, smart money, liquidity</h4>
          <div class="check-list">
            <label class="check-item" :class="{ checked: form.market_cap_ok }">
              <input type="checkbox" v-model="form.market_cap_ok"><span>Market Cap &gt; $1B</span>
            </label>
            <label class="check-item" :class="{ checked: form.sm_holding_5pct }">
              <input type="checkbox" v-model="form.sm_holding_5pct"><span>SM Holding &gt; 2% (preferably &gt;5%)</span>
            </label>
            <label class="check-item" :class="{ checked: form.sm_top3_increasing }">
              <input type="checkbox" v-model="form.sm_top3_increasing"><span>Top 3 SM Increasing Stake</span>
            </label>
            <label class="check-item" :class="{ checked: form.price_below_mos }">
              <input type="checkbox" v-model="form.price_below_mos"><span>Price &lt; Margin of Safety</span>
            </label>
          </div>

          <h4 style="margin: 22px 0 10px">Quality
            <span style="text-transform: none; letter-spacing: 0; font-weight: 500"> · 7 of 10 fundamentals and no veto</span></h4>
          <div class="crit-list">
            <div class="crit-row">
              <span class="crit-mark" :class="fundamentalsScore >= 7 ? 'pass' : 'fail'"><hz-icon :name="fundamentalsScore >= 7 ? 'check' : 'x'" small></hz-icon></span>
              <span class="crit-label">At least 7 of 10 fundamentals ({{ fundamentalsScore }})</span>
              <span class="sr-only">{{ fundamentalsScore >= 7 ? 'pass' : 'fail' }}</span>
            </div>
            <div class="crit-row">
              <span class="crit-mark" :class="quality.veto ? 'fail' : 'pass'"><hz-icon :name="quality.veto ? 'x' : 'check'" small></hz-icon></span>
              <span class="crit-label">{{ quality.veto || (prefillInfo ? 'No veto' : 'No veto (Prefill checks equity, ROE > 50% and financials)') }}</span>
              <span class="sr-only">{{ quality.veto ? 'fail' : 'pass' }}</span>
            </div>
          </div>
          <div class="verdict-pair">
            <span class="status-pill" :class="quality.pass ? 'green' : 'red'" style="height: 40px">
              <hz-icon :name="quality.pass ? 'check' : 'x'" small></hz-icon>{{ quality.pass ? 'CANDIDATE' : 'WRITTEN OFF' }}
            </span>
            <span v-if="priceLabel" class="status-pill" :class="priceLabel === 'Value' ? 'green' : 'blue'" style="height: 40px">
              <hz-icon :name="priceLabel === 'Value' ? 'shield' : 'trend'" small></hz-icon>{{ priceLabel === 'Value' ? 'VALUE · adds allowed' : 'SWING · no adds' }}
            </span>
          </div>

          <h4 style="margin: 22px 0 10px">Technicals · check in TradingView</h4>
          <div class="tech-ref">
            <div><strong>RSI</strong> — closed &lt; 35 in the last 5 days &amp; up on yesterday (the alerts check this daily)</div>
            <div><strong>STO Slow</strong> — &lt; 20 · <strong>STO Cross</strong> — Fast over Slow</div>
            <div><strong>Liquidity</strong> — Avg Daily Vol &gt; 10× your position size</div>
          </div>

          <div class="card-head" style="margin: 22px 0 6px; padding-top: 16px; border-top: 1px solid var(--line)">
            <hz-icon name="people" style="color: var(--muted)"></hz-icon>
            <h3 style="font-size: 15px">Smart money <span class="muted" style="font-weight: 400">· top 10 by weight<template v-if="smHolders && smHolders.quarter"> · {{ smHolders.quarter }}</template></span></h3>
            <div class="spacer"></div>
            <span class="status-pill grey sm">validation, not a gate</span>
            <button class="btn-ghost sm" @click="fetchSmartMoney" :disabled="!form.ticker || smLoading">{{ smLoading ? 'Loading…' : 'Refresh' }}</button>
          </div>
          <div v-if="smHolders && (smHolders.holders.length || smHolders.exited.length)" class="table-wrap">
            <table class="table">
              <thead>
                <tr>
                  <sort-th col="name" :sort="smSort" @sort="sortHolders">Guru</sort-th>
                  <sort-th col="firm" :sort="smSort" @sort="sortHolders">Firm</sort-th>
                  <sort-th col="weight" :sort="smSort" @sort="sortHolders" :num="true">Weight</sort-th>
                  <sort-th col="weight_change" :sort="smSort" @sort="sortHolders" :num="true">Δ Weight</sort-th>
                  <sort-th col="status" :sort="smSort" @sort="sortHolders">Status</sort-th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="h in sortedHolders" :key="h.name">
                  <td>{{ h.name }}</td>
                  <td class="text-muted">{{ h.firm }}</td>
                  <td class="num">{{ h.weight ? h.weight.toFixed(2) + '%' : '—' }}</td>
                  <td class="num" :class="statusClass(h.status)">
                    {{ h.weight_change != null ? (h.weight_change > 0 ? '+' : '') + h.weight_change.toFixed(2) + 'pp' : '—' }}
                  </td>
                  <td><span :class="statusClass(h.status)">{{ h.status }}</span></td>
                </tr>
                <tr v-for="e in sortedExited" :key="'x'+e.name">
                  <td>{{ e.name }}</td>
                  <td class="text-muted">{{ e.firm }}</td>
                  <td class="num text-muted">0.00%</td>
                  <td class="num text-red">{{ e.weight_change != null ? e.weight_change.toFixed(2) + 'pp' : '—' }}</td>
                  <td><span class="text-red">Exited</span></td>
                </tr>
              </tbody>
            </table>
          </div>
          <p class="empty" v-else-if="smHolders">No gurus hold {{ form.ticker }} this quarter.</p>
          <p class="empty" v-else>Type a ticker and press Refresh.</p>
        </section>

        <!-- 3 · Valuation -->
        <section class="card" aria-labelledby="rs3">
          <div class="sec-head">
            <span class="sec-num" aria-hidden="true">3</span><h2 id="rs3">Valuation</h2>
            <span class="muted small">equity multiple, 5 years</span>
            <div class="grow"></div>
            <button v-if="valuationPreview" class="btn-ghost" @click="resetPrefilledValuation" :disabled="saving" title="Discard the prefilled valuation">Reset</button>
            <button class="btn-ghost" @click="openValuation" :disabled="!form.ticker || saving"><hz-icon name="calc" small></hz-icon>{{ saving ? 'Saving…' : 'Edit valuation' }}</button>
          </div>
          <div v-if="valuation" class="val-tiles">
            <div class="val-cell">
              <p class="label">Current price</p>
              <div class="num">{{ fmtMoney(valuation.current_price) }}</div>
            </div>
            <div class="val-cell hl">
              <p class="label" style="color: var(--accent-soft)">MOS value</p>
              <div class="num">{{ fmtMoney(valuation.valuation_mos) }}</div>
            </div>
            <div class="val-cell">
              <p class="label">Discount</p>
              <div class="num" :class="valuation.discount_mos_pct >= 0 ? 'text-green' : 'text-red'">{{ (valuation.discount_mos_pct).toFixed(1) }}%</div>
            </div>
            <div class="val-cell">
              <p class="label">Assessment</p>
              <div class="num" style="font-size: 17px"><span :class="assessmentClass(valuation.assessment)">{{ valuation.assessment }}</span></div>
            </div>
          </div>
          <p class="muted small" style="margin: 0" v-if="!valuation">No valuation saved yet — Edit valuation saves this research first.</p>
          <p class="muted small" style="margin: 0" v-else-if="valuationPreview">From Prefill — saved when you Confirm (or open Edit valuation).</p>
          <p class="muted small" style="margin: 0" v-else>Last saved {{ valuation.valuation_date }}</p>
        </section>

        <!-- 4 · Label -->
        <section class="card" aria-labelledby="rs4">
          <div class="sec-head"><span class="sec-num" aria-hidden="true">4</span><h2 id="rs4">Label</h2></div>
          <div class="seg" role="radiogroup" aria-label="Decision" style="margin-bottom: 18px">
            <button v-for="d in decisions" :key="d.value" type="button" role="radio"
                    :aria-checked="form.decision === d.value ? 'true' : 'false'"
                    :class="{ on: form.decision === d.value }" @click="form.decision = d.value">{{ d.label }}</button>
          </div>
          <div class="field" style="margin: 0">
            <label for="rs-notes">Notes</label>
            <textarea id="rs-notes" v-model="form.notes"></textarea>
          </div>
          <p class="muted small" style="margin: 14px 0 0">Prefill sets the label from Quality; pick the other to override<template v-if="overridden"> (overridden: Quality says {{ decisionText(quality.label) }})</template>. Candidates feed the Alerts Buy list; a held stock labelled Written off EXITs on its next sell signal.</p>
        </section>

        <!-- Sticky verdict bar -->
        <div class="action-bar" role="region" aria-label="Verdict">
          <span class="icon-badge" :class="verdict.tone"><hz-icon :name="verdict.icon"></hz-icon></span>
          <div class="verdict">
            <p class="verdict-title">{{ verdict.title }} · {{ decisionLabel }}</p>
            <p class="verdict-sub" v-if="saveError"><span class="text-red">{{ saveError }}</span></p>
            <p class="verdict-sub" v-else>{{ verdict.sub }}</p>
          </div>
          <button class="btn-ghost" @click="cancel">Discard</button>
          <button class="btn-primary confirm" :disabled="saving || !form.ticker" @click="saveAndReturn">
            <hz-icon name="check" small></hz-icon>{{ saving ? 'Saving…' : 'Confirm' }}
          </button>
        </div>
      </div>

      <div class="modal-backdrop" v-if="picker.open" @click.self="closePicker">
        <div class="modal">
          <h3>New Research</h3>
          <p class="text-muted" style="margin-top: 0;">Enter a ticker. If you've researched it before, you can open and amend the existing entry — otherwise start a new one.</p>
          <div class="field">
            <label>Ticker</label>
            <input id="research-picker-input" type="text" v-model="picker.ticker"
                   @input="onPickerInput"
                   @keyup.enter="pickerSubmit"
                   placeholder="AAPL" autocomplete="off">
          </div>
          <div v-if="picker.checked && picker.match" class="picker-match">
            <div class="picker-id">
              <span class="picker-ticker">{{ picker.match.ticker }}</span>
              <span class="picker-name">{{ picker.match.company_name || 'no name' }}</span>
            </div>
            <div class="picker-meta">
              <span class="picker-ago" :title="fmtDate(picker.match.date_researched)">{{ fmtDaysSince(picker.match.date_researched) }}</span>
              <span :class="decisionClass(picker.match.decision)">{{ decisionText(picker.match.decision) }}</span>
            </div>
          </div>
          <div v-else-if="picker.checked && picker.ticker" class="text-muted" style="margin: 0.75rem 0; font-size: 0.85rem;">
            No prior research for <strong>{{ picker.ticker.toUpperCase() }}</strong>. A new entry will be started.
          </div>
          <div class="modal-actions">
            <button class="btn-ghost" @click="closePicker">Cancel</button>
            <button v-if="picker.match" class="btn-primary" @click="openExistingFromPicker">Open &amp; Amend</button>
            <button v-if="picker.match" @click="startNewFromPicker">Start New Anyway</button>
            <button v-else class="btn-primary" :disabled="!picker.ticker" @click="startNewFromPicker">Start New</button>
          </div>
        </div>
      </div>

      <div class="modal-backdrop" v-if="pendingDelete" @click.self="cancelDelete">
        <div class="modal">
          <h3>Delete research?</h3>
          <p>This will permanently remove the research entry for <strong>{{ pendingDelete.ticker }}</strong>.</p>
          <div class="toolbar">
            <button class="btn-danger" @click="confirmDelete">Delete</button>
            <button class="btn-ghost" @click="cancelDelete">Cancel</button>
          </div>
        </div>
      </div>
    </div>
  `,
  setup() { return { fmtDate, fmtDaysSince, decisionClass, assessmentClass, statusClass, fmtPct, fmtMoney }; },
};
