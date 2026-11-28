"""Step 7: the Pine scripts match signals.py, fees.py and the gate.

No TradingView here, so two kinds of check:
  * the input defaults and constants are read out of the .pine source and
    compared with the Python they mirror;
  * the engine lines (armed, rising, volOk, buyCond, sellCond, the edges) are
    evaluated bar by bar as Python expressions, with Pine's `x[1]` history and
    `ta.lowest`, on synthetic bars, and must give exactly signals.evaluate's
    BUY/SELL series.
"""
import math
import os
import random
import re
import unittest

import fees
import signals
from routes import market_check

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = ("horizon_signal.pine", "horizon_strategy.pine")


def _src(name):
    with open(os.path.join(ROOT, name), encoding="utf-8") as f:
        return f.read()


def _inputs(src):
    """{name: default} for every `name = input.<type>(default, ...)`."""
    out = {}
    for name, kind, raw in re.findall(r"^(\w+)\s*=\s*input\.(int|float|bool|string|time)\(([^,]+),",
                                      src, re.M):
        raw = raw.strip()
        if kind == "bool":
            out[name] = raw == "true"
        elif kind in ("int", "float"):
            out[name] = float(raw)
        else:
            out[name] = raw.strip('"')
    return out


def _line(src, name):
    """Right-hand side of the top-level assignment `name = ...` (one line)."""
    m = re.search(rf"^{name}\s*=\s*(.+?)\s*(//.*)?$", src, re.M)
    assert m, f"no `{name} =` line"
    return m.group(1)


# Pine input name -> signals.DEFAULTS key
PARAM_MAP = {
    "rsiLen": "rsi_length", "armRsi": "buy_rsi_arm", "armWindow": "arm_window",
    "sellRsi": "sell_rsi", "sellRsiHi": "sell_rsi_high",
    "stoK": "stoch_k_length", "stoSmoothK": "stoch_smooth_k", "stoD": "stoch_d_length",
    "stoBuyMax": "stoch_buy_max", "stoSellMin": "stoch_sell_min",
    "useVolFilter": "use_vol_filter", "volMaLen": "vol_ma_length",
    "volTolPct": "vol_tolerance_pct",
}


