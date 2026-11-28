"""Step 5: the signal engine — arming rule, RSI rising 1, volume tolerance,
the sell rule's falling RSI and HIGH-risk threshold, Value/Swing, ADD gating,
profit-only SELL, thesis EXIT and the Candidate / Written off labels.

    venv/bin/python -m unittest discover -s tests -t .

Same temp-DB setup as test_signal_catchup (HORIZON_DB_PATH via setdefault; the
name sorts after test_ibkr_import). No network: indicator series are supplied
directly, and prices / pushes are replaced with recorders.
"""

import os
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_TMP = tempfile.mkdtemp(prefix="horizon-test-")
os.environ.setdefault("HORIZON_DB_PATH", str(Path(_TMP) / "horizon.db"))

import db as dbmod                    # noqa: E402
import notify                         # noqa: E402
import alert_job                      # noqa: E402
import labels                         # noqa: E402
import signals                        # noqa: E402
import watch_sync                     # noqa: E402


def _reset_db():
    path = Path(os.environ["HORIZON_DB_PATH"])
    for p in (path, Path(str(path) + "-wal"), Path(str(path) + "-shm")):
        if p.exists():
            p.unlink()
    dbmod.init_db()


class Engine(unittest.TestCase):
    """evaluate() over hand-written indicator series, so each rule is tested
    on its own. Bars are 2026-11-0N; volume 100 against an MA of 100 unless a
    test changes it."""

    def setUp(self):
        self._real = signals.compute_indicators

    def tearDown(self):
        signals.compute_indicators = self._real

    def run_engine(self, rsi, k=None, d=None, vol=None, vol_ma=100.0, params=None,
                   risk=None):
        n = len(rsi)
        k = k if k is not None else [15.0] * n
        d = d if d is not None else [10.0] * n
        vol = vol if vol is not None else [100.0] * n
        bars = [{"date": f"2026-11-{i + 1:02d}", "close": 100.0, "high": 101.0,
                 "low": 99.0, "volume": vol[i]} for i in range(n)]
        signals.compute_indicators = lambda b, p=None: {
            "rsi": list(rsi), "k": list(k), "d": list(d), "vol_ma": [vol_ma] * n}
        return signals.evaluate(bars, params=params, risk=risk)

    def buys(self, series):
        return [i for i, s in enumerate(series) if s["buy"]]

    def sells(self, series):
        return [i for i, s in enumerate(series) if s["sell"]]

    # -- BUY ---------------------------------------------------------------

    def test_back_above_35_and_rising_still_buys_when_armed(self):
        # Closed at 33 two bars ago; today 38 and rising: the course's
        # "back above 35 and rising" entry the old rule missed.
        s = self.run_engine([40, 33, 36, 38])
        self.assertEqual(self.buys(s), [2])     # first rising bar inside the window
        self.assertTrue(s[3]["armed"])

    def test_arming_window_expires(self):
        # Below 35 six bars before the rising bar: outside a 5-bar window.
        # The early up-bars are kept out by the stochastic.
        rsi = [33, 36, 37, 37, 37, 37, 38]
        d = [10, 25, 25, 25, 25, 25, 10]
        self.assertEqual(self.buys(self.run_engine(rsi, d=d)), [])
        self.assertEqual(self.buys(self.run_engine(rsi, d=d, params={"arm_window": 8})), [6])

    def test_rsi_must_rise_today(self):
        self.assertEqual(self.buys(self.run_engine([40, 33, 33])), [])     # flat
        self.assertEqual(self.buys(self.run_engine([40, 34, 32])), [])     # falling
        self.assertEqual(self.buys(self.run_engine([40, 30, 31])), [2])    # one up-bar is enough

    def test_stochastic_gate(self):
        self.assertEqual(self.buys(self.run_engine([40, 30, 31], d=[10, 10, 25])), [])
        self.assertEqual(self.buys(self.run_engine([40, 30, 31], k=[15, 15, 9])), [])

    def test_volume_tolerance(self):
        rsi = [40, 30, 31]
        self.assertEqual(self.buys(self.run_engine(rsi, vol=[100, 100, 82])), [2])
        self.assertEqual(self.buys(self.run_engine(rsi, vol=[100, 100, 79])), [])
        self.assertEqual(self.buys(self.run_engine(rsi, vol=[100, 100, 92],
                                                   params={"vol_tolerance_pct": 100})), [])
        self.assertEqual(self.buys(self.run_engine(rsi, vol=[100, 100, 100],
                                                   params={"vol_tolerance_pct": 100})), [2])
        self.assertEqual(self.buys(self.run_engine(rsi, vol=[100, 100, 10],
                                                   params={"use_vol_filter": False})), [2])

    def test_vol_default_migration(self):
        # Step 6: a stored 90 (the old default) moves to 80 once; a later 90 stays.
        import json
        _reset_db()
        with dbmod.get_db() as db:
            db.execute("DELETE FROM settings WHERE key = 'migrated_vol_tolerance_80'")
            db.execute("UPDATE settings SET value = ? WHERE key = 'alert_signal'",
                       (json.dumps({"vol_tolerance_pct": 90, "arm_window": 5}),))
        dbmod.init_db()
        self.assertEqual(dbmod.get_setting("alert_signal")["vol_tolerance_pct"], 80)
        dbmod.set_setting("alert_signal", {"vol_tolerance_pct": 90})
        dbmod.init_db()
        self.assertEqual(dbmod.get_setting("alert_signal")["vol_tolerance_pct"], 90)

    def test_edge_trigger_fires_once(self):
        self.assertEqual(self.buys(self.run_engine([40, 30, 31, 32, 33])), [2])

    def test_old_params_are_ignored(self):
        # A pre-step-5 stored alert_signal still loads; its keys just drop.
        p = signals.merged_params({"rsi_rising_bars": 2, "buy_rsi_trade": 20,
                                   "stoch_buy_max": 25})
        self.assertNotIn("rsi_rising_bars", p)
        self.assertEqual(p["stoch_buy_max"], 25)
        self.assertEqual((p["arm_window"], p["vol_tolerance_pct"]), (5, 80))

    # -- SELL --------------------------------------------------------------

    def test_sell_needs_rsi_turning_down(self):
        hi = dict(k=[85, 85, 82], d=[85, 85, 88])
        self.assertEqual(self.sells(self.run_engine([60, 64, 66], **hi)), [])   # still rising
        self.assertEqual(self.sells(self.run_engine([60, 66, 64], **hi)), [2])

    def test_sell_threshold_drops_to_55_when_risk_is_high(self):
        hi = dict(k=[85, 85, 82], d=[85, 85, 88])
        rsi = [55, 58, 57]
        self.assertEqual(self.sells(self.run_engine(rsi, **hi, risk="MED")), [])
        self.assertEqual(self.sells(self.run_engine(rsi, **hi, risk="HIGH")), [2])
        # Per-day map, as the backtest will pass it.
        self.assertEqual(self.sells(self.run_engine(rsi, **hi, risk={"2026-11-03": "HIGH"})), [2])
        self.assertEqual(self.sells(self.run_engine(rsi, **hi, risk={"2026-11-02": "HIGH"})), [])

    def test_sell_stochastic_gate(self):
        self.assertEqual(self.sells(self.run_engine([60, 66, 64], k=[85, 85, 90],
                                                    d=[85, 85, 88])), [])


