import { get } from "../utils.js";

// Spec §7 results: what `backtest.py run` wrote, read-only. Linked from the
// Alerts signal settings; not a tab of its own.

const DIMS = [
  ["arm_window", "Armed window", v => `${v} bars`],
  ["vol_tolerance_pct", "Volume tolerance", v => `${v}%`],
  ["value_exit", "Value exit", v => (v === 70 ? "RSI 70 then back below" : "RSI 60 (the SELL rule)")],
  ["swing_stop", "Swing stop", v => (v ? `${v}% below entry` : "none")],
];
const SERIES = [["Chosen", "var(--accent)"], ["Terry ST", "var(--amber)"], ["SPY", "var(--muted)"]];

export const Backtest = {
  data() {
    return { out: null, error: null, gridOpen: false };
  },
  computed: {
    dims() { return DIMS; },
    series() { return SERIES; },
    oos() { return this.out ? this.out.comparison.map(r => ({ name: r.name, ...r.oos })) : []; },
    ins() { return this.out ? this.out.comparison.map(r => ({ name: r.name, ...r.is })) : []; },
    chosenOos() { return this.oos.find(r => r.name === "Chosen") || null; },
    terryOos() { return this.oos.find(r => r.name.startsWith("Terry")) || null; },
    chart() {
      if (!this.out) return null;
      const W = 640, H = 220, P = 8;
      const all = SERIES.flatMap(([k]) => (this.out.curves[k] || []).map(p => p[1]));
      if (!all.length) return null;
      const lo = Math.min(...all), hi = Math.max(...all);
      const n = Math.max(...SERIES.map(([k]) => (this.out.curves[k] || []).length));
      const x = i => P + (W - 2 * P) * i / Math.max(n - 1, 1);
      const y = v => H - P - (H - 2 * P) * (v - lo) / Math.max(hi - lo, 1);
      const lines = SERIES.map(([k, colour]) => ({
        key: k, colour,
        d: (this.out.curves[k] || []).map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(p[1]).toFixed(1)}`).join(""),
      }));
      return { W, H, lines, lo, hi, base: y(10000) };
    },
    grid() { return this.out ? this.out.grid : []; },
  },
  methods: {
    pct(x, dp = 1) { return x == null ? "—" : `${(x * 100).toFixed(dp)}%`; },
    signClass(x) { return x == null ? "" : (x > 0 ? "text-green" : (x < 0 ? "text-red" : "")); },
    fmtDim(d, v) { const f = DIMS.find(x => x[0] === d); return f ? f[2](v) : String(v); },
    money(x) { return x == null ? "—" : `A$${Math.round(x).toLocaleString("en-AU")}`; },
  },
  async mounted() {
    try { this.out = await get("/api/backtest/results"); } catch (e) { this.error = e.message; }
  },
  template: `
    <div>
      <h2>Backtest</h2>
      <div v-if="error" class="card"><p class="empty">{{ error }}</p></div>
      <p v-else-if="!out" class="empty">Loading…</p>
      <template v-else>
        <section class="tiles" aria-label="Out-of-sample">
          <div class="card stat-tile">
            <span class="icon-badge" :class="chosenOos && chosenOos.cagr < 0 ? 'red' : 'green'"><hz-icon name="trend"></hz-icon></span>
            <div>
              <p class="eyebrow">CAGR after fees</p>
              <p class="big" :class="signClass(chosenOos && chosenOos.cagr)">{{ pct(chosenOos && chosenOos.cagr) }}</p>
              <p class="note">Terry {{ pct(terryOos && terryOos.cagr) }} · {{ out.windows.out_of_sample.join(' → ') }}</p>
            </div>
          </div>
          <div class="card stat-tile">
            <span class="icon-badge amber"><hz-icon name="warn"></hz-icon></span>
            <div>
              <p class="eyebrow">Max drawdown</p>
              <p class="big">{{ pct(chosenOos && chosenOos.max_dd) }}</p>
              <p class="note">Terry {{ pct(terryOos && terryOos.max_dd) }}</p>
            </div>
          </div>
          <div class="card stat-tile">
            <span class="icon-badge blue"><hz-icon name="percent"></hz-icon></span>
            <div>
              <p class="eyebrow">Avg invested</p>
              <p class="big">{{ pct(chosenOos && chosenOos.avg_invested, 0) }}</p>
              <p class="note">target 40–60% · Terry {{ pct(terryOos && terryOos.avg_invested, 0) }}</p>
            </div>
          </div>
          <div class="card stat-tile">
            <span class="icon-badge blue"><hz-icon name="layers"></hz-icon></span>
            <div>
              <p class="eyebrow">Trades · win rate</p>
              <p class="big">{{ chosenOos ? chosenOos.trades : '—' }} <small>· {{ pct(chosenOos && chosenOos.win_rate, 0) }}</small></p>
              <p class="note">near Terry's entries {{ pct(chosenOos && chosenOos.near_terry, 0) }}</p>
            </div>
          </div>
        </section>

        <div class="card">
          <h2>Chosen settings</h2>
          <div class="list">
            <div class="list-row" v-for="d in dims" :key="d[0]">
              <div>
                <p style="font-weight: 600">{{ d[1] }}: {{ fmtDim(d[0], out.chosen[d[0]]) }}</p>
                <p class="muted small">{{ out.notes[d[0]] }}<template v-if="out.chosen[d[0]] !== out.spec_defaults[d[0]]"> · spec default {{ fmtDim(d[0], out.spec_defaults[d[0]]) }}</template></p>
              </div>
              <span class="status-pill" :class="out.chosen[d[0]] === out.spec_defaults[d[0]] ? 'grey' : 'blue'">
                {{ out.chosen[d[0]] === out.spec_defaults[d[0]] ? 'default' : 'changed' }}</span>
            </div>
          </div>
        </div>

        <div class="card" v-if="chart">
          <h2>Out-of-sample equity (A$10k start)</h2>
          <svg :viewBox="'0 0 ' + chart.W + ' ' + chart.H" width="100%" role="img" aria-label="Equity curves: chosen, Terry ST, SPY">
            <line x1="0" :x2="chart.W" :y1="chart.base" :y2="chart.base" stroke="var(--line)" stroke-dasharray="4 4"></line>
            <path v-for="l in chart.lines" :key="l.key" :d="l.d" fill="none" :stroke="l.colour" stroke-width="2"></path>
          </svg>
          <p class="muted small">
            <span v-for="s in series" :key="s[0]" style="margin-right: 14px"><span :style="{ color: s[1] }">━</span> {{ s[0] }}</span>
            · {{ money(chart.lo) }}–{{ money(chart.hi) }}
          </p>
        </div>

        <div class="card" v-for="block in [['Out of sample', oos, out.windows.out_of_sample], ['In sample (selection)', ins, out.windows.in_sample]]" :key="block[0]">
          <h2>{{ block[0] }} <span class="muted small">{{ block[2].join(' → ') }}</span></h2>
          <div class="table-wrap"><table class="table">
            <thead><tr><th></th><th class="num">CAGR</th><th class="num">Max DD</th><th class="num">Invested</th>
              <th class="num hide-phone">Trades</th><th class="num hide-phone">Win</th><th class="num hide-phone">Near Terry</th><th class="num">Final</th></tr></thead>
            <tbody>
              <tr v-for="r in block[1]" :key="r.name">
                <td>{{ r.name }}</td>
                <td class="num" :class="signClass(r.cagr)">{{ pct(r.cagr) }}</td>
                <td class="num">{{ pct(r.max_dd) }}</td>
                <td class="num">{{ pct(r.avg_invested, 0) }}</td>
                <td class="num hide-phone">{{ r.trades }}</td>
                <td class="num hide-phone">{{ pct(r.win_rate, 0) }}</td>
                <td class="num hide-phone">{{ pct(r.near_terry, 0) }}</td>
                <td class="num">{{ money(r.final) }}</td>
              </tr>
            </tbody>
          </table></div>
        </div>

        <div class="card">
          <div class="sec-head" style="cursor: pointer" @click="gridOpen = !gridOpen">
            <h2>All {{ grid.length }} combinations, in sample</h2>
            <span class="muted small">{{ gridOpen ? 'Hide' : 'Show' }}</span>
          </div>
          <div class="table-wrap" v-if="gridOpen"><table class="table">
            <thead><tr><th class="num">Arm</th><th class="num">Vol</th><th class="num">Exit</th><th class="num">Stop</th>
              <th class="num">Score</th><th class="num">CAGR</th><th class="num">Max DD</th><th class="num hide-phone">Invested</th></tr></thead>
            <tbody>
              <tr v-for="(g, i) in grid" :key="i">
                <td class="num">{{ g.combo.arm_window }}</td><td class="num">{{ g.combo.vol_tolerance_pct }}%</td>
                <td class="num">{{ g.combo.value_exit }}</td><td class="num">{{ g.combo.swing_stop ? g.combo.swing_stop + '%' : '—' }}</td>
                <td class="num">{{ g.score.toFixed(2) }}</td>
                <td class="num" :class="signClass(g.cagr)">{{ pct(g.cagr) }}</td>
                <td class="num">{{ pct(g.max_dd) }}</td><td class="num hide-phone">{{ pct(g.avg_invested, 0) }}</td>
              </tr>
            </tbody>
          </table></div>
        </div>

        <div class="card">
          <h2>Method</h2>
          <pre class="muted small" style="white-space: pre-wrap; font-family: inherit">{{ out.method }}</pre>
          <p class="muted small">{{ out.universe.tickers }} tickers with bars from {{ out.universe.terry_trades }} Terry ST trades
            · {{ out.universe.missing.length }} without bars · run {{ out.generated_at.replace('T', ' ') }}.
            Rerun with <code>venv/bin/python backtest.py run</code>.</p>
        </div>
      </template>
    </div>`,
};