class PineDefaults(unittest.TestCase):
    def test_rule_inputs_match_signals_defaults(self):
        for name in SCRIPTS:
            ins = _inputs(_src(name))
            for pine, key in PARAM_MAP.items():
                with self.subTest(script=name, input=pine):
                    self.assertIn(pine, ins)
                    self.assertEqual(ins[pine], signals.DEFAULTS[key])

    def test_old_rules_are_gone(self):
        for name in SCRIPTS:
            src = _src(name)
            for gone in ("rsiTrendBars", "buyKind", "sellKind", "rsiInvestMax",
                         "stopLossPct", "qtyPct", "volume > volMa"):
                with self.subTest(script=name, gone=gone):
                    self.assertNotIn(gone, src)

    def test_research_and_market_inputs(self):
        for name in SCRIPTS:
            ins = _inputs(_src(name))
            with self.subTest(script=name):
                self.assertEqual(ins["valuationPrice"], 0)
                self.assertIs(ins["qualityPassed"], True)
                self.assertEqual(ins["riskMode"], "Auto")
                self.assertEqual(ins["gateMode"], "Auto")

    def test_auto_risk_uses_the_gate_thresholds(self):
        # compute_gate's default pullback thresholds: RSI 30/60, Stoch 20/80,
        # S5FI 40/70, Fear & Greed 45/55; Stoch is %D on 14/1/3.
        for name in SCRIPTS:
            src = _src(name)
            with self.subTest(script=name):
                for frag in ("score(spxRsi, 30, 60)", "score(spxD, 20, 80)",
                             "score(s5fi, 40, 70)", "score(fearGreed, 45, 55)",
                             '"SP:SPX"', '"INDEX:S5FI"', '"CBOE:VIX"',
                             "ta.sma(ta.sma(ta.stoch(close, high, low, 14), 1), 3)",
                             "vix >= 30"):
                    self.assertIn(frag, src)
                # gate scoring is the same 1/2/3 ladder
                self.assertEqual(market_check._score(30, 30, 60), 1)
                self.assertEqual(market_check._score(59, 30, 60), 2)
                self.assertEqual(market_check._score(60, 30, 60), 3)
                self.assertEqual(market_check._vix_color(30), "red")
                self.assertEqual(market_check._vix_color(29.9), "orange")

    def test_strategy_fees_are_tiered(self):
        src = _src("horizon_strategy.pine")
        consts = {k: float(v) for k, v in re.findall(r"^(TIER_\w+)\s*=\s*([\d.]+)", src, re.M)}
        self.assertEqual(consts, {
            "TIER_PER_SHARE": fees.TIERED_DEFAULT["per_share"],
            "TIER_MINIMUM": fees.TIERED_DEFAULT["minimum"],
            "TIER_MAX_PCT": fees.TIERED_DEFAULT["max_pct"],
            "TIER_FEES_PER_SHARE": fees.TIERED_DEFAULT["fees_per_share"],
        })
        self.assertIn("strategy.commission.cash_per_order", src)
        self.assertIn("commission_value        = 0.35", src)
        self.assertNotIn("commission.percent", src)
        # the per-order flat charge is Tiered on any order under 100 shares,
        # give or take the 0.0002/share regulatory part
        for sh, px in ((1.5, 100), (40, 12), (99, 3)):
            self.assertAlmostEqual(fees.tiered_commission(sh, px), 0.35, delta=0.02)

    def test_strategy_lot_table_matches_lot_pct(self):
        src = _src("horizon_strategy.pine")
        self.assertEqual(float(_line(src, "LOT_TIER_THRESHOLD")),
                         market_check.LOT_TIER_THRESHOLD)
        body = re.search(r"lotPctFor\(level, equity\) =>\n(?:.*\n){2}", src).group(0)
        tiers = {lv: (a, b) for lv, a, b in
                 re.findall(r'level == "(\w+)" \? \(small \? ([\d.]+) : ([\d.]+)\)', body)}
        tail = re.search(r":\s*\(small \? ([\d.]+) : ([\d.]+)\)\s*$", body.strip()).groups()
        tiers["MED"] = tail
        for level in ("LOW", "MED", "HIGH"):
            small, large = map(float, tiers[level])
            self.assertEqual(small, market_check.LOT_PCT_SMALL[level])
            self.assertEqual(large, market_check.LOT_PCT_LARGE[level])

    def test_strategy_position_rules(self):
        src = _src("horizon_strategy.pine")
        ins = _inputs(src)
        self.assertEqual(ins["capPct"], 5)
        self.assertIn("process_orders_on_close = true", src)
        # ADD needs Value and room; NO TRADE / failed Quality block buys
        self.assertEqual(_line(src, "doAdd"), "canBuy and held and isValue and roomOk")
        self.assertIn("qualityPassed and not noTrade", _line(src, "canBuy"))
        self.assertEqual(_line(src, "isValue"), "valuationPrice > 0 and close <= valuationPrice")
        # profit after fees, combined, vs cost including entry fees
        self.assertIn("tieredFee(strategy.position_size, close)) > posCost", _line(src, "inProfit"))
        self.assertIn("+ entryFees", _line(src, "posCost"))
        self.assertIn('strategy.close_all(comment="EXIT")', src)
        self.assertNotIn("strategy.exit(", src)       # no stop, no Value exit

    def test_signal_only_buys_candidates_on_trade_days(self):
        src = _src("horizon_signal.pine")
        self.assertEqual(_line(src, "showBuy"), "buySig and qualityPassed and not noTrade")
        self.assertEqual(_line(src, "sellLabel"), 'qualityPassed ? "SELL" : "EXIT"')


# ── the engine lines, run as Python ────────────────────────────────────────

NA = float("nan")


class Series:
    """A Pine series at the current bar: s[0] is now, s[1] the bar before."""

    def __init__(self, values, j):
        self.values, self.j = values, j

    def _at(self, n):
        i = self.j - n
        v = self.values[i] if i >= 0 else None
        return NA if v is None else v

    def __getitem__(self, n):
        return self._at(n)

    def _v(self):
        return self._at(0)

    # arithmetic / comparison on the current value
    def __lt__(self, o): return self._v() < _val(o)
    def __gt__(self, o): return self._v() > _val(o)
    def __le__(self, o): return self._v() <= _val(o)
    def __ge__(self, o): return self._v() >= _val(o)
    def __mul__(self, o): return self._v() * _val(o)
    def __rmul__(self, o): return _val(o) * self._v()
    def __bool__(self): return bool(self._v()) and not (isinstance(self._v(), float) and math.isnan(self._v()))


