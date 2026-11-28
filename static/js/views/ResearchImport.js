// Research → Import (spec §1 / §8, step 8). Choose or drop Terry's PDFs
// (Weekly Summary, ST/LT Current), look at what each ticker would get, Apply.
// New tickers and the Written-off ones that reappear are Prefilled in the
// background and land waiting for Confirm. The sticky bar does Apply first,
// then Confirm for everything waiting (§9.4: Import → Apply uses the same bar).
import { get, post, fmtDate, fmtMoney, decisionText } from "../utils.js";

const ACTION = {
  new:     { label: "Prefill",    tone: "blue" },
  refresh: { label: "Re-Prefill", tone: "amber" },
  keep:    { label: "Keep",       tone: "grey" },
  skip:    { label: "Skip",       tone: "grey" },
};

export const ResearchImport = {
  emits: ["changed", "open"],
  data() {
    return {
      plan: null, loading: false, error: null, dragging: false, fileNames: [],
      job: null, pending: [], confirming: false, poll: null,
    };
  },
  computed: {
    todo() { return this.plan ? this.plan.tickers.filter(t => t.action === "new" || t.action === "refresh") : []; },
    running() { return this.job && this.job.status === "running"; },
    candidates() { return this.pending.filter(r => r.decision === "CANDIDATE").length; },
    bar() {
      if (this.running) {
        return { tone: "blue", icon: "refresh", title: `PREFILLING ${this.job.done}/${this.job.total}`,
                 sub: "SEC + Yahoo, a few seconds a ticker", button: null };
      }
      if (this.pending.length) {
        const w = this.pending.length - this.candidates;
        return { tone: this.candidates ? "green" : "red", icon: this.candidates ? "check" : "x",
                 title: `${this.pending.length} WAITING FOR CONFIRM`,
                 sub: `${this.candidates} Candidate · ${w} Written off · Candidates join the Buy list once confirmed`,
                 button: "confirm" };
      }
      if (this.plan) {
        return { tone: this.todo.length ? "blue" : "grey", icon: this.todo.length ? "check" : "clock",
                 title: this.todo.length ? `PREFILL ${this.todo.length}` : "NOTHING NEW",
                 sub: `${this.plan.counts.new} new · ${this.plan.counts.refresh} written off again · ${this.plan.counts.keep} kept · ${this.plan.counts.skip} skipped`,
                 button: this.todo.length ? "apply" : null };
      }
      return null;
    },
  },
  methods: {
    fmtDate, fmtMoney, decisionText,
    act(a) { return ACTION[a] || ACTION.skip; },
    priceLabel(r) {
      if (r.valuation_mos == null || !(r.valuation_mos > 0) || r.current_price == null) return null;
      return r.current_price <= r.valuation_mos ? "Value" : "Swing";
    },
    onFile(e) { this.send(e.target.files); e.target.value = ""; },
    onDrop(e) { this.dragging = false; this.send(e.dataTransfer && e.dataTransfer.files); },
    async send(list) {
      const files = Array.from(list || []).filter(f => /\.pdf$/i.test(f.name));
      if (!files.length) { this.error = "Choose Terry's PDF files"; return; }
      this.loading = true; this.error = null; this.plan = null;
      this.fileNames = files.map(f => f.name);
      const fd = new FormData();
      files.forEach(f => fd.append("files", f));
      try {
        const r = await fetch("/api/research-import/preview", { method: "POST", body: fd });
        const j = await r.json();
        if (!r.ok || !j.success) throw new Error(j.error || `HTTP ${r.status}`);
        this.plan = j.data;
      } catch (e) { this.error = e.message; }
      finally { this.loading = false; }
    },
    async apply() {
      this.error = null;
      try {
        this.job = await post("/api/research-import/apply", {
          as_of: this.plan.as_of,
          files: this.plan.files.filter(f => f.rows).map(f => f.name),
          tickers: this.todo.map(t => ({ ticker: t.ticker, status: t.status, as_of: t.as_of, name: t.name })),
        });
        this.plan = null;
        this.watch();
      } catch (e) { this.error = e.message; }
    },
    watch() {
      clearInterval(this.poll);
      this.poll = setInterval(async () => {
        try {
          this.job = await get("/api/research-import/status");
          if (!this.running) { clearInterval(this.poll); await this.loadPending(); this.$emit("changed"); }
        } catch (e) { clearInterval(this.poll); }
      }, 1500);
    },
    async loadPending() {
      try { this.pending = await get("/api/research-import/pending"); } catch (e) { console.error(e); }
    },
    async confirm(ids) {
      this.confirming = true; this.error = null;
      try {
        this.pending = await post("/api/research-import/confirm", { ids });
        this.$emit("changed");
      } catch (e) { this.error = e.message; }
      finally { this.confirming = false; }
    },
    confirmAll() { return this.confirm(this.pending.map(r => r.id)); },
    reset() { this.plan = null; this.fileNames = []; this.error = null; },
  },
  async mounted() {
    await this.loadPending();
    try {
      this.job = await get("/api/research-import/status");
      if (this.running) this.watch();
    } catch (e) { /* no job yet */ }
  },
  unmounted() { clearInterval(this.poll); },
  template: `
    <div class="import-panel">
      <div class="card import-drop" :class="{ dragging }"
           @dragover.prevent="dragging = true" @dragleave.prevent="dragging = false" @drop.prevent="onDrop">
        <div class="toolbar">
          <label class="btn btn-primary import-file">
            {{ loading ? 'Reading…' : "Choose Terry's PDFs…" }}
            <input type="file" accept=".pdf,application/pdf" multiple @change="onFile" hidden>
          </label>
          <span v-if="fileNames.length" class="import-filename">{{ fileNames.length }} file(s)</span>
          <span v-else class="text-muted" style="font-size:.8rem;">or drop them here</span>
          <div class="spacer"></div>
          <button class="btn-ghost" v-if="plan" @click="reset">Clear</button>
        </div>
        <p class="muted small" style="margin:.6rem 0 0">
          Weekly Summary and ST / LT Current files. New tickers, and Written-off ones that
          reappear, are Prefilled and wait here for Confirm. To_Buy / Bought / Sold are image-only
          and can't be read.
        </p>
        <p class="text-red" v-if="error" style="margin:.6rem 0 0">{{ error }}</p>
      </div>

      <section class="card" v-if="plan">
        <h2 style="margin-bottom:6px">Files</h2>
        <ul class="list">
          <li class="list-row" v-for="f in plan.files" :key="f.name">
            <span class="icon-badge sm" :class="f.rows ? 'green' : 'grey'"><hz-icon :name="f.rows ? 'check' : 'x'"></hz-icon></span>
            <div class="list-main">
              <p class="list-title">{{ f.name }}</p>
              <p class="list-sub">{{ f.rows ? f.rows + ' rows' : f.note }}<template v-if="f.as_of"> · {{ fmtDate(f.as_of) }}</template></p>
            </div>
          </li>
        </ul>
      </section>

      <section class="card" v-if="plan && plan.tickers.length">
        <h2 style="margin-bottom:6px">Tickers</h2>
        <div class="table-wrap"><table class="table">
          <thead><tr><th>Ticker</th><th class="hide-phone">Terry</th><th>Now</th><th>Import</th></tr></thead>
          <tbody>
            <tr v-for="t in plan.tickers" :key="t.ticker">
              <td><strong>{{ t.ticker }}</strong> <span class="text-muted hide-phone">{{ t.name }}</span></td>
              <td class="hide-phone">{{ t.status || '—' }}</td>
              <td>
                <span v-if="t.existing">{{ decisionText(t.existing.decision) }}<span class="text-muted" v-if="!t.existing.confirmed"> · waiting</span></span>
                <span class="text-muted" v-else>—</span>
              </td>
              <td><span class="status-pill sm" :class="act(t.action).tone" :title="t.reason">{{ act(t.action).label }}</span>
                  <span class="muted small hide-phone"> {{ t.reason }}</span></td>
            </tr>
          </tbody>
        </table></div>
      </section>

      <section class="card" v-if="job && job.output && job.output.length && (running || job.reason === 'import')">
        <h2 style="margin-bottom:6px">Prefill log</h2>
        <pre class="job-log" style="white-space:pre-wrap;font-size:.78rem;margin:0">{{ job.output.join('\\n') }}</pre>
      </section>

      <section class="card" v-if="pending.length">
        <h2 style="margin-bottom:6px">Waiting for Confirm</h2>
        <p class="muted small" style="margin:0 0 8px">Written by an import or the weekly Prefill. Nothing here feeds the alerts until it's confirmed. Open one to check or override it; Confirm there saves it.</p>
        <ul class="list">
          <li class="list-row clickable" v-for="r in pending" :key="r.id" tabindex="0"
              @click="$emit('open', r)" @keyup.enter="$emit('open', r)">
            <span class="icon-badge sm" :class="r.decision === 'CANDIDATE' ? 'green' : 'red'">
              <hz-icon :name="r.decision === 'CANDIDATE' ? 'check' : 'x'"></hz-icon></span>
            <div class="list-main">
              <p class="list-title">{{ r.ticker }} <span class="text-muted">{{ r.company_name }}</span></p>
              <p class="list-sub">{{ r.fundamentals_score }}/10 · {{ decisionText(r.decision) }}<template v-if="priceLabel(r)"> · {{ priceLabel(r) }} (MOS {{ fmtMoney(r.valuation_mos) }})</template><template v-if="r.terry_status"> · Terry: {{ r.terry_status }}</template></p>
            </div>
            <button class="btn-ghost sm" :disabled="confirming" @click.stop="confirm([r.id])">Confirm</button>
          </li>
        </ul>
      </section>

      <div class="empty" v-if="!plan && !pending.length && !running">Nothing waiting. Drop this week's PDFs above.</div>

      <div class="action-bar" role="region" aria-label="Import" v-if="bar">
        <span class="icon-badge" :class="bar.tone"><hz-icon :name="bar.icon"></hz-icon></span>
        <div class="verdict">
          <p class="verdict-title">{{ bar.title }}</p>
          <p class="verdict-sub">{{ bar.sub }}</p>
        </div>
        <button class="btn-ghost" v-if="plan && !running" @click="reset">Discard</button>
        <button class="btn-primary confirm" v-if="bar.button === 'apply'" @click="apply">
          <hz-icon name="check" small></hz-icon>Apply</button>
        <button class="btn-primary confirm" v-if="bar.button === 'confirm'" :disabled="confirming" @click="confirmAll">
          <hz-icon name="check" small></hz-icon>{{ confirming ? 'Saving…' : 'Confirm all' }}</button>
      </div>
    </div>
  `,
};
