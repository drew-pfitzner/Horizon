"""Step 8: research automation — Terry PDF import and the weekly Prefill job.

    venv/bin/python -m unittest discover -s tests -t .

Same temp-DB setup as test_signal_engine (HORIZON_DB_PATH via setdefault; the
name sorts after test_ibkr_import). No network and no PDFs on disk: the PDF
text is written inline (copied from real files' pypdf output) and Prefill is
a stub.
"""

import io
import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_TMP = tempfile.mkdtemp(prefix="horizon-test-")
os.environ.setdefault("HORIZON_DB_PATH", str(Path(_TMP) / "horizon.db"))

import db as dbmod                    # noqa: E402
import labels                         # noqa: E402
import prefill_job                    # noqa: E402
import terry_import as ti             # noqa: E402
import watch_sync                     # noqa: E402

WEEKLY = """As at: 25-Nov-26
Status / List Stock Code Company Name Current Price # Criteria Passed /10 # Smart Money Holding > 5%
Bought (Invest+Trade) MELI MercadoLibre, Inc. $1,450.31 61 4 No Undervalued Software & IT Services USD 38.90 8.8 1.24 0.00% N
Watch (Invest+Trade) GLD SPDR Gold $325.46 ETF: Gold USD #FIELD!
Watch (Trade) CMI CUMMINS INC. $414.93 9 0 1 No Undervalued Automobiles & Auto Parts USD 17.32 4.76 0.77 1.77% N
Watch (Trade) NAB NATIONAL AUSTRALIA BANK LIMITED $36.64 3 00No Overvalued Banking Services AUD 18.33 1.84 11.63 4.42% N
To Sell (Trade) INDA iShares:MSCI India $49.95 #FIELD! USD #FIELD!
Bought (Trade) BF.B BROWN‐FORMAN CORPORATION $23.49 7 0 1 No Undervalued Beverages USD 13.71 1.45 0.7 2.28% N
#FIELD! #FIELD!
DISCLAIMER: Stocks listed are NOT a recommendation to buy or sell any security.
Weekly Stock Summary
"""

ST_CURRENT = """Date: 25/11/2026
Status Symbol Name Industry Currency Entry Date Entry Price Position Size Total Size Days Comments
Open ADBE ADOBE INC. Software & IT Services USD 17/06/2026 $207.32 0.75% 4.75% 161 Trading Portfolio
Open ADBE ADOBE INC. Software & IT Services USD 1/04/2026 $243.08 0.75% 238 Trading Portfolio
Open GLD SPDR Gold ETF: Gold Trust USD 26/03/2026 $416.29 0.75% 244 Trading Portfolio
Open CMI CUMMINS INC. Automobiles & Auto Parts USD 10/11/2026 $598.88 0.75% 0.75% 15 Trading Portfolio
"""

OLD_WEEKLY = """As at: 16-Apr-26
To Sell (Trade) ADBE ADOBE INC. $337.12 Software & IT Services USD 31.19
"""


def _reset_db():
    path = Path(os.environ["HORIZON_DB_PATH"])
    for p in (path, Path(str(path) + "-wal"), Path(str(path) + "-shm")):
        if p.exists():
            p.unlink()
    dbmod.init_db()


def _stub(score=7, veto=False, financial=False, price=50.0, error=None):
    """A to_horizon_prefill() result with `score` of the 10 fundamentals."""
    def fetch(ticker):
        if error:
            return {"ticker": ticker, "error": error}
        flags = {f: i < score for i, f in enumerate(labels.FUND_FIELDS)}
        flags["price_below_mos"] = True
        val = {"current_price": price, "required_return": 10.0,
               "total_equity_m": 1000.0, "shares_outstanding_m": 10.0}
        for i in range(1, 6):
            val[f"roe{i}"], val[f"payout{i}"] = 20.0, 25.0   # payout as %, like the form
        return {"ticker": ticker, "company_name": f"{ticker} INC.", "flags": flags,
                "veto": veto, "veto_reason": "median ROE > 50%" if veto else None,
                "financial": financial, "has_valuation": True, "valuation": val}
    return fetch