class Labels(unittest.TestCase):
    def test_quality(self):
        self.assertEqual(labels.quality_label(7), labels.CANDIDATE)
        self.assertEqual(labels.quality_label(6), labels.WRITTEN_OFF)
        self.assertEqual(labels.quality_label(9, veto=True), labels.WRITTEN_OFF)
        self.assertEqual(labels.quality_label(10, financial=True), labels.WRITTEN_OFF)

    def test_legacy_decisions(self):
        self.assertEqual(labels.normalise("TRADE"), labels.CANDIDATE)
        self.assertEqual(labels.normalise("invest"), labels.CANDIDATE)
        self.assertEqual(labels.normalise("NO_ACTION"), labels.WRITTEN_OFF)
        self.assertEqual(labels.normalise(None), labels.WRITTEN_OFF)
        self.assertTrue(labels.is_candidate("CANDIDATE"))
        self.assertFalse(labels.is_candidate("WRITTEN_OFF"))

    def test_value_or_swing_from_price_only(self):
        self.assertEqual(labels.price_label(95, 100), "Value")
        self.assertEqual(labels.price_label(100, 100), "Value")     # "at or below"
        self.assertEqual(labels.price_label(101, 100), "Swing")
        self.assertIsNone(labels.price_label(101, None))

    def test_fundamentals_score(self):
        flags = {f: True for f in labels.FUND_FIELDS[:7]}
        flags["market_cap_ok"] = True        # not a fundamentals point
        self.assertEqual(labels.fundamentals_score(flags), 7)


