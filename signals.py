"""Signal engine — the spec §3/§4 rules, on the TradingView indicators.

Given daily OHLCV bars (oldest-first, from prices.fetch_history) it reproduces
Wilder RSI, Stochastic %K/%D and the volume MA exactly as TradingView's Data
Window shows them. Indicators are computed over the *whole* series (long
warmup) so Wilder smoothing converges; evaluate only fires on recent bars.

One rule for every stock (no Trade/Invest split):

BUY, on the same daily close, all of:
  1. Armed: RSI closed below `buy_rsi_arm` (35) on at least one of the last
     `arm_window` (5) bars, today included.
  2. RSI rising: today's RSI is above yesterday's. Exactly one bar, no setting.
  3. Stochastic %D below `stoch_buy_max` (20) and %K above %D.
  4. Volume at least `vol_tolerance_pct` (90%) of its `vol_ma_length` MA.

SELL, all of:
  * RSI above `sell_rsi` (60), or `sell_rsi_high` (55) when market risk is
    HIGH, and RSI below yesterday's
  * %D above `stoch_sell_min` (80) and %K below %D

What a signal *does* (BUY / ADD / SELL / EXIT / nothing) depends on the
position, the Value/Swing label and Quality — that is alert_job's decision
layer, not this module.

Edge-trigger: a signal fires only on the first bar its condition goes true
(cond and not cond[-1]), exactly like the Pine `buyCond and not buyCond[1]`.
"""

# Spec §3/§4 defaults, set by the backtest (§7, `backtest.py`, 2026-11-28):
# armed window 5 stays; volume tolerance 80% (was 90%). On one continuous
# 2016 → Nov 2026 run 80% scored best (9.7%/yr, 38% max drawdown, vs 8.7% / 42.5%
# at 90%), with 75/85% close behind. The user chose this over an invested cap
# or a time limit, to stay close to Terry's plan.
#
# §4's two backtest choices, now hard-coded (nothing to configure):
#   (a) Value exit: none. Value stocks use the same SELL rule (RSI > 60);
#       the RSI-70-then-back-below exit did not earn its place.
#   (b) Swing emergency stop: none. 15% and 25% both scored lower.
VALUE_EXIT_RSI = None
SWING_STOP_PCT = None

DEFAULTS = {
    "rsi_length": 14,
    "buy_rsi_arm": 35,         # BUY: RSI must have closed below this ...
    "arm_window": 5,           # ... on one of the last N bars (today included)
    "sell_rsi": 60,            # SELL: RSI min
    "sell_rsi_high": 55,       # SELL: RSI min when market risk is HIGH
    "stoch_k_length": 14,
    "stoch_smooth_k": 1,
    "stoch_d_length": 3,
    "stoch_buy_max": 20,       # BUY: Stoch %D max
    "stoch_sell_min": 80,      # SELL: Stoch %D min
    "use_vol_filter": True,    # BUY: require volume >= tolerance × MA
    "vol_ma_length": 10,
    "vol_tolerance_pct": 80,   # BUY: volume at least this % of its MA
}

# Value bounds, used by the API to validate user input.
PARAM_BOUNDS = {
    "rsi_length": (2, 50), "buy_rsi_arm": (1, 99), "arm_window": (1, 20),
    "sell_rsi": (1, 99), "sell_rsi_high": (1, 99),
    "stoch_k_length": (1, 50), "stoch_smooth_k": (1, 10), "stoch_d_length": (1, 10),
    "stoch_buy_max": (1, 99), "stoch_sell_min": (1, 99), "vol_ma_length": (1, 50),
    "vol_tolerance_pct": (10, 200),
}


def merged_params(params=None):
    """Fill missing keys from DEFAULTS; ignore unknown keys."""
    out = dict(DEFAULTS)
    if params:
        for k in DEFAULTS:
            if k in params and params[k] is not None:
                out[k] = params[k]
    return out


def _sma(vals, length):
    """Simple moving average aligned to vals; None until the window fills or on
    any None inside the window."""
    out = [None] * len(vals)
    for i in range(len(vals)):
        if i + 1 < length:
            continue
        window = vals[i - length + 1: i + 1]
        if any(v is None for v in window):
            continue
        out[i] = sum(window) / length
    return out