def _rows():
    with dbmod.get_db() as db:
        return {r["ticker"]: dict(r) for r in db.execute("SELECT * FROM researched_stocks")}


class Parse(unittest.TestCase):
    def test_weekly_summary_rows_and_status(self):
        rows = {r["ticker"]: r for r in ti.parse_weekly_summary(WEEKLY)}
        self.assertEqual(set(rows), {"MELI", "GLD", "CMI", "NAB", "INDA", "BF.B"})
        self.assertEqual(rows["MELI"]["status"], "Bought (Invest+Trade)")
        self.assertEqual(rows["INDA"]["status"], "To Sell (Trade)")
        self.assertEqual(rows["MELI"]["name"], "MercadoLibre, Inc.")
        self.assertEqual(rows["NAB"]["currency"], "AUD")
        self.assertEqual(rows["CMI"]["currency"], "USD")
        self.assertTrue(rows["GLD"]["etf"])
        self.assertTrue(rows["INDA"]["etf"])      # #FIELD! industry, caught by the name
        self.assertFalse(rows["CMI"]["etf"])
        self.assertEqual(rows["BF.B"]["name"], "BROWN-FORMAN CORPORATION")

    def test_current_rows_one_per_lot(self):
        rows = ti.parse_current(ST_CURRENT, "ST")
        self.assertEqual([r["ticker"] for r in rows], ["ADBE", "ADBE", "GLD", "CMI"])
        self.assertEqual({r["book"] for r in rows}, {"ST"})
        self.assertTrue(rows[2]["etf"])

    def test_file_kinds_and_dates(self):
        f = ti.parse_file("20261125_Weekly_Summary.pdf", WEEKLY)
        self.assertEqual((f["kind"], f["as_of"], len(f["rows"])), ("weekly_summary", "2026-11-25", 6))
        f = ti.parse_file("20261125_ST_Trading_Portfolio-Current.pdf", ST_CURRENT)
        self.assertEqual((f["kind"], len(f["rows"])), ("st_current", 4))
        f = ti.parse_file("20261125_LT_Growth_and_Income_Portfolio-Current.pdf", ST_CURRENT)
        self.assertEqual(f["kind"], "lt_current")
        self.assertEqual(f["rows"][0]["book"], "LT")
        f = ti.parse_file("20261125_To_Buy_US.pdf", "")
        self.assertEqual(f["rows"], [])
        self.assertIn("image-only", f["note"])
        f = ti.parse_file("20261125_ST_Trading_Portfolio-Past_History.pdf", "Closed X ...")
        self.assertEqual((f["kind"], f["rows"]), ("past_history", []))
        # No stamp in the name: the text's own date.
        self.assertEqual(ti.as_of("summary.pdf", WEEKLY), "2026-11-25")
        self.assertEqual(ti.as_of("current.pdf", ST_CURRENT), "2026-11-25")

    def test_symbols(self):
        self.assertEqual(ti.symbol("BF.B"), "BF-B")
        self.assertEqual(ti.symbol("BRK"), "BRK-B")
        self.assertEqual(ti.symbol("cmi"), "CMI")

    def test_merge_status_and_books(self):
        files = [ti.parse_file("20261125_Weekly_Summary.pdf", WEEKLY),
                 ti.parse_file("20261125_ST_Trading_Portfolio-Current.pdf", ST_CURRENT),
                 ti.parse_file("20261125_LT_Growth_and_Income_Portfolio-Current.pdf", ST_CURRENT)]
        by = {e["ticker"]: e for e in ti.merge(files)}
        self.assertEqual(by["CMI"]["status"], "Watch (Trade)")      # Summary wins on the same day
        self.assertEqual(by["CMI"]["books"], ["LT", "ST"])
        self.assertEqual(by["ADBE"]["status"], "Open (LT+ST)")
        self.assertIn("BF-B", by)
        self.assertEqual(by["BF-B"]["terry_code"], "BF.B")
        self.assertEqual(ti.latest_as_of(files), "2026-11-25")

    def test_newer_current_outdates_an_old_summary(self):
        files = [ti.parse_file("20260416_Weekly_Summary.pdf", OLD_WEEKLY),
                 ti.parse_file("20261125_ST_Trading_Portfolio-Current.pdf", ST_CURRENT)]
        by = {e["ticker"]: e for e in ti.merge(files)}
        self.assertEqual(by["ADBE"]["status"], "Open (ST)")

    def test_plan_actions(self):
        files = [ti.parse_file("20261125_Weekly_Summary.pdf", WEEKLY)]
        research = {
            "CMI": {"decision": "WRITTEN_OFF", "confirmed": 1},
            "MELI": {"decision": "CANDIDATE", "confirmed": 1},
            "BF-B": {"decision": "CANDIDATE", "confirmed": 0},
        }
        by = {e["ticker"]: e for e in ti.plan(ti.merge(files), research)}
        self.assertEqual(by["CMI"]["action"], "refresh")
        self.assertEqual(by["MELI"]["action"], "keep")
        self.assertEqual(by["BF-B"]["action"], "keep")
        self.assertIn("waiting", by["BF-B"]["reason"])
        self.assertEqual(by["NAB"]["action"], "skip")
        self.assertEqual(by["GLD"]["action"], "skip")
        self.assertEqual(by["INDA"]["action"], "skip")
        files = [ti.parse_file("20261125_ST_Trading_Portfolio-Current.pdf", ST_CURRENT)]
        by = {e["ticker"]: e for e in ti.plan(ti.merge(files), {})}
        self.assertEqual(by["ADBE"]["action"], "new")