class Decide(unittest.TestCase):
    def ctx(self, **kw):
        base = {"lot_pct": 1.5, "cap_pct": 5.0, "crash_risk": "OK", "fees": None,
                "positions": {"NFLX": {"pct": 3.0, "shares": 10.0, "cost": 1000.0,
                                       "avg_entry": 100.0}},
                "research": {"NFLX": {"label": labels.CANDIDATE, "mos": 110.0}}}
        base.update(kw)
        return base

    def test_buy_when_not_held(self):
        self.assertEqual(alert_job.decide("BUY", "MNST", "BUY", 50, self.ctx()), ("BUY", None))

    def test_no_trade_blocks_buy_and_add_but_not_sell(self):
        c = self.ctx(crash_risk="NO_TRADE")
        self.assertIsNone(alert_job.decide("BUY", "MNST", "BUY", 50, c)[0])
        self.assertIsNone(alert_job.decide("BUY", "NFLX", "HELD", 100, c)[0])
        self.assertEqual(alert_job.decide("SELL", "NFLX", "HELD", 120, c)[0], "SELL")

    def test_add_only_on_value_under_the_cap(self):
        c = self.ctx()
        self.assertEqual(alert_job.decide("BUY", "NFLX", "HELD", 105, c), ("ADD", None))
        action, why = alert_job.decide("BUY", "NFLX", "HELD", 115, c)       # Swing
        self.assertIsNone(action)
        self.assertIn("Swing", why)
        c["positions"]["NFLX"]["pct"] = 4.0                                  # 4 + 1.5 > 5
        action, why = alert_job.decide("BUY", "NFLX", "HELD", 105, c)
        self.assertIsNone(action)
        self.assertIn("cap", why)
        c["positions"]["NFLX"]["pct"] = 3.5                                  # exactly 5: fits
        self.assertEqual(alert_job.decide("BUY", "NFLX", "HELD", 105, c)[0], "ADD")

    def test_no_valuation_no_add(self):
        c = self.ctx(research={"NFLX": {"label": labels.CANDIDATE, "mos": None}})
        self.assertIsNone(alert_job.decide("BUY", "NFLX", "HELD", 50, c)[0])

    def test_sell_only_in_profit_after_fees(self):
        c = self.ctx()
        self.assertEqual(alert_job.decide("SELL", "NFLX", "HELD", 110, c), ("SELL", None))
        self.assertEqual(alert_job.decide("SELL", "NFLX", "HELD", 95, c),
                         (None, "held: in loss"))
        # Above cost per share, but the exit commission eats it: 10 × 100.02
        # = 1000.20, less the US$0.35 minimum + fees → under 1000.
        self.assertIsNone(alert_job.decide("SELL", "NFLX", "HELD", 100.02, c)[0])

    def test_written_off_exits_even_at_a_loss(self):
        c = self.ctx(research={"NFLX": {"label": labels.WRITTEN_OFF, "mos": 110.0}})
        self.assertEqual(alert_job.decide("SELL", "NFLX", "HELD", 80, c), ("EXIT", None))
        self.assertEqual(alert_job.decide("SELL", "NFLX", "HELD", 130, c), ("EXIT", None))

    def test_never_researched_is_not_written_off(self):
        c = self.ctx(research={})
        self.assertEqual(alert_job.decide("SELL", "NFLX", "HELD", 80, c)[0], None)


