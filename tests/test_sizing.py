"""Step 1 (Sizing): account-size lot tier, Tiered commission, live NAV.

    venv/bin/python -m unittest discover -s tests -t .
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

if "HORIZON_DB_PATH" not in os.environ:
    os.environ["HORIZON_DB_PATH"] = str(Path(tempfile.mkdtemp(prefix="horizon-test-")) / "horizon.db")

import db as dbmod                         # noqa: E402
import fees                                # noqa: E402
import ibkr_import as imp                  # noqa: E402
from app import create_app                 # noqa: E402
from routes import market_check as mc      # noqa: E402
from routes import trades as tr            # noqa: E402


def _fresh_db():
    path = Path(os.environ["HORIZON_DB_PATH"])
    for p in (path, Path(str(path) + "-wal"), Path(str(path) + "-shm")):
        if p.exists():
            p.unlink()
    dbmod.init_db()


# A connector paste with the new Account Summary section.
CONNECTOR = (
    "Trades,Header,trade_id,trade_time,symbol,company_name,sec_type,side,size,price,commission,currency\n"
    "Trades,Data,00012968.6aa80517.01.01,2026-09-14T13:30:15Z,DECK,\"DECKERS OUTDOOR CORP\",STK,BUY,0.8276,80.585,0.66692394,USD\n"
    "Open Positions,Header,symbol,asset_class,position,average_price\n"
    "Open Positions,Data,DECK,STK,0.8276,80.585\n"
    "Working Orders,Header,order_time,symbol,side,quantity,amount,limit_price,status\n"
    "Account Summary,Header,net_liquidation,currency\n"
    "Account Summary,Data,10895.36,AUD\n"
)


class LotTierTest(unittest.TestCase):
    def setUp(self):
        _fresh_db()

    def test_small_account_column(self):
        self.assertEqual([mc.lot_pct(l, 10895.36) for l in ("LOW", "MED", "HIGH")],
                         [2.0, 1.5, 1.0])

    def test_large_account_column_from_20k(self):
        self.assertEqual([mc.lot_pct(l, 20000) for l in ("LOW", "MED", "HIGH")],
                         [1.0, 0.75, 0.5])
        self.assertEqual(mc.lot_pct("MED", 19999.99), 1.5)

    def test_compute_gate_reads_the_stored_portfolio(self):
        # RSI 50 / STO 50 / S5FI 50 / F&G 50 → MED.
        dbmod.set_setting("portfolio", {"value": 10895.36, "currency": "AUD"})
        self.assertEqual(mc.compute_gate(-1.5, 15, 50, 50, 50, 50), ("OK", "MED", 1.5))
        dbmod.set_setting("portfolio", {"value": 25000, "currency": "AUD"})
        self.assertEqual(mc.compute_gate(-1.5, 15, 50, 50, 50, 50), ("OK", "MED", 0.75))

    def test_unset_portfolio_sizes_as_small(self):
        dbmod.set_setting("portfolio", {"value": 0, "currency": "AUD"})
        self.assertEqual(mc.compute_gate(-1.5, 15, 20, 10, 30, 30)[1:], ("LOW", 2.0))


class TieredCommissionTest(unittest.TestCase):
    def test_minimum_applies_to_a_small_order(self):
        # 10 sh × $50 = $500: 0.035 → min 0.35, under the $5 cap; + 0.002 fees.
        self.assertAlmostEqual(fees.tiered_commission(10, 50), 0.352, places=4)

    def test_per_share_above_the_minimum(self):
        # 200 sh × $50: 0.70 commission + 0.04 fees.
        self.assertAlmostEqual(fees.tiered_commission(200, 50), 0.74, places=4)

    def test_cap_beats_the_minimum_on_a_tiny_fractional_order(self):
        # 0.1 sh × $100 = $10: min 0.35 capped at 1% = 0.10; + 0.00002 fees.
        self.assertAlmostEqual(fees.tiered_commission(0.1, 100), 0.1, places=4)

    def test_cap_on_a_large_cheap_order(self):
        # 10,000 sh × $1 = $10k: 35.00 capped at 100.00 → 35 + 2 fees.
        self.assertAlmostEqual(fees.tiered_commission(10000, 1), 37.0, places=4)

    def test_nothing_traded_costs_nothing(self):
        self.assertEqual(fees.tiered_commission(0, 50), 0.0)
        self.assertEqual(fees.tiered_commission(10, 0), 0.0)

    def test_a_typical_lot_is_far_below_the_old_one_percent(self):
        # A$10,895 × 1.5% ≈ US$107 lot of a $100 stock: 1.07 sh.
        fee = fees.tiered_commission(1.07, 100)
        self.assertAlmostEqual(fee, 0.3502, places=4)
        self.assertLess(fee, 1.07 * 100 * 0.01)


class FeeFallbackTest(unittest.TestCase):
    def setUp(self):
        _fresh_db()

    def test_trade_without_a_stated_fee_uses_tiered(self):
        self.assertAlmostEqual(tr._fee(50, 10, None), 0.352, places=4)

    def test_stated_fee_still_wins(self):
        self.assertEqual(tr._fee(50, 10, 0), 0.0)
        self.assertEqual(tr._fee(50, 10, 1.23), 1.23)

    def test_pl_nets_tiered_on_both_sides(self):
        pl, roi, _days, result = tr._compute_pl(50, 10, 55, "2026-01-02", "2026-01-09")
        self.assertAlmostEqual(pl, round(50 - 0.352 - 0.352, 2), places=2)
        self.assertEqual(result, "WIN")

    def test_schedule_is_editable(self):
        client = create_app().test_client()
        r = client.put("/api/settings/commission", json={**fees.TIERED_DEFAULT, "minimum": 1.0})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertEqual(client.get("/api/settings/commission").get_json()["data"]["minimum"], 1.0)
        self.assertAlmostEqual(tr._fee(50, 10, None), 1.002, places=4)

    def test_importer_fill_without_commission_uses_tiered(self):
        fills = [{"qty": 10, "price": 50, "commission": None},
                 {"qty": 1, "price": 50, "commission": 0.5}]
        self.assertAlmostEqual(imp._sum_commission(fills), 0.852, places=4)

    def test_old_commission_pct_setting_is_gone(self):
        self.assertIsNone(dbmod.get_setting("commission_pct"))


class AccountSummaryTest(unittest.TestCase):
    def setUp(self):
        _fresh_db()
        self.client = create_app().test_client()

    def test_connector_paste_carries_net_liquidation(self):
        p = imp.parse_csv(CONNECTOR)["portfolio"]
        self.assertEqual((p["value"], p["currency"]), (10895.36, "AUD"))

    def test_apply_writes_it_to_the_portfolio_setting(self):
        r = self.client.post("/api/trades/import/apply",
                             json={"csv": CONNECTOR, "resolutions": {}, "update_portfolio": True})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertEqual(dbmod.get_setting("portfolio")["value"], 10895.36)

    def test_paste_without_summary_has_no_portfolio(self):
        no_summary = CONNECTOR.split("Account Summary")[0]
        self.assertIsNone(imp.parse_csv(no_summary)["portfolio"])


if __name__ == "__main__":
    unittest.main()