def _wilder_rsi(closes, length):
    """Wilder's RSI (matches Pine ta.rsi), aligned to closes; None during warmup."""
    n = len(closes)
    out = [None] * n
    if n <= length:
        return out
    gains, losses = [], []
    for i in range(1, n):
        ch = closes[i] - closes[i - 1]
        gains.append(max(ch, 0.0))
        losses.append(max(-ch, 0.0))
    # Seed averages with the SMA of the first `length` changes (deltas 0..len-1,
    # i.e. bars 1..len); first RSI value lands on bar index `length`.
    avg_gain = sum(gains[:length]) / length
    avg_loss = sum(losses[:length]) / length
    out[length] = 100.0 if avg_loss == 0 else 100.0 - 100.0 / (1 + avg_gain / avg_loss)
    for i in range(length + 1, n):
        g, l = gains[i - 1], losses[i - 1]
        avg_gain = (avg_gain * (length - 1) + g) / length
        avg_loss = (avg_loss * (length - 1) + l) / length
        out[i] = 100.0 if avg_loss == 0 else 100.0 - 100.0 / (1 + avg_gain / avg_loss)
    return out


def _stoch_k_raw(highs, lows, closes, length):
    """Raw %K = 100*(close-LL)/(HH-LL) over the window (Pine ta.stoch)."""
    n = len(closes)
    out = [None] * n
    for i in range(n):
        if i + 1 < length:
            continue
        hh = max(highs[i - length + 1: i + 1])
        ll = min(lows[i - length + 1: i + 1])
        rng = hh - ll
        out[i] = 0.0 if rng == 0 else 100.0 * (closes[i] - ll) / rng
    return out


def compute_indicators(bars, params=None):
    """Return {rsi, k, d, vol_ma} arrays aligned to bars (None during warmup)."""
    p = merged_params(params)
    closes = [b["close"] for b in bars]
    highs = [b["high"] for b in bars]
    lows = [b["low"] for b in bars]
    vols = [b["volume"] for b in bars]
    rsi = _wilder_rsi(closes, p["rsi_length"])
    k_raw = _stoch_k_raw(highs, lows, closes, p["stoch_k_length"])
    k = _sma(k_raw, p["stoch_smooth_k"])
    d = _sma(k, p["stoch_d_length"])
    vol_ma = _sma(vols, p["vol_ma_length"])
    return {"rsi": rsi, "k": k, "d": d, "vol_ma": vol_ma}


def _risk_at(risk, day):
    """Market risk level for a bar: `risk` is None, a level string applied to
    every bar, or a {date: level} map (the backtest's per-day gate)."""
    if isinstance(risk, dict):
        return risk.get(day)
    return risk


def evaluate(bars, kind=None, params=None, risk=None):
    """Per-bar signal series aligned to bars. Each element:
        {date, close, rsi, k, d, armed, buy, sell}
    where buy/sell are edge-triggered booleans. `risk` ("LOW"/"MED"/"HIGH", or
    a {date: level} map) picks the sell RSI threshold. `kind` is accepted for
    old callers and ignored: there is one rule for every stock.
    """
    p = merged_params(params)
    ind = compute_indicators(bars, p)
    rsi, k, d, vol_ma = ind["rsi"], ind["k"], ind["d"], ind["vol_ma"]
    arm_max, window = p["buy_rsi_arm"], max(1, int(p["arm_window"]))
    use_vol = p["use_vol_filter"]
    vol_tol = p["vol_tolerance_pct"] / 100.0
    sto_buy_max = p["stoch_buy_max"]
    sto_sell_min = p["stoch_sell_min"]

    armed = [False] * len(bars)
    buy_cond = [False] * len(bars)
    sell_cond = [False] * len(bars)
    for j, bar in enumerate(bars):
        armed[j] = any(r is not None and r < arm_max
                       for r in rsi[max(0, j - window + 1): j + 1])
        if j == 0 or rsi[j] is None or rsi[j - 1] is None or k[j] is None or d[j] is None:
            continue
        rising, falling = rsi[j] > rsi[j - 1], rsi[j] < rsi[j - 1]
        vol_ok = (not use_vol) or (vol_ma[j] is not None
                                   and bar["volume"] >= vol_ma[j] * vol_tol)
        buy_cond[j] = (armed[j] and rising
                       and d[j] < sto_buy_max and k[j] > d[j] and vol_ok)
        sell_min = p["sell_rsi_high"] if _risk_at(risk, bar["date"]) == "HIGH" else p["sell_rsi"]
        sell_cond[j] = (rsi[j] > sell_min and falling
                        and d[j] > sto_sell_min and k[j] < d[j])

    out = []
    for j, bar in enumerate(bars):
        buy_sig = buy_cond[j] and not (j > 0 and buy_cond[j - 1])
        sell_sig = sell_cond[j] and not (j > 0 and sell_cond[j - 1])
        out.append({
            "date": bar["date"], "close": bar["close"],
            "rsi": rsi[j], "k": k[j], "d": d[j], "armed": armed[j],
            "buy": buy_sig, "sell": sell_sig,
        })
    return out
