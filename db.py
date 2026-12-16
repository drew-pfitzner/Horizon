import json
import sqlite3
from contextlib import contextmanager
from config import HORIZON_DB, SMART_MONEY_DB
from signals import DEFAULTS as SIGNAL_DEFAULTS


DEFAULT_SETTINGS = {
    "pullback_thresholds": {
        "rsi": {"low": 30, "mid": 60},
        "stochastic": {"low": 20, "mid": 80},
        "s5fi": {"low": 40, "mid": 70},
        "fear_greed": {"low": 45, "mid": 55},
    },
    "sec_identity": "",
    "portfolio": {"value": 0, "currency": "AUD"},
    "max_position_pct": 5.0,
    # IBKR Tiered, per order: per-share commission with a minimum, capped at a
    # % of trade value, plus exchange/regulatory fees. See fees.py.
    "commission_tiered": {"per_share": 0.0035, "minimum": 0.35,
                          "max_pct": 1.0, "fees_per_share": 0.0002},
    "fx_rates": {},
    # Alerts
    "ntfy_server": "https://ntfy.sh",
    "ntfy_topic": "",            # empty = alerts disabled until set (use a long random topic)
    "alert_enabled": False,
    # Legacy (pre step 4) raw ET slot; only read to seed alert_when. See
    # alert_job.schedule_config().
    "alert_check_time": "16:20",
    # Timing (spec §5): alert_when = before | after | auto is deliberately not
    # defaulted here, so an old provisional check time carries over.
    "alert_offset_min": 15,       # minutes from the NYSE close
    "alert_up_by": "07:00",       # device-local time; Auto goes "before" if close − offset is at/after it
    "alert_all_quiet": False,     # push "all quiet" on a scheduled run with nothing to do
    "ntfy_click_url": "",         # Tailscale address; tapping a push opens <it>/#/alerts
    # Catch-up window, in US business days: how old a signal may be and still be
    # pushed when the box comes back online after being off. 0 = only the most
    # recent completed bar. Weekends don't count, so a Friday signal is still
    # fresh on Monday.
    "alert_catchup_days": 2,
    # Signal thresholds — mirror the TradingView "Horizon Signal" inputs so alerts
    # match the chart.
    "alert_signal": dict(SIGNAL_DEFAULTS),
    # Smart money: weekly 13F refresh. day is 0=Mon … 6=Sun, time is device-local
    # (the old ET keys sm_update_day/sm_update_time are no longer read).
    "sm_auto_enabled": False,
    "sm_local_day": 5,
    "sm_local_time": "07:00",
    "sm_last_auto_run": None,
    # Last completed run of either kind (button or scheduler) — freshness, not scheduling.
    "sm_last_run": None,
    # Market Check: daily auto-fill from live sources, device-local time (the old
    # ET key mc_auto_time is no longer read).
    "mc_auto_enabled": False,
    "mc_auto_local_time": "05:30",
    # Currency the suggested lot ($ per trade) is shown in: "USD" for US
    # stocks, or "BASE" for the portfolio's own currency.
    "lot_currency": "USD",
    "mc_auto_last_run": None,
    # Caches for the live indicator feed (see market_data.py).
    "s5fi_cache": {},
    "sp500_constituents": {},
}