class Writer(unittest.TestCase):
    def setUp(self):
        _reset_db()
        self._fetch = prefill_job.fetch
        self._pause = prefill_job.PAUSE
        prefill_job.PAUSE = 0

    def tearDown(self):
        prefill_job.fetch = self._fetch
        prefill_job.PAUSE = self._pause

    def test_new_ticker_lands_waiting_with_a_valuation(self):
        prefill_job.fetch = _stub(score=8)
        r = prefill_job.prefill_one("CMI", terry={"status": "Watch (Trade)", "as_of": "2026-11-25"})
        self.assertTrue(r["ok"] and r["waiting"] and r["changed"])
        row = _rows()["CMI"]
        self.assertEqual((row["decision"], row["fundamentals_score"], row["confirmed"]),
                         ("CANDIDATE", 8, 0))
        self.assertEqual(row["date_researched"], date.today().isoformat())
        self.assertEqual((row["terry_status"], row["terry_as_of"]), ("Watch (Trade)", "2026-11-25"))
        self.assertEqual(row["company_name"], "CMI INC.")
        self.assertEqual(row["price_below_mos"], 1)
        with dbmod.get_db() as db:
            v = dict(db.execute("SELECT * FROM valuations WHERE id = ?",
                                (row["latest_valuation_id"],)).fetchone())
        self.assertAlmostEqual(v["payout1"], 0.25)          # % → decimal, as the form does
        self.assertGreater(v["valuation_mos"], 0)
        self.assertEqual(v["ticker"], "CMI")

    def test_waiting_rows_feed_nothing_until_confirmed(self):
        prefill_job.fetch = _stub(score=8)
        prefill_job.prefill_one("CMI")
        watch_sync.sync()
        with dbmod.get_db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM alert_watch WHERE active = 1")
                             .fetchone()[0], 0)
            # The label waits; the valuation's MOS is just a number and still reads.
            self.assertIsNone(watch_sync.research_state(db)["CMI"]["label"])
            db.execute("UPDATE researched_stocks SET confirmed = 1")
        watch_sync.sync()
        with dbmod.get_db() as db:
            self.assertEqual([r[0] for r in db.execute(
                "SELECT ticker FROM alert_watch WHERE active = 1")], ["CMI"])

    def test_rerun_same_label_stays_confirmed_and_refreshes_date(self):
        old = (date.today() - timedelta(days=200)).isoformat()
        with dbmod.get_db() as db:
            db.execute("INSERT INTO researched_stocks (ticker, date_researched, decision, notes, "
                       "tech_rsi_ok, confirmed, updated_at) VALUES "
                       "('NFLX', ?, 'CANDIDATE', 'my note', 1, 1, ?)", (old, old))
        prefill_job.fetch = _stub(score=9)
        r = prefill_job.prefill_one("NFLX")
        self.assertFalse(r["changed"] or r["waiting"])
        row = _rows()["NFLX"]
        self.assertEqual((row["confirmed"], row["date_researched"]), (1, date.today().isoformat()))
        self.assertEqual((row["notes"], row["tech_rsi_ok"]), ("my note", 1))   # left alone
        self.assertEqual(row["fundamentals_score"], 9)
        self.assertEqual(len(_rows()), 1)                                      # in place

    def test_changed_label_waits_for_confirm(self):
        with dbmod.get_db() as db:
            db.execute("INSERT INTO researched_stocks (ticker, date_researched, decision, confirmed) "
                       "VALUES ('CRS', '2026-11-01', 'CANDIDATE', 1)")
        prefill_job.fetch = _stub(score=5)
        r = prefill_job.prefill_one("CRS")
        self.assertTrue(r["changed"] and r["waiting"])
        self.assertEqual((r["previous"], r["label"]), ("CANDIDATE", "WRITTEN_OFF"))
        self.assertEqual(_rows()["CRS"]["confirmed"], 0)

    def test_veto_and_financial_write_off(self):
        prefill_job.fetch = _stub(score=10, veto=True)
        self.assertEqual(prefill_job.prefill_one("AAPL")["label"], "WRITTEN_OFF")
        prefill_job.fetch = _stub(score=10, financial=True)
        r = prefill_job.prefill_one("JPM")
        self.assertEqual((r["label"], r["veto"]), ("WRITTEN_OFF", "financial sector"))

    def test_failure_writes_nothing(self):
        with dbmod.get_db() as db:
            db.execute("INSERT INTO researched_stocks (ticker, date_researched, decision, confirmed) "
                       "VALUES ('SAP', '2026-01-01', 'CANDIDATE', 1)")
        prefill_job.fetch = _stub(error="IFRS filer not supported")
        r = prefill_job.prefill_one("SAP")
        self.assertFalse(r["ok"])
        self.assertEqual(_rows()["SAP"]["date_researched"], "2026-01-01")

        def boom(t):
            raise TimeoutError("SEC timed out")
        prefill_job.fetch = boom
        self.assertIn("SEC timed out", prefill_job.prefill_one("NEW")["error"])
        self.assertNotIn("NEW", _rows())

    def test_weekly_targets_are_holdings_and_confirmed_candidates(self):
        with dbmod.get_db() as db:
            db.execute("INSERT INTO trades (ticker, entry_date, entry_price, shares) "
                       "VALUES ('DECK', '2026-10-01', 90, 1)")
            db.execute("INSERT INTO trades (ticker, entry_date, entry_price, shares, exit_date) "
                       "VALUES ('OLD', '2026-01-01', 90, 1, '2026-02-01')")
            for t, d, c in (("MNST", "CANDIDATE", 1), ("CRS", "WRITTEN_OFF", 1),
                            ("PEND", "CANDIDATE", 0)):
                db.execute("INSERT INTO researched_stocks (ticker, date_researched, decision, "
                           "confirmed) VALUES (?, '2026-11-01', ?, ?)", (t, d, c))
        self.assertEqual(prefill_job.weekly_targets(), ["DECK", "MNST"])

    def test_run_logs_and_stamps(self):
        prefill_job.fetch = _stub(score=8)
        res = prefill_job.run([{"ticker": "CMI", "status": "Watch (Trade)", "as_of": "2026-11-25"},
                               "MNST"], reason="import")
        self.assertEqual([r["ticker"] for r in res], ["CMI", "MNST"])
        st = prefill_job.get_state()
        self.assertEqual((st["status"], st["done"], st["total"]), ("done", 2, 2))
        self.assertTrue(any("waiting for Confirm" in line for line in st["output"]))
        self.assertEqual(dbmod.get_setting("prefill_last_run")["ok"], 2)
        self.assertFalse(prefill_job.is_running())

    def test_busy_run_is_refused(self):
        prefill_job._lock.acquire()
        try:
            self.assertEqual(prefill_job.run(["CMI"]), {"busy": True})
            self.assertFalse(prefill_job.start(["CMI"]))
            import update_job
            self.assertEqual(update_job._busy(), "research Prefill")
        finally:
            prefill_job._lock.release()

    def test_form_save_confirms(self):
        from flask import Flask
        from routes.research import bp
        prefill_job.fetch = _stub(score=8)
        prefill_job.prefill_one("CMI")
        rid = _rows()["CMI"]["id"]
        app = Flask(__name__)
        app.register_blueprint(bp, url_prefix="/api/research")
        r = app.test_client().put(f"/api/research/{rid}",
                                  json={"decision": "CANDIDATE"}).get_json()
        self.assertEqual(r["data"]["confirmed"], 1)


