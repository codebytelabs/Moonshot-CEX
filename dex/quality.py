"""Quality gates — kill illiquid / stale / wash / non-trending junk."""

from __future__ import annotations

from dex.config import DexConfig
from dex.models import DexCandidate


def vol_mcap_pct(c: DexCandidate) -> float:
    if c.market_cap <= 0:
        return 0.0
    return 100.0 * c.volume_24h / c.market_cap


def vol_consistency(c: DexCandidate) -> float:
    """h6 should carry a meaningful share of h24 (not one spike then dead)."""
    if c.volume_24h <= 0:
        return 0.0
    return c.volume_h6 / c.volume_24h


def passes_quality(c: DexCandidate, cfg: DexConfig) -> tuple[bool, list[str]]:
    """Stricter than structural filters — trending + healthy flow."""
    reasons: list[str] = []
    turn = vol_mcap_pct(c)
    if turn < cfg.min_vol_mcap_pct:
        reasons.append(f"illiquid_turn_{turn:.2f}%")
    # Volume consistency: need some activity in last 6h
    if c.volume_24h >= 80_000 and vol_consistency(c) < cfg.min_vol_h6_share:
        reasons.append("vol_frontloaded_or_dead")
    # Momentum: require h6 trending up (core signal)
    if c.price_change_h6 < cfg.min_price_change_h6:
        reasons.append("not_trending_h6")
    if c.price_change_h24 < cfg.min_price_change_h24:
        reasons.append("flat_h24")
    # Late chase: already ripped H24 — mean-revert bait
    max_h24 = float(getattr(cfg, "max_entry_h24", 80.0) or 80.0)
    if c.price_change_h24 > max_h24:
        reasons.append(f"extended_h24_{c.price_change_h24:.0f}")
    if c.price_change_h24 < -25 and c.price_change_h6 < 0:
        reasons.append("dumping")
    # Age: prefer young rockets; reject ancient + sleepy
    if c.age_days > cfg.max_age_days and turn < cfg.min_vol_mcap_pct * 2:
        reasons.append(f"stale_{c.age_days:.0f}d")
    # Paid boost alone is not a trend
    if c.source in ("boost_top", "boost_latest") and turn < cfg.min_vol_mcap_pct * 1.5:
        reasons.append("boost_only_weak_flow")
    if c.source in ("boost_top", "boost_latest") and c.price_change_h6 < 3:
        reasons.append("boost_not_ripping")
    # Liq vs vol wash detector
    if c.liquidity_usd > 0 and c.volume_24h / c.liquidity_usd > 25:
        reasons.append("sus_vol_vs_liq")
    return (len(reasons) == 0, reasons)


def quality_notes(c: DexCandidate) -> dict:
    return {
        "vol_mcap_pct": round(vol_mcap_pct(c), 2),
        "vol_h6_share": round(vol_consistency(c), 3),
        "turnover_liq": round(c.volume_24h / c.liquidity_usd, 2) if c.liquidity_usd else 0,
    }