def init_db():
    with get_db() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS market_check (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT UNIQUE NOT NULL,
                st_louis_fed REAL,
                vix REAL,
                rsi REAL,
                stochastic REAL,
                s5fi REAL,
                fear_greed REAL,
                crash_risk TEXT,
                position_size_level TEXT,
                position_size_pct REAL,
                notes TEXT,
                updated_at TEXT
            );

            CREATE TABLE IF NOT EXISTS valuations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticker TEXT NOT NULL,
                company_name TEXT,
                valuation_date TEXT,
                current_price REAL,
                roe1 REAL, roe2 REAL, roe3 REAL, roe4 REAL, roe5 REAL,
                payout1 REAL, payout2 REAL, payout3 REAL, payout4 REAL, payout5 REAL,
                required_return REAL DEFAULT 10.0,
                total_equity_m REAL,
                shares_outstanding_m REAL,
                net_profit_margin REAL,
                smart_money_holding REAL,
                equity_per_share REAL,
                roe_avg REAL, roe_median REAL, roe_mos REAL,
                payout_avg REAL, payout_median REAL, payout_mos REAL,
                distributed_avg REAL, distributed_median REAL, distributed_mos REAL,
                reinvested_avg REAL, reinvested_median REAL, reinvested_mos REAL,
                multiplier_avg REAL, multiplier_median REAL, multiplier_mos REAL,
                valuation_avg REAL, valuation_median REAL, valuation_mos REAL,
                discount_avg_pct REAL, discount_median_pct REAL, discount_mos_pct REAL,
                assessment TEXT,
                created_at TEXT
            );

            CREATE TABLE IF NOT EXISTS researched_stocks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticker TEXT NOT NULL,
                company_name TEXT,
                date_researched TEXT,
                f_roa INTEGER DEFAULT 0,
                f_roe INTEGER DEFAULT 0,
                f_roi INTEGER DEFAULT 0,
                f_npm INTEGER DEFAULT 0,
                f_eps_5yr INTEGER DEFAULT 0,
                f_eps_1yr INTEGER DEFAULT 0,
                f_eps_next INTEGER DEFAULT 0,
                f_sales_5yr INTEGER DEFAULT 0,
                f_current_ratio INTEGER DEFAULT 0,
                f_debt_equity INTEGER DEFAULT 0,
                fundamentals_score INTEGER DEFAULT 0,
                market_cap_ok INTEGER DEFAULT 0,
                sm_holding_5pct INTEGER DEFAULT 0,
                sm_top3_increasing INTEGER DEFAULT 0,
                liquidity_ok INTEGER DEFAULT 0,
                tech_rsi_ok INTEGER DEFAULT 0,
                tech_sto_ok INTEGER DEFAULT 0,
                tech_cross_ok INTEGER DEFAULT 0,
                price_below_mos INTEGER DEFAULT 0,
                decision TEXT DEFAULT 'WRITTEN_OFF',  -- CANDIDATE | WRITTEN_OFF (labels.py)
                notes TEXT,
                latest_valuation_id INTEGER REFERENCES valuations(id),
                created_at TEXT,
                updated_at TEXT
            );

            CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticker TEXT NOT NULL,
                company_name TEXT,
                sector TEXT,
                industry TEXT,
                strategy TEXT,
                currency TEXT DEFAULT 'USD',
                entry_date TEXT,
                entry_price REAL,
                shares REAL,
                position_size_pct REAL,
                exit_date TEXT,
                exit_price REAL,
                pl_dollar REAL,
                roi_pct REAL,
                days_held INTEGER,
                win_loss TEXT DEFAULT 'HOLD',
                notes TEXT,
                created_at TEXT,
                updated_at TEXT
            );

            -- Every broker fill the CSV importer has ever seen. A `trades` row
            -- is derived from the fills that point at it, which is what makes
            -- re-importing an overlapping statement a no-op: a fill whose
            -- fill_key is already here contributes nothing. See ibkr_import.py.
            CREATE TABLE IF NOT EXISTS trade_fills (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trade_id INTEGER REFERENCES trades(id) ON DELETE CASCADE,
                fill_key TEXT NOT NULL UNIQUE,   -- broker txn id, else a fingerprint
                position_key TEXT,               -- 'TICKER|first-buy-date'
                ticker TEXT NOT NULL,
                trade_date TEXT NOT NULL,
                side TEXT NOT NULL,              -- BUY | SELL
                qty REAL NOT NULL,
                price REAL NOT NULL,
                commission REAL,
                currency TEXT,
                description TEXT,
                source TEXT,                     -- ibkr | manual | resolved
                imported_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_trade_fills_ticker ON trade_fills(ticker);
            CREATE INDEX IF NOT EXISTS idx_trade_fills_trade ON trade_fills(trade_id);

            CREATE TABLE IF NOT EXISTS trade_imports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                imported_at TEXT,
                account TEXT,
                period_start TEXT,
                period_end TEXT,
                fills_new INTEGER,
                trades_created INTEGER,
                trades_updated INTEGER,
                note TEXT
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS company_info_cache (
                ticker TEXT PRIMARY KEY,
                company_name TEXT,
                sector TEXT,
                industry TEXT,
                cik TEXT,
                source TEXT,
                fetched_at TEXT
            );

            CREATE TABLE IF NOT EXISTS alert_watch (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticker TEXT NOT NULL UNIQUE,
                bucket TEXT NOT NULL DEFAULT 'BUY',   -- BUY | HELD
                kind TEXT NOT NULL DEFAULT 'Trade',   -- Trade | Invest
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT,
                last_checked_bar TEXT                 -- watermark: latest bar evaluated (NULL = not yet armed)
            );

            CREATE TABLE IF NOT EXISTS alert_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticker TEXT NOT NULL,
                bucket TEXT,          -- BUY | HELD (list it was in when it fired)
                action TEXT,          -- BUY | ADD | SELL (what the signal wants)
                signal_dir TEXT,      -- BUY | SELL (raw engine direction; dedupe axis)
                kind TEXT,
                bar_date TEXT,        -- daily bar the signal fired on (dedupe key)
                price REAL,
                message TEXT,
                sent_at TEXT,
                transport TEXT,
                ok INTEGER,           -- 1 = pushed OK, 0 = fetch/send failure
                error TEXT
            );
        """)
        for k, v in DEFAULT_SETTINGS.items():
            db.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                (k, json.dumps(v)),
            )
        # Step 6 moved the volume tolerance default 90 → 80: a stored value
        # still at the old default follows it, once (a marker keeps a later
        # hand-set 90 from being undone on the next boot).
        if not db.execute("SELECT 1 FROM settings WHERE key = 'migrated_vol_tolerance_80'").fetchone():
            row = db.execute("SELECT value FROM settings WHERE key = 'alert_signal'").fetchone()
            try:
                sig = json.loads(row[0]) if row else None
            except (TypeError, ValueError):
                sig = None
            if isinstance(sig, dict) and sig.get("vol_tolerance_pct") == 90:
                sig["vol_tolerance_pct"] = 80
                db.execute("UPDATE settings SET value = ? WHERE key = 'alert_signal'",
                           (json.dumps(sig),))
            db.execute("INSERT INTO settings (key, value) VALUES ('migrated_vol_tolerance_80', 'true')")
        # Replaced by commission_tiered (IBKR Tiered, fees.py).
        db.execute("DELETE FROM settings WHERE key = 'commission_pct'")
        _add_column_if_missing(db, "alert_watch", "last_checked_bar", "TEXT")
        # 1 = pushed off today's still-open bar by a pre-close check slot.
        _add_column_if_missing(db, "alert_log", "provisional", "INTEGER DEFAULT 0")
        # A provisional push once its bar has closed: 'held', 'faded' (the
        # did-not-hold notice went out) or 'expired'. NULL = not settled yet.
        _add_column_if_missing(db, "alert_log", "followup", "TEXT")

        # Commission. NULL means "estimate it (IBKR Tiered, fees.py)"; a stored number
        # (including 0) is an explicit override.
        _add_column_if_missing(db, "trades", "exit_fee", "REAL")
        if _add_column_if_missing(db, "trades", "entry_fee", "REAL"):
            # Trades logged before this column existed carry an entry_price taken
            # from IBKR's average cost, which already has the buy commission baked
            # in — deriving a fee for them would charge it twice. Only the exit
            # side (left NULL → auto) was genuinely missing.
            db.execute("UPDATE trades SET entry_fee = 0")

        # Which imported position a row belongs to. NULL = logged by hand; the
        # importer adopts such a row rather than duplicating it.
        _add_column_if_missing(db, "trades", "import_key", "TEXT")

        # Spec §8: rows written by a job (Terry import, weekly Prefill) whose
        # label is new or changed wait for Confirm (confirmed = 0) and are
        # ignored by the Buy list and the decision layer until then. Every
        # existing and hand-saved row counts as confirmed.
        _add_column_if_missing(db, "researched_stocks", "confirmed", "INTEGER DEFAULT 1")
        _add_column_if_missing(db, "researched_stocks", "terry_status", "TEXT")
        _add_column_if_missing(db, "researched_stocks", "terry_as_of", "TEXT")
        _add_column_if_missing(db, "researched_stocks", "prefilled_at", "TEXT")

        # Spec §1: the Research decision is the Quality label. The old words map
        # across (TRADE/INVEST → Candidate, NO_ACTION → Written off), so the Buy
        # list is the same the moment after the migration as the moment before.
        db.execute("UPDATE researched_stocks SET decision = 'CANDIDATE' "
                   "WHERE UPPER(decision) IN ('TRADE', 'INVEST')")
        db.execute("UPDATE researched_stocks SET decision = 'WRITTEN_OFF' "
                   "WHERE decision IS NULL OR UPPER(decision) NOT IN ('CANDIDATE', 'WRITTEN_OFF')")


def _add_column_if_missing(db, table, column, coltype):
    """Idempotent ALTER for schema additions on already-created tables.
    Returns True if the column was actually added."""
    cols = {r["name"] for r in db.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {coltype}")
        return True
    return False


@contextmanager
def get_db():
    conn = sqlite3.connect(str(HORIZON_DB))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@contextmanager
def get_sm_db():
    conn = sqlite3.connect(f"file:{SMART_MONEY_DB}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def get_setting(key, default=None):
    with get_db() as db:
        row = db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    if not row:
        return default
    try:
        return json.loads(row["value"])
    except (TypeError, ValueError):
        return default


def set_setting(key, value):
    with get_db() as db:
        db.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(value)),
        )