class Schedule(unittest.TestCase):
    def setUp(self):
        _reset_db()

    def test_defaults_on_saturday_morning(self):
        info = prefill_job.schedule_info()
        self.assertEqual((info["enabled"], info["day_name"], info["time"]), (True, "Saturday", "09:00"))

    def test_first_boot_stamps_a_baseline(self):
        now = prefill_job._now()
        self.assertFalse(prefill_job._due(now))
        self.assertTrue(dbmod.get_setting("prefill_last_auto_run"))
        self.assertFalse(prefill_job._due(now))

    def test_missed_slot_is_due(self):
        now = prefill_job._now()
        dbmod.set_setting("prefill_last_auto_run", (now - timedelta(days=8)).isoformat())
        self.assertTrue(prefill_job._due(now))
        dbmod.set_setting("prefill_last_auto_run", now.isoformat())
        self.assertFalse(prefill_job._due(now))

    def test_next_slot_lands_on_the_day_and_time(self):
        from alert_job import ET
        now = datetime(2026, 11, 25, 12, 0, tzinfo=ET)          # a Wednesday
        target = now + timedelta(seconds=prefill_job._next_run_delay(now))
        self.assertEqual((target.weekday(), target.hour, target.minute), (5, 9, 0))
        dbmod.set_setting("prefill_local_day", 2)
        dbmod.set_setting("prefill_local_time", "11:00")              # passed today → next week
        target = now + timedelta(seconds=prefill_job._next_run_delay(now))
        self.assertEqual((target.date().isoformat(), target.hour), ("2026-12-02", 11))


