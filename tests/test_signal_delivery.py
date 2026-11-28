"""Step 4: alert delivery — NYSE calendar, Before/After/Auto timing, one
summary push per run, the post-close follow-up and the ntfy click URL.

    venv/bin/python -m unittest discover -s tests -t .

Same temp-DB setup as test_signal_catchup (HORIZON_DB_PATH via setdefault, so
every module agrees on the file; the name sorts after test_ibkr_import for the
same reason). No network: prices and the signal series are
supplied, and notify.push / urlopen are replaced with recorders.
"""

import os
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_TMP = tempfile.mkdtemp(prefix="horizon-test-")
os.environ.setdefault("HORIZON_DB_PATH", str(Path(_TMP) / "horizon.db"))

import db as dbmod                    # noqa: E402
import notify                         # noqa: E402
import alert_job                      # noqa: E402
import alert_schedule as sched        # noqa: E402
import market_calendar as cal         # noqa: E402

ET = cal.ET
SYD = ZoneInfo("Australia/Sydney")


def et(*a):
    return datetime(*a, tzinfo=ET)


class Calendar(unittest.TestCase):
    def test_holidays_and_weekends_are_shut(self):
        for d in ("2026-11-26", "2026-12-25", "2026-07-03", "2026-04-03",
                  "2027-06-18", "2027-12-24", "2026-11-28"):
            self.assertFalse(cal.is_trading_day(date.fromisoformat(d)), d)
        self.assertIsNone(cal.close_dt(date(2026, 11, 26)))

    def test_early_closes_are_1pm(self):
        self.assertEqual(cal.close_time(date(2026, 11, 27)).hour, 13)
        self.assertEqual(cal.close_time(date(2026, 12, 24)).hour, 13)
        self.assertEqual(cal.close_time(date(2026, 11, 30)).hour, 16)

    def test_unknown_year_falls_back_to_weekdays(self):
        self.assertFalse(cal.known_year(2031))
        self.assertTrue(cal.is_trading_day(date(2031, 12, 25)))   # a Thursday
        self.assertTrue(cal.known_year(2026))

    def test_close_in_sydney_follows_both_daylight_savings(self):
        def syd(d):
            return cal.close_dt(d).astimezone(SYD).strftime("%H:%M")
        self.assertEqual(syd(date(2026, 6, 15)), "06:00")    # AU winter
        self.assertEqual(syd(date(2026, 10, 14)), "07:00")   # AU on DST, US not yet off
        self.assertEqual(syd(date(2026, 11, 30)), "08:00")   # AU summer
        self.assertEqual(syd(date(2026, 3, 18)), "07:00")    # US on DST, AU not yet off


