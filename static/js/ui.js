// Design-system helpers shared by the app frame and the views (§9 of the spec).
// Pure functions only — no Vue, no DOM, no fetches — so tests/test_ui.py can run
// them under Node.

// ── Icons ──────────────────────────────────────────────────────────────────
// Stroke icons from the approved mock-up, as SVG path data on a 24×24 grid.
// Rendered by the global <hz-icon name="…"> component (app.js).
export const ICONS = {
  home: '<path d="M3 10.5 12 3l9 7.5V20a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z"/>',
  market: '<path d="M4 18a8 8 0 1 1 16 0"/><path d="m12 18 4-6"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-4-4"/>',
  trades: '<path d="M7 7h13l-3-3"/><path d="M17 17H4l3 3"/>',
  bell: '<path d="M6 16v-5a6 6 0 0 1 12 0v5l2 2H4z"/><path d="M10 21h4"/>',
  people: '<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20a6.5 6.5 0 0 1 13 0"/><path d="M16 4.5a3.5 3.5 0 0 1 0 7"/><path d="M18 14a6.5 6.5 0 0 1 3.5 6"/>',
  settings: '<path d="M4 6h10"/><path d="M4 12h4"/><path d="M12 12h8"/><path d="M4 18h12"/><circle cx="16" cy="6" r="2"/><circle cx="10" cy="12" r="2"/><circle cx="18" cy="18" r="2"/>',
  more: '<circle cx="5" cy="12" r="1.5"/><circle cx="12" cy="12" r="1.5"/><circle cx="19" cy="12" r="1.5"/>',
  check: '<path d="m5 12 5 5 9-10"/>',
  x: '<path d="M7 7l10 10"/><path d="M17 7 7 17"/>',
  warn: '<path d="M12 8v5"/><path d="M12 16.5v.5"/><path d="M10.3 3.9 2.4 18a2 2 0 0 0 1.7 3h15.8a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/>',
  stop: '<circle cx="12" cy="12" r="9"/><path d="M8 12h8"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  layers: '<path d="m12 3 9 5-9 5-9-5z"/><path d="m3 13 9 5 9-5"/>',
  trend: '<path d="m3 17 6-6 4 4 8-8"/><path d="M15 7h6v6"/>',
  percent: '<path d="M19 5 5 19"/><circle cx="7" cy="7" r="2.5"/><circle cx="17" cy="17" r="2.5"/>',
  download: '<path d="M12 4v11"/><path d="m7 10 5 5 5-5"/><path d="M5 20h14"/>',
  shield: '<path d="M12 3 4 6v6c0 4.5 3.4 8 8 9 4.6-1 8-4.5 8-9V6z"/>',
  refresh: '<path d="M20 11a8 8 0 1 0-2.3 5.7"/><path d="M20 4v7h-7"/>',
  calc: '<rect x="5" y="3" width="14" height="18" rx="2"/><path d="M8 7h8"/><path d="M8 12h.01M12 12h.01M16 12h.01M8 16h.01M12 16h.01M16 16h.01"/>',
};

// ── Navigation (§9.2) ──────────────────────────────────────────────────────
// Desktop sidebar order: Home · Market · Research · Trades · Alerts · Smart
// Money · Settings. The phone tab bar shows the first five; the rest go under
// More. `match` lists the route prefixes that light a tab up.
export const NAV = [
  { to: "/", label: "Home", icon: "home", match: ["/"], exact: true },
  { to: "/market-check", label: "Market", icon: "market", match: ["/market-check"] },
  { to: "/research", label: "Research", icon: "search", match: ["/research", "/valuation"] },
  { to: "/trades", label: "Trades", icon: "trades", match: ["/trades"] },
  { to: "/alerts", label: "Alerts", icon: "bell", match: ["/alerts"] },
  { to: "/smart-money", label: "Smart Money", short: "Smart $", icon: "people", match: ["/smart-money"] },
  { to: "/settings", label: "Settings", icon: "settings", match: ["/settings"] },
];
export const TAB_COUNT = 5;

export function navActive(item, path) {
  if (item.exact) return path === item.to;
  return item.match.some(m => path === m || path.startsWith(m + "/"));
}

export function navTitle(path) {
  const hit = NAV.find(n => navActive(n, path));
  return hit ? hit.label : "Horizon";
}

// ── Tones: colour is never alone, every tone ships with an icon or label ───
export function gateTone(gate) {
  const r = gate && gate.crash_risk;
  if (r === "OK") return "green";
  if (r === "CAUTION") return "amber";
  if (r === "NO_TRADE") return "red";
  return "grey";
}

export function gateIcon(gate) {
  return { green: "check", amber: "warn", red: "stop", grey: "clock" }[gateTone(gate)];
}

export function riskTone(level) {
  return { LOW: "green", MED: "amber", HIGH: "red" }[(level || "").toUpperCase()] || "grey";
}