class Routes(unittest.TestCase):
    def setUp(self):
        _reset_db()
        from flask import Flask
        import routes.research_import as ri
        self.ri = ri
        self._pdf = ri._pdf_text
        self._start = prefill_job.start
        texts = {b"weekly": WEEKLY, b"current": ST_CURRENT, b"image": ""}
        ri._pdf_text = lambda data: texts[data]
        app = Flask(__name__)
        app.register_blueprint(ri.bp, url_prefix="/api/research-import")
        self.c = app.test_client()

    def tearDown(self):
        self.ri._pdf_text = self._pdf
        prefill_job.start = self._start

    def _upload(self, *files):
        data = {"files": [(io.BytesIO(body), name) for name, body in files]}
        return self.c.post("/api/research-import/preview", data=data,
                           content_type="multipart/form-data").get_json()

    def test_preview_writes_nothing(self):
        with dbmod.get_db() as db:
            db.execute("INSERT INTO researched_stocks (ticker, date_researched, decision) "
                       "VALUES ('CMI', '2026-11-01', 'WRITTEN_OFF')")
        d = self._upload(("20261125_Weekly_Summary.pdf", b"weekly"),
                         ("20261125_ST_Trading_Portfolio-Current.pdf", b"current"),
                         ("20261125_To_Buy_US.pdf", b"image"))["data"]
        self.assertEqual(d["as_of"], "2026-11-25")
        by = {t["ticker"]: t for t in d["tickers"]}
        self.assertEqual(by["CMI"]["action"], "refresh")
        self.assertEqual(by["ADBE"]["action"], "new")
        self.assertEqual(d["counts"]["skip"], 3)                 # GLD, NAB, INDA
        self.assertEqual([f["rows"] for f in d["files"]], [6, 4, 0])
        self.assertEqual(len(_rows()), 1)

    def test_preview_needs_files(self):
        r = self.c.post("/api/research-import/preview", data={},
                        content_type="multipart/form-data")
        self.assertEqual(r.status_code, 400)

    def test_apply_starts_the_job_and_stamps_the_import(self):
        seen = {}
        prefill_job.start = lambda entries, reason="manual": seen.update(e=entries, r=reason) or True
        r = self.c.post("/api/research-import/apply", json={
            "as_of": "2026-11-25", "files": ["20261125_Weekly_Summary.pdf"],
            "tickers": [{"ticker": "BF.B", "status": "Bought (Trade)"}, {"ticker": "CMI"}]})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(seen["r"], "import")
        self.assertEqual([e["ticker"] for e in seen["e"]], ["BF-B", "CMI"])
        self.assertEqual(seen["e"][0]["as_of"], "2026-11-25")
        info = self.c.get("/api/research-import/info").get_json()["data"]
        self.assertEqual(info["last_import"]["as_of"], "2026-11-25")

    def test_apply_refused_while_busy(self):
        prefill_job.start = lambda entries, reason="manual": False
        r = self.c.post("/api/research-import/apply", json={"tickers": [{"ticker": "CMI"}]})
        self.assertEqual(r.status_code, 409)

    def test_pending_and_confirm(self):
        with dbmod.get_db() as db:
            for t, c in (("CMI", 0), ("ADBE", 0), ("MNST", 1)):
                db.execute("INSERT INTO researched_stocks (ticker, decision, confirmed) "
                           "VALUES (?, 'CANDIDATE', ?)", (t, c))
        pend = self.c.get("/api/research-import/pending").get_json()["data"]
        self.assertEqual(sorted(r["ticker"] for r in pend), ["ADBE", "CMI"])
        self.assertEqual(self.c.get("/api/research-import/info").get_json()["data"]["pending"], 2)
        cmi = next(r["id"] for r in pend if r["ticker"] == "CMI")
        left = self.c.post("/api/research-import/confirm", json={"ids": [cmi]}).get_json()["data"]
        self.assertEqual([r["ticker"] for r in left], ["ADBE"])
        self.assertEqual(_rows()["CMI"]["confirmed"], 1)

    def test_schedule_put_validates(self):
        r = self.c.put("/api/research-import/schedule", json={"day": 9})
        self.assertEqual(r.status_code, 400)
        r = self.c.put("/api/research-import/schedule", json={"time": "25:00"})
        self.assertEqual(r.status_code, 400)
        d = self.c.put("/api/research-import/schedule",
                       json={"enabled": False, "day": 0, "time": "7:30"}).get_json()["data"]
        self.assertEqual((d["enabled"], d["day_name"], d["time"]), (False, "Monday", "07:30"))

    def test_run_now_needs_targets(self):
        r = self.c.post("/api/research-import/run", json={})
        self.assertEqual(r.status_code, 400)


if __name__ == "__main__":
    unittest.main()