BARS = [{"date": d, "close": 100.0} for d in
        ("2026-11-23", "2026-11-24", "2026-11-25", "2026-11-27", "2026-11-30")]
MON = "2026-11-30"


class Runs(unittest.TestCase):
    """run_checks end to end with the decision layer in the way."""

    def setUp(self):
        _reset_db()
        dbmod.set_setting("ntfy_topic", "t")
        self.sent = []
        self._saved = (notify.push, alert_job.fetch_history, alert_job.evaluate,
                       alert_job._now_et)
        notify.push = lambda title, body, priority=None, tags=None: (
            self.sent.append((title, body)) or (True, None))
        alert_job.fetch_history = lambda t: (list(BARS), "test")
        self.direction = "sell"
        alert_job.evaluate = lambda bars, kind=None, params=None, risk=None: [
            {"date": b["date"], "close": b["close"], "rsi": 62.0, "k": 82.0, "d": 85.0,
             "buy": self.direction == "buy" and b["date"] == MON,
             "sell": self.direction == "sell" and b["date"] == MON} for b in bars]
        alert_job._now_et = lambda: datetime(2026, 11, 30, 16, 20, tzinfo=alert_job.ET)

    def tearDown(self):
        (notify.push, alert_job.fetch_history, alert_job.evaluate,
         alert_job._now_et) = self._saved

    def held(self, ticker, entry, decision=None):
        today = date.today().isoformat()
        with dbmod.get_db() as db:
            db.execute("INSERT INTO trades (ticker, strategy, entry_date, entry_price, shares, "
                       "entry_fee, currency) VALUES (?, 'TRADE', ?, ?, 10, 0, 'USD')",
                       (ticker, today, entry))
            if decision:
                db.execute("INSERT INTO researched_stocks (ticker, date_researched, decision, "
                           "updated_at) VALUES (?, ?, ?, ?)", (ticker, today, decision, today))
            db.execute("INSERT INTO alert_watch (ticker, bucket, kind, active, created_at, "
                       "last_checked_bar) VALUES (?, 'HELD', 'Trade', 1, ?, '2026-11-27')",
                       (ticker, today))

    def mark(self, ticker):
        with dbmod.get_db() as db:
            return db.execute("SELECT last_checked_bar FROM alert_watch WHERE ticker = ?",
                              (ticker,)).fetchone()[0]

    def test_sell_in_loss_is_held_and_logged(self):
        self.held("CRS", 110.0, "CANDIDATE")
        summary = alert_job.run_checks()
        self.assertEqual(self.sent, [])
        self.assertEqual(summary["fired"], 0)
        self.assertEqual(self.mark("CRS"), MON)          # processed, won't resurface
        self.assertTrue(any("CRS: SELL signal" in l and "held: in loss" in l
                            for l in alert_job.get_state()["output"]))

    def test_sell_in_profit_and_exit_in_loss_share_one_push(self):
        self.held("DECK", 90.0, "CANDIDATE")
        self.held("AGX", 120.0, "WRITTEN_OFF")
        alert_job.run_checks()
        self.assertEqual(len(self.sent), 1)
        title, body = self.sent[0]
        self.assertIn("EXIT AGX", body)
        self.assertIn("SELL DECK", body)
        with dbmod.get_db() as db:
            acts = {r["ticker"]: (r["action"], r["signal_dir"]) for r in db.execute(
                "SELECT ticker, action, signal_dir FROM alert_log WHERE ok = 1")}
        self.assertEqual(acts, {"AGX": ("EXIT", "SELL"), "DECK": ("SELL", "SELL")})

    def test_swing_add_is_skipped(self):
        self.direction = "buy"
        self.held("NFLX", 90.0, "CANDIDATE")
        with dbmod.get_db() as db:
            db.execute("INSERT INTO valuations (ticker, valuation_date, valuation_mos) "
                       "VALUES ('NFLX', '2026-11-01', 95.0)")   # price 100 > 95: Swing
        alert_job.run_checks()
        self.assertEqual(self.sent, [])
        self.assertEqual(self.mark("NFLX"), MON)

    def test_snapshot_says_why_nothing_went_out(self):
        self.held("CRS", 110.0, "CANDIDATE")
        rows = alert_job.current_state(prefetched={"CRS": (list(BARS), "test")})
        last = rows[0]["last_signal"]
        self.assertIsNone(last["action"])
        self.assertEqual((last["note"], last["delivery"]), ("held: in loss", "none"))
        self.assertEqual(rows[0]["label"], labels.CANDIDATE)


