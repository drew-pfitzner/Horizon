"""Step 6: the backtest harness (spec §7) — Terry PDF rows, the legacy rule
set, the Value proxy, the simulator's position rules (BUY / ADD under the cap
on Value / profit-only SELL / Value exit 70 / Swing stop / cash), Terry's
replay, metrics, the plateau rule and the results route.

No network and no DB: universes are built by hand, the results route runs on
a bare Flask app with a temp HORIZON_BACKTEST_DIR.
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import backtest as bt            # noqa: E402
import signals                   # noqa: E402

CAL = ["2020-01-0%d" % d for d in range(1, 10)] + ["2020-01-%d" % d for d in range(10, 31)]


def uni(closes, buy=(), sell=(), rsi=None, value=None):
    """One-ticker universe on CAL[:len(closes)]."""
    n = len(closes)
    return {
        "dates": CAL[:n], "close": list(closes),
        "buy": [i in buy for i in range(n)], "sell": [i in sell for i in range(n)],
        "rsi": rsi or [50.0] * n, "value": value or [None] * n,
    }


class TerryPdf(unittest.TestCase):
    def test_closed_row(self):
        text = ("Closed AAPL APPLE INC. Computers, Phones & Household Electronics USD "
                "17/11/2018 $190.53 26/03/2019 $188.74 $0.73 ‐ 0.56% ‐1.57% 1.00% 129 Trading Portfolio\n"
                "Closed  A   AGILENT TECHNOLOGIES, INC.   Healthcare   USD   15/10/2021   $1,152.59"
                "   24/11/2021   $1,154.78   $0.00   1.44%   13.10%   0.75%   40   Trading Portfolio")
        rows = bt.parse_terry(text)
        self.assertEqual(len(rows), 2)
        a = rows[0]
        self.assertEqual((a["ticker"], a["currency"], a["entry_date"], a["exit_date"]),
                         ("AAPL", "USD", "2018-11-17", "2019-03-26"))
        self.assertEqual((a["entry_price"], a["exit_price"], a["pos_pct"]), (190.53, 188.74, 1.0))
        self.assertEqual((rows[1]["entry_price"], rows[1]["pos_pct"]), (1152.59, 0.75))

    def test_blank_position_size_and_dividends(self):
        rows = bt.parse_terry(
            "Closed GWW W.W. GRAINGER, INC. Machinery USD 7/08/2025 $960.27 6/09/2025 $993.47 $2.26 3.69% 44.93% 30\n"
            "Closed MOH MOLINA HEALTHCARE, INC. Healthcare USD 14/08/2025 $161.21 9/10/2025 $202.99 25.92% 168.92% 0.50% 56 X")
        self.assertEqual([r["pos_pct"] for r in rows], [bt.DEFAULT_POS_PCT, 0.5])

    def test_open_row_and_noise(self):
        rows = bt.parse_terry(
            "Status Symbol Name Industry Currency Entry Date Entry Price\n"
            "Open ADBE ADOBE INC. Software & IT Services USD 17/06/2026 $207.32 0.75% 4.75% 161 Trading Portfolio\n"
            "Open ADBE ADOBE INC. Software & IT Services USD 1/04/2026 $243.08 0.75% 238 Trading Portfolio\n"
            "Closed A2M THE A2 MILK COMPANY LIMITED Food & Tobacco AUD 24/12/2020 $11.23 29/06/2021 $6.11 $0.00 -45.59% -88.99% 0.50% 187 X")
        self.assertEqual([r["status"] for r in rows], ["open", "open", "closed"])
        self.assertIsNone(rows[0]["exit_date"])
        self.assertEqual(rows[0]["pos_pct"], 0.75)
        self.assertEqual(rows[2]["currency"], "AUD")

    def test_file_names(self):
        m = bt.FILE_RE.search("20261125_LT_Growth_and_Income_Portfolio-Past_History.pdf")
        self.assertEqual(m.groups(), ("20261125", "LT", "Past_History"))
        self.assertIsNone(bt.FILE_RE.search("20261125_Weekly_Summary.pdf"))

    def test_yahoo_symbol(self):
        self.assertEqual(bt.yahoo_symbol("brk.b"), "BRK-B")
        self.assertEqual(bt.yahoo_symbol("BRK"), "BRK-B")

    def test_us_session_from_au_date(self):
        cal = ["2018-11-15", "2018-11-16", "2018-11-19", "2018-11-20"]
        self.assertEqual(bt._trading_day_before(cal, "2018-11-17"), "2018-11-16")   # Sat → Fri
        self.assertEqual(bt._trading_day_before(cal, "2018-11-20"), "2018-11-19")   # AU Tue = US Mon
        self.assertEqual(bt._trading_day_before(cal, "2018-11-19"), "2018-11-16")   # AU Mon = US Fri


def _bars(closes, vols=None):
    return [{"date": CAL[i % len(CAL)], "open": c, "high": c + 1, "low": c - 1, "close": c,
             "volume": (vols[i] if vols else 1000.0)} for i, c in enumerate(closes)]


class Signals(unittest.TestCase):
    def test_legacy_buy_needs_rsi_under_level_today(self):
        # A long fall then one up day: RSI very low, %D low, %K above %D.
        closes = [100 - i for i in range(30)] + [71.5]
        vols = [1000.0] * 30 + [5000.0]
        buy, sell, rsi = bt.legacy_signals(_bars(closes, vols), "trade")
        self.assertTrue(buy[-1])
        self.assertFalse(any(sell))
        # Volume strictly above its MA: equal volume blocks the legacy buy.
        buy2, _, _ = bt.legacy_signals(_bars(closes), "trade")
        self.assertFalse(buy2[-1])

    def test_spec_signals_match_engine(self):
        closes = [100 - i for i in range(30)] + [71.5]
        b = _bars(closes)
        buy, sell, rsi = bt.spec_signals(b, 5, 90)
        rows = signals.evaluate(b, params={"arm_window": 5, "vol_tolerance_pct": 90})
        self.assertEqual(buy, [r["buy"] for r in rows])
        self.assertTrue(buy[-1])            # equal volume passes at 90%

    def test_value_refs(self):
        refs = bt.value_refs([float(i) for i in range(1, 8)], lookback=3, discount=0.9)
        self.assertEqual(refs[:2], [None, None])
        self.assertAlmostEqual(refs[2], 2 * 0.9)
        self.assertAlmostEqual(refs[6], 6 * 0.9)


class Simulate(unittest.TestCase):
    def run_one(self, u, **kw):
        return bt.simulate({"X": u}, CAL, CAL[0], CAL[len(u["dates"]) - 1], **kw)

    def test_buy_then_sell_in_profit_after_fees(self):
        r = self.run_one(uni([10, 10, 11, 11], buy={0}, sell={2}))
        self.assertEqual(len(r["trades"]), 1)
        t = r["trades"][0]
        self.assertEqual((t["entry"], t["exit"], t["reason"], t["lots"]), (CAL[0], CAL[2], "sell", 1))
        lot = 10_000 * 0.015
        fees = bt._fee(lot / 10, 10) + bt._fee(lot / 10, 11)
        self.assertAlmostEqual(r["curve"][-1][1], 10_000 + lot * 0.1 - fees, places=6)
        self.assertEqual(r["curve"][-1][2], 0.0)

    def test_sell_edge_at_a_loss_holds(self):
        r = self.run_one(uni([10, 9, 9], buy={0}, sell={1}))
        self.assertEqual(r["trades"], [])
        self.assertEqual(r["open"], 1)

    def test_add_only_on_value_and_under_cap(self):
        swing = self.run_one(uni([10] * 4, buy={0, 2}))
        self.assertEqual(swing["open"], 1)
        value = uni([10] * 8, buy={0, 1, 2, 3, 4, 5}, value=[11.0] * 8)
        r = self.run_one(value)
        # 1.5% lots against a 5% cap on cost: 3 lots (4.5%) fit, a 4th doesn't.
        inv = r["curve"][-1][2]
        self.assertAlmostEqual(inv, 3 * 150 / r["curve"][-1][1], delta=0.001)

    def test_cash_limits_buys(self):
        # 70 tickers all firing on day 0 at 1.5% of equity each: only as many
        # as the cash covers (66 lots ≈ 99%) get bought.
        u = {f"T{i:02d}": uni([10, 10], buy={0}) for i in range(70)}
        r = bt.simulate(u, CAL, CAL[0], CAL[1])
        self.assertEqual(r["open"], 66)
        self.assertGreater(r["curve"][-1][2], 0.98)

    def test_lot_tier(self):
        self.assertEqual(bt.lot_pct(19_999), 1.5)
        self.assertEqual(bt.lot_pct(20_000), 0.75)

    def test_swing_stop(self):
        u = uni([10, 9, 8.4, 7.4, 7], buy={0})
        self.assertEqual(self.run_one(u)["open"], 1)              # no stop: holds
        r = self.run_one(u, swing_stop=15)
        self.assertEqual([(t["exit"], t["reason"]) for t in r["trades"]], [(CAL[2], "stop")])
        r = self.run_one(u, swing_stop=25)
        self.assertEqual(r["trades"][0]["exit"], CAL[3])
        # A Value position is never stopped.
        v = dict(u, value=[11.0] * 5)
        self.assertEqual(self.run_one(v, swing_stop=15)["open"], 1)

    def test_value_exit_70(self):
        rsi = [30, 50, 65, 72, 75, 68, 60]
        closes = [10, 10.5, 11, 12, 13, 12.5, 12]
        u = uni(closes, buy={0}, sell={2}, rsi=rsi, value=[11.0] * 7)
        self.assertEqual(self.run_one(u)["trades"][0]["exit"], CAL[2])          # value_exit 60
        r = self.run_one(u, value_exit=70)
        self.assertEqual([(t["exit"], t["reason"]) for t in r["trades"]], [(CAL[5], "value exit")])
        # A Swing position keeps the normal SELL under value_exit 70.
        s = dict(u, value=[9.0] * 7)
        self.assertEqual(self.run_one(s, value_exit=70)["trades"][0]["exit"], CAL[2])


class Benchmarks(unittest.TestCase):
    def test_terry_replay(self):
        cal = CAL[:6]
        trades = [{"ticker": "X", "currency": "USD", "entry_date": cal[1], "entry_price": 100.0,
                   "exit_date": cal[4], "exit_price": 110.0, "pos_pct": 10.0}]
        closes = {"X": {d: 100.0 + i for i, d in enumerate(cal)}}
        r = bt.replay_terry(trades, closes, cal, cal[0], cal[-1])
        # Entry on cal[0] (AU date − 1), exit on cal[3]; marked by X's closes between.
        eq = dict((d, e) for d, e, _ in r["curve"])
        fee_in = bt._fee(10, 100)
        self.assertAlmostEqual(eq[cal[0]], 10_000 - fee_in)
        self.assertAlmostEqual(eq[cal[2]], 9_000 - fee_in + 1000 * 102 / 100)
        self.assertAlmostEqual(eq[cal[5]], 10_000 - fee_in + 100 - bt._fee(10, 110))
        self.assertEqual(r["wins"], 1)

    def test_buy_and_hold(self):
        closes = {CAL[0]: 100.0, CAL[1]: 110.0}
        r = bt.buy_and_hold(closes, CAL, CAL[0], CAL[1])
        self.assertAlmostEqual(r["curve"][-1][1], (100 - bt._fee(100, 100) / 100) * 110)


class Metrics(unittest.TestCase):
    def test_cagr_drawdown_invested(self):
        run = {"curve": [("2020-01-01", 10_000, 0.5), ("2020-07-01", 8_000, 0.5),
                         ("2021-01-01", 12_000, 0.2)],
               "trades": [{"pnl": 5}, {"pnl": -1}]}
        m = bt.metrics(run)
        self.assertAlmostEqual(m["cagr"], 0.2, delta=0.002)
        self.assertAlmostEqual(m["max_dd"], 0.2)
        self.assertAlmostEqual(m["avg_invested"], 0.4)
        self.assertEqual((m["trades"], m["win_rate"]), (2, 0.5))
        self.assertAlmostEqual(m["score"], m["cagr"] / 0.2)

    def test_near_terry(self):
        cal = CAL[:20]
        trades = [{"ticker": "X", "currency": "USD", "entry_date": cal[11]},   # US day cal[10]
                  {"ticker": "X", "currency": "USD", "entry_date": cal[19]},   # US day cal[18]
                  {"ticker": "A2M", "currency": "AUD", "entry_date": cal[5]}]
        self.assertEqual(bt.near_terry({"X": {cal[13]}}, trades, cal, cal[0], cal[-1]), 0.5)
        self.assertEqual(bt.near_terry({"X": {cal[14]}}, trades, cal, cal[0], cal[-1]), 0.0)


class Plateau(unittest.TestCase):
    def results(self, scores):
        out = []
        for arm in bt.GRID["arm_window"]:
            for vol in bt.GRID["vol_tolerance_pct"]:
                for vx in bt.GRID["value_exit"]:
                    for st in bt.GRID["swing_stop"]:
                        c = {"arm_window": arm, "vol_tolerance_pct": vol, "value_exit": vx, "swing_stop": st}
                        out.append({"combo": c, "is": {"score": scores(c)}})
        return out

    def test_spike_reverts_to_default(self):
        res = self.results(lambda c: 2.0 if c["arm_window"] == 8 and c["swing_stop"] == 15 else 1.0)
        best = {"arm_window": 8, "vol_tolerance_pct": 90, "value_exit": 60, "swing_stop": 15}
        chosen, notes = bt.plateau_pick(res, best)
        self.assertEqual(chosen["arm_window"], 5)
        self.assertEqual(chosen["swing_stop"], 0)
        self.assertIn("back to", notes["arm_window"])

    def test_plateau_is_kept(self):
        res = self.results(lambda c: 1.0 + (0.05 if c["arm_window"] == 3 else 0)
                           + (0.1 if c["value_exit"] == 70 else 0))
        best = {"arm_window": 3, "vol_tolerance_pct": 90, "value_exit": 70, "swing_stop": 0}
        chosen, notes = bt.plateau_pick(res, best)
        self.assertEqual(chosen, best)
        self.assertIn("kept", notes["arm_window"])
        self.assertEqual(notes["swing_stop"], "spec default won")


class ResultsRoute(unittest.TestCase):
    def test_route(self):
        from flask import Flask
        from routes.backtest import bp
        app = Flask(__name__)
        app.register_blueprint(bp, url_prefix="/api/backtest")
        tmp = tempfile.mkdtemp(prefix="horizon-bt-")
        old = bt.BT_DIR
        bt.BT_DIR = tmp
        try:
            c = app.test_client()
            self.assertEqual(c.get("/api/backtest/results").status_code, 404)
            with open(os.path.join(tmp, "results.json"), "w") as f:
                json.dump({"chosen": {"arm_window": 5}}, f)
            r = c.get("/api/backtest/results").get_json()
            self.assertEqual(r["data"]["chosen"]["arm_window"], 5)
        finally:
            bt.BT_DIR = old


if __name__ == "__main__":
    unittest.main()
