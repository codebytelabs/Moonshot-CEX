"""
Risk-off dial — maps regime → cash fraction for later capital allocator use.

Path-forward strategy 3 demote: intraday stack is timing / risk-off only;
it does NOT allocate capital. This stub is the future hook.
"""
from __future__ import annotations

# cash dial: 1.0 = 100% cash, 0.33 = keep ~67% risk-on
REGIME_CASH_DIAL = {
    "bull": 0.0,
    "sideways": 0.33,
    "choppy": 0.66,
    "bear": 1.0,
    "unknown": 1.0,
}


def cash_dial(regime: str) -> float:
    """Return fraction of sleeve equity that should sit in cash."""
    return float(REGIME_CASH_DIAL.get(str(regime).lower(), 1.0))
