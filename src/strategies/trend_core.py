"""
Trend core sleeve signal — lookback return sign → long | cash.

Path-forward strategy 1: weekly spot long-or-cash on liquid majors.
No leverage, no shorts, no stops. Tiny by design.
"""
from __future__ import annotations

from typing import Literal, Sequence

Signal = Literal["long", "cash"]


def lookback_return(closes: Sequence[float], lookback_days: int = 50) -> float:
    """Simple close-to-close return over lookback bars (1 bar ≈ 1 day if daily)."""
    if lookback_days < 1:
        raise ValueError("lookback_days must be >= 1")
    if len(closes) < lookback_days + 1:
        return 0.0
    start = float(closes[-(lookback_days + 1)])
    end = float(closes[-1])
    if start <= 0:
        return 0.0
    return (end - start) / start


def signal(
    symbol: str,
    asof: int | None = None,
    lookback_days: int = 50,
    closes: Sequence[float] | None = None,
) -> Signal:
    """
    Return "long" if lookback return > 0 else "cash".

    `closes` must be provided by caller (warehouse / exchange). `asof` is
    reserved for callers that slice history; ignored when closes already sliced.
    """
    _ = (symbol, asof)  # API surface for portfolio sleeve
    if closes is None:
        return "cash"
    ret = lookback_return(closes, lookback_days=lookback_days)
    return "long" if ret > 0 else "cash"