def _val(o):
    return o._v() if isinstance(o, Series) else o


class _TA:
    @staticmethod
    def lowest(s, n):
        vals = [s[i] for i in range(int(n))]
        vals = [v for v in vals if not math.isnan(v)]
        return min(vals) if vals else NA


def _py(expr):
    return expr.replace("ta.", "TA.")


def run_pine_engine(src, bars, p):
    ind = signals.compute_indicators(bars, p)
    names = ("armed", "rising", "falling", "volOk", "buyCond", "sellCond", "buySig", "sellSig")
    exprs = {n: compile(_py(_line(src, n)), n, "eval") for n in names}
    hist = {n: [] for n in names}
    for j, bar in enumerate(bars):
        env = {
            "TA": _TA, "volume": bar["volume"],
            "rsiVal": Series(ind["rsi"], j), "k": Series(ind["k"], j), "d": Series(ind["d"], j),
            "volMa": Series(ind["vol_ma"], j),
            "armRsi": p["buy_rsi_arm"], "armWindow": p["arm_window"],
            "useVolFilter": p["use_vol_filter"], "volTolPct": p["vol_tolerance_pct"],
            "stoBuyMax": p["stoch_buy_max"], "stoSellMin": p["stoch_sell_min"],
            "sellMin": p["sell_rsi"],
        }
        for n in names:          # in dependency order, as the script lists them
            v = _val(eval(exprs[n], {"__builtins__": {}}, env))
            hist[n].append(False if isinstance(v, float) and math.isnan(v) else bool(v))
            env[n] = Series(hist[n], j)
    return hist


def synthetic_bars(seed, n=600):
    rnd = random.Random(seed)
    bars, price = [], 100.0
    for i in range(n):
        # a random walk with a slow swing, so RSI visits both ends
        price *= 1 + rnd.gauss(0, 0.018) + 0.006 * math.sin(i / 9)
        hi = price * (1 + abs(rnd.gauss(0, 0.008)))
        lo = price * (1 - abs(rnd.gauss(0, 0.008)))
        bars.append({"date": f"d{i:04d}", "open": price, "high": hi, "low": lo,
                     "close": price, "volume": rnd.randint(600, 1400) * 1000})
    return bars


class PineEngineMatchesSignals(unittest.TestCase):
    def _check(self, script, params=None):
        src = _src(script)
        p = signals.merged_params(params)
        total_b = total_s = 0
        for seed in range(6):
            bars = synthetic_bars(seed)
            want = signals.evaluate(bars, params=p)
            got = run_pine_engine(src, bars, p)
            self.assertEqual(got["buySig"], [r["buy"] for r in want], f"{script} seed {seed} buy")
            self.assertEqual(got["sellSig"], [r["sell"] for r in want], f"{script} seed {seed} sell")
            self.assertEqual(got["armed"], [r["armed"] for r in want], f"{script} seed {seed} armed")
            total_b += sum(r["buy"] for r in want)
            total_s += sum(r["sell"] for r in want)
        self.assertGreater(total_b, 5)
        self.assertGreater(total_s, 5)

    def test_signal_script(self):
        self._check("horizon_signal.pine")

    def test_strategy_script(self):
        self._check("horizon_strategy.pine")

    def test_volume_tolerance_and_window_are_honoured(self):
        self._check("horizon_signal.pine", {"vol_tolerance_pct": 110, "arm_window": 2})
        self._check("horizon_strategy.pine", {"use_vol_filter": False, "arm_window": 8})

    def test_high_risk_sell_threshold(self):
        src = _src("horizon_signal.pine")
        self.assertEqual(_line(src, "sellMin"), 'riskLevel == "HIGH" ? sellRsiHi : sellRsi')
        p = signals.merged_params({"sell_rsi": signals.DEFAULTS["sell_rsi_high"]})
        bars = synthetic_bars(3)
        want = signals.evaluate(bars, risk="HIGH")
        got = run_pine_engine(src, bars, p)
        self.assertEqual(got["sellSig"], [r["sell"] for r in want])


if __name__ == "__main__":
    unittest.main()
