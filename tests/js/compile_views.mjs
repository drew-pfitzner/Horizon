// Compile every view's template with the vendored *production* Vue build and
// print {"File.js:Export": [errors…]} as JSON. Used by tests/test_ui.py.
//
// Why: the prod build throws on a template error the dev build only warned
// about (a v-else with no adjacent v-if blanked Smart Money when the CDN dev
// build was swapped for the pinned prod one), so a broken template means a
// blank tab, not a console warning.
import fs from "node:fs";
import vm from "node:vm";
import path from "node:path";
import url from "node:url";

const root = process.argv[2];

// The browser build decodes HTML entities through a detached element. Node has
// no DOM, so stand in the two shapes it uses: textContent, and an attribute read
// back off children[0].
const ENT = { amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " " };
const decode = s => s.replace(/&(#x[0-9a-f]+|#\d+|\w+);/gi, (m, k) =>
  k[0] === "#"
    ? String.fromCodePoint(k[1].toLowerCase() === "x" ? parseInt(k.slice(2), 16) : +k.slice(1))
    : (ENT[k] ?? m));
globalThis.document = {
  createElement: () => ({
    innerHTML: "",
    get textContent() { return decode(this.innerHTML); },
    get children() {
      const m = /^<div foo="([\s\S]*)">$/.exec(this.innerHTML);
      return [{ getAttribute: () => decode(m ? m[1] : "") }];
    },
  }),
};

vm.runInThisContext(fs.readFileSync(path.join(root, "static/js/vendor/vue.global.prod.js"), "utf8"));

const out = {};
const dir = path.join(root, "static/js/views");
for (const f of fs.readdirSync(dir).filter(f => f.endsWith(".js")).sort()) {
  const mod = await import(url.pathToFileURL(path.join(dir, f)));
  for (const [name, c] of Object.entries(mod)) {
    if (!c || typeof c.template !== "string") continue;
    const errs = [];
    try {
      Vue.compile(c.template, { onError: e => errs.push(`compiler-${e.code}: ${e.message}`) });
    } catch (e) {
      errs.push(String(e));
    }
    out[`${f}:${name}`] = errs;
  }
}
// The root frame template lives in-DOM in index.html (#app's contents).
const html = fs.readFileSync(path.join(root, "templates/index.html"), "utf8");
const m = /<div id="app"[^>]*>([\s\S]*)<\/div>\s*(?:{% endraw %}\s*)?<script/.exec(html);
const rootErrs = [];
if (!m) rootErrs.push("no #app block found");
else {
  try { Vue.compile(m[1], { onError: e => rootErrs.push(`compiler-${e.code}: ${e.message}`) }); }
  catch (e) { rootErrs.push(String(e)); }
}
out["index.html:#app"] = rootErrs;

console.log(JSON.stringify(out));
