"""Analyst-style actions: StrongBuy / Buy / Hold / Sell / StrongSell."""

from __future__ import annotations

from enum import Enum

from yolo.models import RankedAsset


class Action(str, Enum):
    STRONG_BUY = "StrongBuy"
    BUY = "Buy"
    HOLD = "Hold"
    SELL = "Sell"
    STRONG_SELL = "StrongSell"


def rate_holding(
    *,
    composite: float,
    gate_passed: bool,
    threshold: float,
    pnl_pct: float | None,
    target_weight: float,
    current_weight: float,
    cut_loss_pct: float,
    is_held: bool,
    gem_rank: float | None = None,
    potential: float | None = None,
    rocket_mode: bool = False,
) -> tuple[Action, str]:
    """Return (action, reason) for a name relative to portfolio state."""
    if not gate_passed:
        return Action.STRONG_SELL, "gate_fail"

    if pnl_pct is not None and pnl_pct <= cut_loss_pct:
        return Action.STRONG_SELL, f"cut_loss_{pnl_pct:.1f}%"

    decay = threshold - 10
    hard_decay = threshold - 20
    # Rocket entries lean on gem_rank / potential; exits still respect composite decay
    entry_score = float(gem_rank if (rocket_mode and gem_rank is not None) else composite)
    pot = float(potential if potential is not None else composite)

    if is_held:
        if composite < hard_decay:
            return Action.STRONG_SELL, f"score_collapse_{composite:.0f}"
        if composite < decay:
            return Action.SELL, f"score_decay_{composite:.0f}"
        if target_weight >= 0 and current_weight - target_weight > 0.08:
            return Action.SELL, "overweight_trim"
        if entry_score >= threshold + 15 or pot >= threshold + 18:
            return Action.HOLD, "high_conviction_hold"
        return Action.HOLD, "within_band"

    # Not held — moonshot entries
    if rocket_mode and pot >= threshold + 12 and entry_score >= threshold + 8:
        return Action.STRONG_BUY, f"rocket_{pot:.0f}"
    if entry_score >= threshold + 18:
        return Action.STRONG_BUY, f"elite_{entry_score:.0f}"
    if entry_score >= threshold or (rocket_mode and pot >= threshold and entry_score >= threshold - 5):
        return Action.BUY, f"qualify_{entry_score:.0f}"
    return Action.HOLD, "below_entry"


def rate_ranked(asset: RankedAsset, threshold: float, rocket_mode: bool = False) -> tuple[Action, str]:
    """Universe-only rating (no position context)."""
    return rate_holding(
        composite=asset.score.composite,
        gate_passed=asset.gate.passed,
        threshold=threshold,
        pnl_pct=None,
        target_weight=0.0,
        current_weight=0.0,
        cut_loss_pct=-100.0,
        is_held=False,
        gem_rank=asset.score.gem_rank,
        potential=asset.score.potential,
        rocket_mode=rocket_mode,
    )
