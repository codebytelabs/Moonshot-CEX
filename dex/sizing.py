"""Position sizing from potential + confidence + guardrails."""

from __future__ import annotations

from dex.config import DexConfig
from dex.models import RankedGem


def confidence(gem: RankedGem) -> float:
    """0–1 trust score from safety + structure."""
    s = gem.score
    c = gem.candidate
    base = s.safety / 100.0
    if gem.gate.passed:
        base = 0.55 * base + 0.45 * 1.0
    else:
        base *= 0.35
    if c.liquidity_usd >= 500_000:
        base += 0.08
    elif c.liquidity_usd >= 100_000:
        base += 0.04
    if c.has_twitter and c.has_telegram:
        base += 0.05
    return max(0.05, min(1.0, base))


def potential01(gem: RankedGem) -> float:
    return max(0.05, min(1.0, gem.score.potential / 100.0))


def size_usd(cfg: DexConfig, equity: float, cash: float, gem: RankedGem) -> float:
    """USD notional for a new buy — scales with confidence + potential."""
    if equity <= 0 or cash <= 0 or gem.candidate.price_usd <= 0:
        return 0.0
    conf = confidence(gem)
    pot = potential01(gem)
    # High conf + high pot → near full position_cap; low → half or less
    scale = (0.45 + 0.55 * conf) * (0.55 + 0.45 * pot)
    raw = equity * cfg.position_cap * scale
    # Alpha heat bonus for exceptional flow (still capped)
    alpha = float((gem.score.details or {}).get("alpha") or 0)
    if alpha >= 50:
        raw *= 1.15
    elif alpha >= 45:
        raw *= 1.05
    cap = equity * cfg.position_cap
    out = min(raw, cap, cash * 0.92, cfg.max_order_usd)
    if out < cfg.min_order_usd:
        return 0.0
    return round(out, 2)
