"""Step 3 (design system, app frame, Home Screen web app).

    venv/bin/python -m unittest discover -s tests -t .

The JS cases run under Node (tests/js/*.mjs) and are skipped when Node isn't
installed; everything else is plain file and Flask checks.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

if "HORIZON_DB_PATH" not in os.environ:
    os.environ["HORIZON_DB_PATH"] = str(Path(tempfile.mkdtemp(prefix="horizon-test-")) / "horizon.db")

import alert_job                           # noqa: E402
import db as dbmod                         # noqa: E402
from app import create_app                 # noqa: E402

NODE = shutil.which("node") or next((p for p in ("/opt/homebrew/bin/node", "/usr/local/bin/node")
                                     if Path(p).exists()), None)
INDEX = (ROOT / "templates" / "index.html").read_text()
CSS = (ROOT / "static" / "css" / "main.css").read_text()


def _node(script):
    out = subprocess.run([NODE, str(ROOT / "tests" / "js" / script), str(ROOT)],
                         capture_output=True, text=True, timeout=60)
    if out.returncode:
        raise AssertionError(f"{script} failed:\n{out.stderr}")
    return json.loads(out.stdout)


@unittest.skipUnless(NODE, "node not installed")
class TemplatesCompile(unittest.TestCase):
    """The pinned prod Vue build throws on a template error the old CDN dev build
    only warned about, and a throw is a blank tab. Compile every one."""

    def test_every_template_compiles(self):
        result = _node("compile_views.mjs")
        self.assertIn("index.html:#app", result)
        self.assertGreaterEqual(len(result), 10)   # 9 views + the frame
        bad = {k: v for k, v in result.items() if v}
        self.assertEqual(bad, {})


@unittest.skipUnless(NODE, "node not installed")
class UiHelpers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = _node("ui_cases.mjs")

    def test_gate_pill(self):
        r = self.r
        self.assertEqual(r["pill_none"], {"long": "NO CHECK TODAY", "short": "No check"})
        self.assertEqual(r["pill_ok_lot"], {"long": "CAN TRADE · MED · A$163/lot", "short": "MED · A$163"})
        self.assertEqual(r["pill_ok_pct"]["long"], "CAN TRADE · MED · 1.5%/lot")
        self.assertEqual(r["pill_caution"]["long"], "CAUTION")
        self.assertEqual(r["pill_no_trade"]["short"], "No trade")

    def test_tones_always_pair_with_an_icon(self):
        self.assertEqual(self.r["tones"], ["grey", "green", "amber", "red"])
        self.assertEqual(self.r["icons"], ["clock", "check", "stop"])
        self.assertEqual(self.r["actions"], ["green", "blue", "red", "amber", "grey"])
        self.assertEqual(self.r["risk"], ["green", "amber", "red", "grey"])

    def test_lots_and_cap(self):
        # 3% at 1.5%/lot = 2 lots; a part-lot still counts as one; bad input → null.
        self.assertEqual(self.r["lots"], [2, 1, 3, None, None, None])
        self.assertEqual(self.r["fill"], [0.5, 1, 0, 0])

    def test_ring_and_band(self):
        ring = self.r["ring"]
        self.assertEqual(ring["value"], "163.4 326.7")      # half of 2π·52
        self.assertEqual(ring["band"], "80.4 402.1")        # 20% of 2π·64
        self.assertEqual(ring["bandOffset"], -160.8)        # starts at 40%
        self.assertEqual(self.r["ring_over"]["value"], "326.7 326.7")  # clamped
        under, inband, over, none = self.r["band"]
        self.assertEqual(under["text"], "10 pts under band")
        self.assertEqual(inband["tone"], "green")
        self.assertEqual(over["text"], "12 pts over band")
        self.assertIsNone(none)

    def test_nav(self):
        self.assertEqual(self.r["nav"], ["/", "/market-check", "/research", "/trades",
                                         "/alerts", "/smart-money", "/settings"])
        self.assertEqual(self.r["tab_count"], 5)
        self.assertEqual(self.r["icons_missing"], [])
        # Home is exact; Research also lights for Valuation; no prefix bleed.
        self.assertEqual(self.r["active"], [True, False, True, True, False])
        self.assertEqual(self.r["titles"], ["Home", "Research", "Smart Money", "Horizon"])

    def test_local_when(self):
        # 16:20 ET Mon 30 Nov = 08:20 Tue 1 Dec in Sydney (AEDT).
        self.assertEqual(self.r["when"], "Tue 1 Dec, 8:20 am")
        self.assertEqual(self.r["when_bad"], [None, None])
        # Spec §5 preview: the box's own clock, named, with the mode.
        self.assertEqual(self.r["next_alert"], "Tue 1 Dec, 7:45 am Sydney (before close)")
        self.assertEqual(self.r["next_alert_after"], "Mon 30 Nov, 4:15 pm New York (after close)")


class FrameAndWebApp(unittest.TestCase):
    def test_no_cdn_scripts(self):
        srcs = re.findall(r'<script[^>]+src="([^"]+)"', INDEX)
        self.assertTrue(srcs)
        for s in srcs:
            self.assertTrue(s.startswith("/static/"), s)
        for name in ("vue.global.prod.js", "vue-router.global.prod.js"):
            self.assertIn(f"/static/js/vendor/{name}", INDEX)

    def test_vendored_vue_is_pinned(self):
        vue = (ROOT / "static/js/vendor/vue.global.prod.js").read_text()[:400]
        router = (ROOT / "static/js/vendor/vue-router.global.prod.js").read_text()[:400]
        self.assertIn("3.5.13", vue)
        self.assertIn("4.5.0", router)

    def test_home_screen_meta(self):
        for needle in ('name="apple-mobile-web-app-capable" content="yes"',
                       'name="apple-mobile-web-app-status-bar-style" content="black-translucent"',
                       "viewport-fit=cover",
                       'rel="manifest" href="/manifest.webmanifest"',
                       'rel="apple-touch-icon" href="/static/icons/apple-touch-icon.png"'):
            self.assertIn(needle, INDEX)
        self.assertTrue((ROOT / "static/icons/apple-touch-icon.png").exists())

    def test_manifest(self):
        m = json.loads((ROOT / "static/manifest.webmanifest").read_text())
        self.assertEqual(m["display"], "standalone")
        self.assertEqual(m["start_url"], "/")
        self.assertTrue(any(i.get("purpose") == "maskable" for i in m["icons"]))
        for icon in m["icons"]:
            path = ROOT / icon["src"].lstrip("/")
            self.assertTrue(path.exists(), icon["src"])
            w, h = (int(x) for x in icon["sizes"].split("x"))
            head = path.read_bytes()[:24]
            self.assertEqual(head[:8], b"\x89PNG\r\n\x1a\n")
            self.assertEqual((int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")), (w, h))

    def test_safe_area_and_tokens(self):
        self.assertIn("env(safe-area-inset-bottom", CSS)
        self.assertIn("env(safe-area-inset-top", CSS)
        root = re.search(r":root\s*{([^}]*)}", CSS).group(1)
        for token in ("--bg:", "--card:", "--line:", "--text:", "--muted:", "--accent:",
                      "--green:", "--red:", "--amber:", "--r-card:", "--sidebar-w:", "--tabbar-h:"):
            self.assertIn(token, root)
        # Old names stay as aliases so untouched markup keeps its colours.
        for alias in ("--bg-2:", "--border:", "--text-2:", "--radius:"):
            self.assertIn(alias, root)


class Routes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(os.environ["HORIZON_DB_PATH"])
        for p in (path, Path(str(path) + "-wal"), Path(str(path) + "-shm")):
            if p.exists():
                p.unlink()
        dbmod.init_db()
        cls.client = create_app().test_client()

    def test_manifest_route(self):
        r = self.client.get("/manifest.webmanifest")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.mimetype, "application/manifest+json")
        self.assertEqual(json.loads(r.data)["name"], "Horizon")

    def test_index_served(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b'id="app"', r.data)

    def test_alert_settings_carry_next_check(self):
        r = self.client.get("/api/alerts/settings")
        nxt = datetime.fromisoformat(r.get_json()["data"]["next_check_at"])
        self.assertIsNotNone(nxt.tzinfo)
        self.assertLess(nxt.weekday(), 5)


class NextCheck(unittest.TestCase):
    """next_check_at on the NYSE calendar, After close + 15 (step 4)."""
    CFG = {"when": "after", "offset": 15, "up_by": "07:00"}

    def at(self, *args):
        return datetime(*args, tzinfo=alert_job.ET)

    def nxt(self, now):
        return alert_job.next_check(now, cfg=self.CFG)[0]

    def test_later_today(self):
        self.assertEqual(self.nxt(self.at(2026, 11, 30, 9, 0)), self.at(2026, 11, 30, 16, 15))

    def test_past_slot_rolls_to_tomorrow(self):
        self.assertEqual(self.nxt(self.at(2026, 12, 1, 16, 15)), self.at(2026, 12, 2, 16, 15))

    def test_skips_weekend(self):
        # Fri 27 Nov closes at 13:00, so after its slot, Sat and Sun all land on Monday.
        for now in (self.at(2026, 11, 27, 17, 0), self.at(2026, 11, 28, 9, 0), self.at(2026, 11, 29, 23, 0)):
            self.assertEqual(self.nxt(now), self.at(2026, 11, 30, 16, 15))

    def test_skips_holiday_and_uses_early_close(self):
        # Thanksgiving (Thu 26 Nov) is shut; Friday is a 13:00 early close.
        self.assertEqual(self.nxt(self.at(2026, 11, 25, 17, 0)), self.at(2026, 11, 27, 13, 15))


if __name__ == "__main__":
    unittest.main()
