// Run the pure helpers in static/js/ui.js on fixed inputs and print the results
// as JSON, for tests/test_ui.py to assert on.
import path from "node:path";
import url from "node:url";

const ui = await import(url.pathToFileURL(path.join(process.argv[2], "static/js/ui.js")));
const OK_MED = { crash_risk: "OK", position_size_level: "MED", position_size_pct: 1.5 };

console.log(JSON.stringify({
  pill_none: ui.gatePill(null, null),
  pill_ok_lot: ui.gatePill(OK_MED, "A$163"),
  pill_ok_pct: ui.gatePill(OK_MED, null),
  pill_caution: ui.gatePill({ crash_risk: "CAUTION" }, "A$163"),
  pill_no_trade: ui.gatePill({ crash_risk: "NO_TRADE" }, null),
  tones: [null, { crash_risk: "OK" }, { crash_risk: "CAUTION" }, { crash_risk: "NO_TRADE" }].map(ui.gateTone),
  icons: [null, { crash_risk: "OK" }, { crash_risk: "NO_TRADE" }].map(ui.gateIcon),
  actions: ["BUY", "add", "SELL", "EXIT", "?"].map(ui.actionTone),
  risk: ["LOW", "med", "HIGH", null].map(ui.riskTone),
  lots: [[3, 1.5], [0.4, 1.5], [4, 1.5], [0, 1.5], [3, 0], [null, 1]].map(([p, l]) => ui.lotsFor(p, l)),
  fill: [[2.5, 5], [7, 5], [0, 5], [2, 0]].map(([p, c]) => ui.capFill(p, c)),
  ring: ui.ringGeometry(50),
  ring_over: ui.ringGeometry(140),
  band: [30, 50, 72, null].map(p => ui.bandNote(p)),
  active: [
    ui.navActive(ui.NAV[0], "/"), ui.navActive(ui.NAV[0], "/trades"),
    ui.navActive(ui.NAV[2], "/research/12"), ui.navActive(ui.NAV[2], "/valuation/ACN"),
    ui.navActive(ui.NAV[2], "/researcher"),
  ],
  titles: ["/", "/research/4", "/smart-money", "/nope"].map(ui.navTitle),
  nav: ui.NAV.map(n => n.to), tab_count: ui.TAB_COUNT,
  icons_missing: ui.NAV.filter(n => !ui.ICONS[n.icon]).map(n => n.icon),
  when: ui.fmtLocalWhen("2026-11-30T16:20:00-05:00", "Australia/Sydney"),
  when_bad: [ui.fmtLocalWhen(null), ui.fmtLocalWhen("garbage")],
  next_alert: ui.fmtNextAlert("2026-11-30T15:45:00-05:00", "before", "Australia/Sydney"),
  next_alert_after: ui.fmtNextAlert("2026-11-30T16:15:00-05:00", "after", "America/New_York"),
}));