class Timing(unittest.TestCase):
    def cfg(self, when, offset=15, up_by="07:00"):
        return {"when": when, "offset": offset, "up_by": up_by}

    def test_before_close_has_a_follow_up(self):
        slots = sched.slots_for_day(date(2026, 11, 30), self.cfg("before"), SYD)
        self.assertEqual(slots, [(et(2026, 11, 30, 15, 45), "provisional"),
                                 (et(2026, 11, 30, 16, 15), "followup")])

    def test_after_close_is_one_check(self):
        slots = sched.slots_for_day(date(2026, 11, 30), self.cfg("after", 20), SYD)
        self.assertEqual(slots, [(et(2026, 11, 30, 16, 20), "check")])

    def test_early_close_moves_the_slot(self):
        slots = sched.slots_for_day(date(2026, 11, 27), self.cfg("before"), SYD)
        self.assertEqual(slots[0], (et(2026, 11, 27, 12, 45), "provisional"))

    def test_holiday_has_no_slots(self):
        self.assertEqual(sched.slots_for_day(date(2026, 11, 26), self.cfg("before"), SYD), [])

    def test_auto_in_sydney(self):
        auto = self.cfg("auto")
        # Summer: close 08:00, so 07:45 is after "up by" 07:00 → before.
        self.assertEqual(sched.mode_for(date(2026, 11, 30), auto, SYD), "before")
        # Changeover week: close 07:00 → 06:45 is before 07:00 → after.
        self.assertEqual(sched.mode_for(date(2026, 10, 14), auto, SYD), "after")
        # Winter: close 06:00 → after.
        self.assertEqual(sched.mode_for(date(2026, 6, 15), auto, SYD), "after")
        # "At or after": up by exactly 06:45 counts.
        self.assertEqual(sched.mode_for(date(2026, 10, 14), self.cfg("auto", up_by="06:45"), SYD),
                         "before")

    def test_next_slot_skips_followup_when_asked(self):
        now = et(2026, 11, 30, 15, 50)
        self.assertEqual(sched.next_slot(now, self.cfg("before"), SYD),
                         (et(2026, 11, 30, 16, 15), "followup"))
        self.assertEqual(sched.next_slot(now, self.cfg("before"), SYD, include_followup=False),
                         (et(2026, 12, 1, 15, 45), "provisional"))

    def test_clean_clamps(self):
        c = sched.clean({"when": "sometime", "offset": 999, "up_by": "25:00"})
        self.assertEqual(c, {"when": "after", "offset": 120, "up_by": "07:00"})
        self.assertEqual(sched.clean({"offset": "x"})["offset"], 15)


class SummaryFormat(unittest.TestCase):
    CTX = {"ccy": "AUD", "lot_pct": 1.5, "lot_base": 163.4, "cap_pct": 5.0,
           "positions": {"NFLX": {"pct": 1.5 * 2, "avg_entry": 100.0},
                         "DECK": {"pct": 3.0, "avg_entry": 100.0}}}

    def item(self, action, ticker, price=106.1, **kw):
        return {"action": action, "ticker": ticker, "price": price, **kw}

    def test_spec_example(self):
        body = notify.summary_body([
            self.item("BUY", "MNST"),
            self.item("ADD", "NFLX"),
            self.item("SELL", "DECK"),
        ], self.CTX)
        self.assertEqual(body, "BUY MNST A$163 · ADD NFLX lot 3 (A$163, 0.5% room) · "
                               "SELL DECK 2 lots +6.1%")

    def test_unknowns_are_left_out(self):
        self.assertEqual(notify.format_item(self.item("ADD", "XYZ"), {}), "ADD XYZ")
        self.assertEqual(notify.format_item(self.item("SELL", "XYZ"), None), "SELL XYZ")

    def test_catch_up_and_provisional_tags(self):
        text = notify.format_item(self.item("BUY", "MNST", from_bar="2026-09-11"), self.CTX)
        self.assertEqual(text, "BUY MNST A$163 (from Fri 11 Sep close)")
        body = notify.summary_body([self.item("BUY", "MNST", provisional=True)], self.CTX)
        self.assertIn("BUY MNST A$163 (provisional)", body)
        self.assertIn("can still fade", body)
        self.assertEqual(notify.summary_title([self.item("BUY", "M", provisional=True)]),
                         "Horizon: 1 action (before close)")


class ClickUrl(unittest.TestCase):
    def setUp(self):
        dbmod.init_db()
        dbmod.set_setting("ntfy_topic", "t")
        self.headers = None
        self._real = notify.urlopen

        class Resp:
            def __enter__(s): return s
            def __exit__(s, *a): return False
            def read(s): return b""

        def fake(req, timeout=None):
            self.headers = dict(req.header_items())
            return Resp()
        notify.urlopen = fake

    def tearDown(self):
        notify.urlopen = self._real
        dbmod.set_setting("ntfy_click_url", "")

    def test_click_header_opens_the_alerts_tab(self):
        dbmod.set_setting("ntfy_click_url", "100.64.1.2:5001/")
        notify.push("t", "b")
        self.assertEqual(self.headers.get("Click"), "http://100.64.1.2:5001/#/alerts")

    def test_no_click_url_no_header(self):
        dbmod.set_setting("ntfy_click_url", "")
        notify.push("t", "b")
        self.assertNotIn("Click", self.headers)


