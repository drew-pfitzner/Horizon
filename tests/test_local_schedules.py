"""Boot catch-up only for a missed alert slot, device-local job schedules,
and the lot shown in USD.

    venv/bin/python -m unittest discover -s tests -t .

Same temp-DB setup as test_signal_delivery (HORIZON_DB_PATH via setdefault).
"""

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_TMP = tempfile.mkdtemp(prefix="horizon-test-")
os.environ.setdefault("HORIZON_DB_PATH", str(Path(_TMP) / "horizon.db"))
os.environ["HORIZON_TZ"] = "Australia/Sydney"

import db as dbmod                    # noqa: E402
import alert_job                      # noqa: E402
import alert_schedule as sched        # noqa: E402
import market_data_job                # noqa: E402
import sm_job                         # noqa: E402

ET = alert_job.ET
SYD = ZoneInfo("Australia/Sydney")


def _reset():
    path = Path(os.environ["HORIZON_DB_PATH"])
    for p in (path, Path(str(path) + "-wal"), Path(str(path) + "-shm")):
        if p.exists():
            p.unlink()
    dbmod.init_db()


class BootCatchup(unittest.TestCase):
    """Before close, offset 45: Tue 15 Dec 2026's check is 15:15 ET = 07:15 Wed Sydney."""
    SLOT = datetime(2026, 12, 15, 15, 15, tzinfo=ET)

    def setUp(self):
        _reset()
        dbmod.set_setting("alert_when", "before")
        dbmod.set_setting("alert_offset_min", 45)

    def test_prev_slot(self):
        now = datetime(2026, 12, 15, 18, 0, tzinfo=ET)
        at, kind = sched.prev_slot(now, alert_job.schedule_config(), SYD)
        self.assertEqual((at, kind), (self.SLOT, "provisional"))

    def test_first_boot_stamps_baseline(self):
        now = datetime(2026, 12, 15, 18, 0, tzinfo=ET)
        self.assertIsNone(alert_job.missed_slot(now))
        self.assertTrue(dbmod.get_setting(alert_job.LAST_RUN_KEY))

    def test_restart_after_a_run_sends_nothing(self):
        # The 2am Sydney auto-update restart, after the 07:15 check ran.
        dbmod.set_setting(alert_job.LAST_RUN_KEY, (self.SLOT + timedelta(seconds=20)).isoformat())
        two_am = datetime(2026, 12, 17, 2, 0, tzinfo=SYD).astimezone(ET)
        self.assertIsNone(alert_job.missed_slot(two_am))

    def test_box_off_through_the_slot_catches_up(self):
        dbmod.set_setting(alert_job.LAST_RUN_KEY, (self.SLOT - timedelta(days=1)).isoformat())
        later = self.SLOT + timedelta(hours=3)
        self.assertEqual(alert_job.missed_slot(later)[0], self.SLOT)


class LocalSchedules(unittest.TestCase):
    def setUp(self):
        _reset()

    def test_market_fill_at_0530_sydney(self):
        now = datetime(2026, 12, 16, 22, 0, tzinfo=SYD)
        at = market_data_job.next_run_at(now)
        self.assertEqual((at.day, at.hour, at.minute), (17, 5, 30))
        self.assertEqual(market_data_job.zone_name(), "Australia/Sydney")

    def test_old_et_stamp_reads_as_its_local_day(self):
        # 15:46 ET Tue 15 Dec = 07:46 Wed 16 Dec Sydney
        dbmod.set_setting("mc_auto_last_run", "2026-12-15T15:46:22-05:00")
        self.assertTrue(market_data_job._ran_today(datetime(2026, 12, 16, 12, 0, tzinfo=SYD)))
        self.assertFalse(market_data_job._ran_today(datetime(2026, 12, 17, 6, 0, tzinfo=SYD)))

    def test_smart_money_local_slot(self):
        info = sm_job.schedule_info()
        self.assertEqual((info["day_name"], info["time"], info["timezone"]),
                         ("Saturday", "07:00", "Australia/Sydney"))


class LotCurrency(unittest.TestCase):
    def setUp(self):
        _reset()
        dbmod.set_setting("portfolio", {"value": 10000, "currency": "AUD"})
        dbmod.set_setting("fx_rates", {"USD_AUD": {"rate": 1.5}})
        with dbmod.get_db() as db:
            db.execute("INSERT INTO market_check (date, crash_risk, position_size_level, "
                       "position_size_pct) VALUES ('2026-12-16', 'OK', 'MED', 1.5)")

    def ctx(self):
        with dbmod.get_db() as db:
            return alert_job._summary_context(db)

    def test_usd_by_default(self):
        c = self.ctx()
        self.assertEqual(c["ccy"], "USD")
        self.assertAlmostEqual(c["lot_base"], 100.0)     # A$150 / 1.5

    def test_base_when_chosen(self):
        dbmod.set_setting("lot_currency", "BASE")
        c = self.ctx()
        self.assertEqual((c["ccy"], round(c["lot_base"])), ("AUD", 150))

    def test_no_rate_falls_back_to_base(self):
        dbmod.set_setting("fx_rates", {})
        c = self.ctx()
        self.assertEqual((c["ccy"], round(c["lot_base"])), ("AUD", 150))


if __name__ == "__main__":
    unittest.main()