class Research(unittest.TestCase):
    def setUp(self):
        _reset_db()

    def test_init_db_maps_old_decisions(self):
        with dbmod.get_db() as db:
            for t, d in (("A", "TRADE"), ("B", "INVEST"), ("C", "NO_ACTION"), ("D", None)):
                db.execute("INSERT INTO researched_stocks (ticker, decision) VALUES (?, ?)", (t, d))
        dbmod.init_db()
        with dbmod.get_db() as db:
            got = {r["ticker"]: r["decision"] for r in
                   db.execute("SELECT ticker, decision FROM researched_stocks")}
        self.assertEqual(got, {"A": "CANDIDATE", "B": "CANDIDATE",
                               "C": "WRITTEN_OFF", "D": "WRITTEN_OFF"})

    def test_buy_list_is_candidates(self):
        today = date.today().isoformat()
        with dbmod.get_db() as db:
            for t, d in (("MNST", "CANDIDATE"), ("CRS", "WRITTEN_OFF")):
                db.execute("INSERT INTO researched_stocks (ticker, date_researched, decision, "
                           "updated_at) VALUES (?, ?, ?, ?)", (t, today, d, today))
        watch_sync.sync()
        with dbmod.get_db() as db:
            active = [r[0] for r in db.execute(
                "SELECT ticker FROM alert_watch WHERE active = 1")]
        self.assertEqual(active, ["MNST"])

    def test_research_state_reads_label_and_latest_mos(self):
        with dbmod.get_db() as db:
            db.execute("INSERT INTO researched_stocks (ticker, date_researched, decision) "
                       "VALUES ('NFLX', '2026-11-01', 'CANDIDATE')")
            db.execute("INSERT INTO valuations (ticker, valuation_date, valuation_mos) "
                       "VALUES ('NFLX', '2026-10-01', 80), ('NFLX', '2026-11-01', 95)")
            st = watch_sync.research_state(db)
        self.assertEqual(st["NFLX"], {"label": "CANDIDATE", "mos": 95})

    def test_research_route_stores_the_label(self):
        from flask import Flask
        from routes.research import bp
        app = Flask(__name__)
        app.register_blueprint(bp, url_prefix="/api/research")
        c = app.test_client()
        r = c.post("/api/research", json={"ticker": "MNST", "decision": "TRADE"}).get_json()
        self.assertEqual(r["data"]["decision"], "CANDIDATE")
        r = c.post("/api/research", json={"ticker": "CRS"}).get_json()
        self.assertEqual(r["data"]["decision"], "WRITTEN_OFF")

    def test_prefill_route_sets_the_label(self):
        from flask import Flask
        import routes.prefill as pf
        app = Flask(__name__)
        app.register_blueprint(pf.bp, url_prefix="/api/prefill")
        real = (pf.engine.analyze, pf.engine.to_horizon_prefill)
        try:
            flags = {f: True for f in labels.FUND_FIELDS[:7]}
            pf.engine.analyze = lambda t: {}
            pf.engine.to_horizon_prefill = lambda a: {"flags": dict(flags), "veto": False,
                                                      "financial": False}
            d = app.test_client().get("/api/prefill/MNST").get_json()["data"]
            self.assertEqual((d["quality_score"], d["label"]), (7, "CANDIDATE"))
            pf.engine.to_horizon_prefill = lambda a: {"flags": dict(flags), "veto": True,
                                                      "financial": False}
            d = app.test_client().get("/api/prefill/MNST").get_json()["data"]
            self.assertEqual(d["label"], "WRITTEN_OFF")
        finally:
            pf.engine.analyze, pf.engine.to_horizon_prefill = real


if __name__ == "__main__":
    unittest.main()