BARS = [{"date": d, "close": 100.0} for d in
        ("2026-11-23", "2026-11-24", "2026-11-25", "2026-11-27", "2026-11-30")]
MON = "2026-11-30"


class OnePush(unittest.TestCase):
    def setUp(self):
        path = Path(os.environ["HORIZON_DB_PATH"])
        for p in (path, Path(str(path) + "-wal"), Path(str(path) + "-shm")):
            if p.exists():
                p.unlink()
        dbmod.init_db()
        dbmod.set_setting("ntfy_topic", "t")
        self.sent = []
        self.ok = True
        self._saved = (notify.push, alert_job.fetch_history, alert_job.evaluate,
                       alert_job._now_et)

        def fake_push(title, body, priority=None, tags=None):
            self.sent.append((title, body, priority))
            return (True, None) if self.ok else (False, "ntfy down")
        notify.push = fake_push
        # Edges per ticker ("*" = any): {ticker: {bar date: ("buy", "sell")}}.
        # evaluate() has no ticker, so it reads the one fetched last.
        self.edges = {}
        self._ticker = None

        def fetch(t):
            self._ticker = t
            return list(BARS), "test"

        def evaluate(bars, kind=None, params=None, risk=None):
            e = self.edges.get(self._ticker, self.edges.get("*", {}))
            return [{"date": b["date"], "close": b["close"], "rsi": 30.0, "k": 15.0,
                     "d": 12.0, "buy": "buy" in e.get(b["date"], ()),
                     "sell": "sell" in e.get(b["date"], ())} for b in bars]
        alert_job.fetch_history = fetch
        alert_job.evaluate = evaluate
        alert_job._now_et = lambda: et(2026, 11, 30, 16, 20)

    def tearDown(self):
        (notify.push, alert_job.fetch_history, alert_job.evaluate,
         alert_job._now_et) = self._saved

    def watch(self, ticker, bucket="BUY", last="2026-11-27"):
        today = date.today().isoformat()
        with dbmod.get_db() as db:
            if bucket == "BUY":
                db.execute("INSERT INTO researched_stocks (ticker, date_researched, decision, "
                           "updated_at) VALUES (?, ?, 'TRADE', ?)", (ticker, today, today))
            else:
                db.execute("INSERT INTO trades (ticker, strategy, entry_date, entry_price, "
                           "shares, currency) VALUES (?, 'TRADE', ?, 90.0, 1, 'USD')",
                           (ticker, today))
            db.execute("INSERT INTO alert_watch (ticker, bucket, kind, active, created_at, "
                       "last_checked_bar) VALUES (?, ?, 'Trade', 1, ?, ?)",
                       (ticker, bucket, today, last))

    def marks(self):
        with dbmod.get_db() as db:
            return {r["ticker"]: r["last_checked_bar"] for r in
                    db.execute("SELECT ticker, last_checked_bar FROM alert_watch")}

    def test_every_action_goes_in_one_message(self):
        self.watch("MNST")
        self.watch("DECK", bucket="HELD")
        with dbmod.get_db() as db:   # a Value stock, so the add goes out (step 5)
            db.execute("INSERT INTO valuations (ticker, valuation_date, valuation_mos) "
                       "VALUES ('DECK', '2026-11-01', 120.0)")
        self.edges = {"*": {MON: ("buy", "sell")}}

        summary = alert_job.run_checks()

        self.assertEqual(len(self.sent), 1)
        title, body, prio = self.sent[0]
        self.assertEqual(title, "Horizon: 3 actions")
        self.assertIn("ADD DECK", body)
        self.assertIn("SELL DECK", body)
        self.assertIn("+11.1%", body)          # 100 vs a 90 entry
        self.assertIn("BUY MNST", body)
        self.assertEqual(prio, 4)              # a SELL is in it
        self.assertEqual(summary["fired"], 3)
        with dbmod.get_db() as db:
            n = db.execute("SELECT COUNT(*) FROM alert_log WHERE ok = 1").fetchone()[0]
        self.assertEqual(n, 3)                 # still one log row per action
        self.assertEqual(self.marks(), {"MNST": MON, "DECK": MON})

    def test_failed_push_holds_only_the_watermarks_with_an_action(self):
        self.watch("MNST")
        self.watch("QUIET")
        self.edges = {"MNST": {MON: ("buy",)}}
        self.ok = False

        summary = alert_job.run_checks()

        self.assertEqual(summary["failed"], 1)
        self.assertEqual(self.marks(), {"MNST": "2026-11-27", "QUIET": MON})
        with dbmod.get_db() as db:
            row = db.execute("SELECT ok, error FROM alert_log").fetchone()
        self.assertEqual((row["ok"], row["error"]), (0, "ntfy down"))

        # Retried next run, and then it goes.
        self.ok = True
        alert_job.run_checks()
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.marks()["MNST"], MON)

    def test_quiet_day_sends_nothing_unless_toggled(self):
        self.watch("MNST")
        alert_job.run_checks(scheduled=True)
        self.assertEqual(self.sent, [])

        dbmod.set_setting("alert_all_quiet", True)
        with dbmod.get_db() as db:
            db.execute("UPDATE alert_watch SET last_checked_bar = '2026-11-27'")
        alert_job.run_checks(scheduled=True)
        self.assertEqual([s[0] for s in self.sent], ["Horizon: all quiet"])

        # Check now / boot catch-up never send it.
        alert_job.run_checks()
        self.assertEqual(len(self.sent), 1)

    def test_followup_says_only_what_did_not_hold(self):
        self.watch("MNST")
        self.watch("NFLX")
        self.edges = {"*": {MON: ("buy",)}}
        alert_job._now_et = lambda: et(2026, 11, 30, 15, 45)
        alert_job.run_checks(provisional=True)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("(provisional)", self.sent[0][1])

        # At the close MNST held and NFLX faded.
        alert_job._now_et = lambda: et(2026, 11, 30, 16, 15)
        self.edges = {"MNST": {MON: ("buy",)}}

        res = alert_job.run_followup()

        self.assertEqual(res, {"held": 1, "faded": 1})
        self.assertEqual(len(self.sent), 2)
        title, body, _ = self.sent[1]
        self.assertEqual(title, "Horizon: did not hold")
        self.assertEqual(body, "BUY NFLX did not hold at the close")
        # No watermark moves: the closed bar is the next slot's business.
        self.assertEqual(self.marks(), {"MNST": "2026-11-27", "NFLX": "2026-11-27"})

        # Settled: a second follow-up says nothing.
        alert_job.run_followup()
        self.assertEqual(len(self.sent), 2)

    def test_followup_silent_when_everything_held(self):
        self.watch("MNST")
        self.edges = {"*": {MON: ("buy",)}}
        alert_job._now_et = lambda: et(2026, 11, 30, 15, 45)
        alert_job.run_checks(provisional=True)
        alert_job._now_et = lambda: et(2026, 11, 30, 16, 15)

        self.assertEqual(alert_job.run_followup(), {"held": 1, "faded": 0})
        self.assertEqual(len(self.sent), 1)

    def test_early_close_bar_counts_as_complete_after_1pm(self):
        bars = [{"date": "2026-11-27", "close": 1.0}]
        self.assertEqual(alert_job._completed_bars(bars, et(2026, 11, 27, 12, 59)), [])
        self.assertEqual(alert_job._completed_bars(bars, et(2026, 11, 27, 13, 15)), bars)


if __name__ == "__main__":
    unittest.main()
