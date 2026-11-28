"""Research labels (spec §1).

Quality — the Research decision, set automatically by Prefill (you can still
override it on the Research form):
  CANDIDATE    at least 7 of the 10 fundamentals and no veto (negative equity,
               median ROE above 50%, financial-sector SIC skip)
  WRITTEN_OFF  fails Quality

Price — worked out daily from the price alone, never stored:
  Value  price at or below the stored margin-of-safety valuation
  Swing  price above it (or no valuation on file: no adds without one)

The pre-spec decisions read as labels: TRADE / INVEST → Candidate, NO_ACTION
→ Written off (init_db rewrites stored rows; is_candidate() still accepts the
old words so nothing that slips past the migration drops off the Buy list).
"""

CANDIDATE = "CANDIDATE"
WRITTEN_OFF = "WRITTEN_OFF"
QUALITY_MIN = 7

FUND_FIELDS = (
    "f_roa", "f_roe", "f_roi", "f_npm", "f_eps_5yr", "f_eps_1yr", "f_eps_next",
    "f_sales_5yr", "f_current_ratio", "f_debt_equity",
)

_LEGACY = {"TRADE": CANDIDATE, "INVEST": CANDIDATE, "NO_ACTION": WRITTEN_OFF}


def quality_label(score, veto=False, financial=False):
    """CANDIDATE when score >= 7 of 10 and nothing vetoes it."""
    try:
        score = int(score or 0)
    except (TypeError, ValueError):
        score = 0
    if veto or financial or score < QUALITY_MIN:
        return WRITTEN_OFF
    return CANDIDATE


def fundamentals_score(flags):
    return sum(1 for f in FUND_FIELDS if (flags or {}).get(f))


def normalise(decision):
    """Any stored or submitted decision as CANDIDATE / WRITTEN_OFF."""
    d = (decision or "").strip().upper()
    if d in (CANDIDATE, WRITTEN_OFF):
        return d
    return _LEGACY.get(d, WRITTEN_OFF)


def is_candidate(decision):
    return normalise(decision) == CANDIDATE


def price_label(price, mos):
    """'Value' / 'Swing', or None when there's no valuation to compare with."""
    try:
        mos = float(mos) if mos is not None else None
        price = float(price) if price is not None else None
    except (TypeError, ValueError):
        return None
    if not mos or mos <= 0 or price is None:
        return None
    return "Value" if price <= mos else "Swing"
