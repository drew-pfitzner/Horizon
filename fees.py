"""IBKR Tiered commission estimate.

Used wherever a fill or a hand-logged trade has no commission of its own. The
broker's stated commission always wins; this is only the fallback.

Tiered (US stocks), per order:
    commission = per_share × shares, at least `minimum`, at most `max_pct`% of
                 the trade value (the cap wins over the minimum on a tiny
                 fractional order)
    plus       = fees_per_share × shares  (exchange + regulatory, roughly)

All in the trade's currency (USD for the US book).
"""

TIERED_DEFAULT = {
    "per_share": 0.0035,
    "minimum": 0.35,
    "max_pct": 1.0,
    "fees_per_share": 0.0002,
}


def schedule():
    """The stored Tiered schedule, with any missing or bad key at its default."""
    from db import get_setting
    stored = get_setting("commission_tiered") or {}
    out = dict(TIERED_DEFAULT)
    if isinstance(stored, dict):
        for k in out:
            try:
                if stored.get(k) is not None:
                    out[k] = float(stored[k])
            except (TypeError, ValueError):
                pass
    return out


def tiered_commission(shares, price, sched=None):
    """Estimated commission for one order of `shares` at `price`."""
    s = sched or TIERED_DEFAULT
    shares = abs(float(shares or 0))
    value = shares * abs(float(price or 0))
    if shares <= 0 or value <= 0:
        return 0.0
    base = max(shares * s["per_share"], s["minimum"])
    base = min(base, value * s["max_pct"] / 100)
    return round(base + shares * s["fees_per_share"], 4)