// BUY = green, ADD = blue, SELL = red, EXIT = amber (§9.3 / the mock-up).
export function actionTone(action) {
  return { BUY: "green", ADD: "blue", SELL: "red", EXIT: "amber" }[(action || "").toUpperCase()] || "grey";
}

// Top-bar gate pill, e.g. "CAN TRADE · MED · A$163/lot". `lotText` is the
// already-formatted lot size, or null when no portfolio value is set. The short
// form drops the headline for the phone top bar ("MED · A$163").
export function gatePill(gate, lotText) {
  if (!gate) return { long: "NO CHECK TODAY", short: "No check" };
  const r = gate.crash_risk;
  if (r === "CAUTION") return { long: "CAUTION", short: "Caution" };
  if (r === "NO_TRADE") return { long: "NO TRADE", short: "No trade" };
  if (r !== "OK") return { long: "—", short: "—" };
  const lvl = gate.position_size_level || "?";
  const long = ["CAN TRADE", lvl];
  const short = [lvl];
  if (lotText) { long.push(`${lotText}/lot`); short.push(lotText); }
  else if (gate.position_size_pct != null) { long.push(`${gate.position_size_pct}%/lot`); short.push(`${gate.position_size_pct}%`); }
  return { long: long.join(" · "), short: short.join(" · ") };
}

// ── Lots and the cap (§9.5) ────────────────────────────────────────────────
// A position's size in lots, at today's lot %. Rounded to the nearest whole
// lot, never below 1 for a live position (a part-filled lot is still a lot).
export function lotsFor(positionPct, lotPct) {
  const p = Number(positionPct), l = Number(lotPct);
  if (!(p > 0) || !(l > 0)) return null;
  return Math.max(1, Math.round(p / l));
}

// Fill of the bar toward the per-stock cap, 0..1 (over-cap clamps to 1).
export function capFill(positionPct, capPct) {
  const p = Number(positionPct), c = Number(capPct);
  if (!(p >= 0) || !(c > 0)) return 0;
  return Math.min(1, p / c);
}

// ── Ring gauge (§9.3: % invested against the 40–60% band) ───────────────────
// Stroke-dasharray pieces for an SVG ring: the value arc on radius `r`, the
// band arc on radius `rb`, both starting at 12 o'clock (rotate -90). Numbers are
// rounded to 0.1 so the markup stays stable.
export function ringGeometry(pct, lo = 40, hi = 60, r = 52, rb = 64) {
  const round = n => Math.round(n * 10) / 10;
  const clamp = n => Math.max(0, Math.min(100, Number(n) || 0));
  const c = 2 * Math.PI * r, cb = 2 * Math.PI * rb;
  const v = clamp(pct) / 100 * c;
  const bandLen = (clamp(hi) - clamp(lo)) / 100 * cb;
  return {
    value: `${round(v)} ${round(c)}`,
    band: `${round(bandLen)} ${round(cb)}`,
    bandOffset: round(-clamp(lo) / 100 * cb),
  };
}

// Where a % sits against the band: "in band", "N pts under band", "N pts over".
export function bandNote(pct, lo = 40, hi = 60) {
  if (pct == null || isNaN(pct)) return null;
  const p = Math.round(Number(pct));
  if (p < lo) return { tone: "amber", text: `${lo - p} pts under band`, arrow: "▼" };
  if (p > hi) return { tone: "amber", text: `${p - hi} pts over band`, arrow: "▲" };
  return { tone: "green", text: "in band", arrow: "●" };
}

// "Tue 1 Dec, 7:45 am" in the device's zone, for the next-alert caption.
export function fmtLocalWhen(iso, timeZone) {
  if (!iso) return null;
  const d = new Date(iso);
  if (isNaN(d)) return null;
  const opt = { timeZone, weekday: "short", day: "numeric", month: "short" };
  const day = d.toLocaleDateString("en-AU", opt).replace(",", "");
  const time = d.toLocaleTimeString("en-AU", { timeZone, hour: "numeric", minute: "2-digit", hour12: true })
    .replace(/\s?([ap])\.?m\.?/i, (_, x) => ` ${x.toLowerCase()}m`);
  return `${day}, ${time}`;
}

// "Mon 30 Nov, 7:45 am Sydney (before close)": the next alert (spec §5) on the
// box's own clock, named by its zone's city. An unknown zone falls back to the
// device's zone, unnamed.
export function fmtNextAlert(iso, mode, timeZone) {
  let when = null;
  let city = "";
  try {
    when = fmtLocalWhen(iso, timeZone || undefined);
    if (timeZone && timeZone.includes("/")) city = " " + timeZone.split("/").pop().replace(/_/g, " ");
  } catch (e) {
    when = fmtLocalWhen(iso);
  }
  if (!when) return null;
  const note = mode === "before" ? " (before close)" : mode === "after" ? " (after close)" : "";
  return `${when}${city}${note}`;
}
