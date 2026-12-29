"""Diversified basket — rocket mode prioritizes high-ceiling Spot moonshots."""

from __future__ import annotations

from yolo.config import YoloConfig
from yolo.models import Basket, BasketSlot, RankedAsset


CORE_IDS = {"bitcoin", "ethereum"}


def _is_spot_tradeable(r: RankedAsset) -> bool:
    """True only for names the Spot API can fill — Alpha stays research-only."""
    c = r.candidate
    if c.source == "binance_alpha" or c.extra.get("venue") == "alpha":
        if c.extra.get("alpha_only") or not c.extra.get("spot_executable", False):
            return False
    if c.extra.get("alpha_only"):
        return False
    return True


def _is_moonshot(r: RankedAsset, cfg: YoloConfig) -> bool:
    """High potential + momentum + enough volume to exit (Binance Spot liquidity proxy)."""
    if not cfg.rocket_mode:
        return True
    c = r.candidate
    if c.coin_id in CORE_IDS:
        return True
    s = r.score
    # Soften rocket floors slightly for Spot meme seeds (still need real volume)
    if cfg.rocket_mode:
        # Mid-cap Spot memes often land 55–70 pot — don't require Alpha-tier 90s
        if s.potential < max(52.0, cfg.rocket_min_potential - 6):
            return False
        if s.momentum < max(48.0, cfg.rocket_min_momentum - 4):
            return False
    else:
        if s.potential < cfg.rocket_min_potential:
            return False
        if s.momentum < cfg.rocket_min_momentum:
            return False
    if float(c.volume_24h or 0) < cfg.rocket_min_volume and float(c.market_cap or 0) < 5e9:
        return False
    # Quality floor — buzz alone is not enough
    if s.quality < cfg.composite_threshold - 12:
        return False
    return True


def build_basket(ranked: list[RankedAsset], cfg: YoloConfig) -> Basket:
    passed = [
        r
        for r in ranked
        if r.gate.passed
        and r.score.composite >= cfg.composite_threshold
        and r.score.quality >= cfg.composite_threshold - 10
        and _is_moonshot(r, cfg)
    ]
    # Alpha scored for Research Desk only — never in trade basket
    notes: list[str] = []
    before = len(passed)
    passed = [r for r in passed if _is_spot_tradeable(r)]
    if before != len(passed):
        notes.append(f"alpha_research_only {before}->{len(passed)}")

    passed.sort(key=lambda r: -r.score.gem_rank)

    if cfg.rocket_mode:
        notes.append("rocket_mode=spot_moonshots")

    slots: list[BasketSlot] = []
    category_weight: dict[str, float] = {}
    used: set[str] = set()

    # Tiny BTC/ETH ballast only (rocket mode) — or legacy heavy anchors when off
    for rid in CORE_IDS:
        hit = next((r for r in ranked if r.candidate.coin_id == rid and r.gate.passed), None)
        if not hit or hit.candidate.coin_id in used:
            continue
        hit.candidate.category = "layer-1"
        if cfg.rocket_mode:
            w = cfg.rocket_btc_eth_ballast  # e.g. 5% each
        else:
            w = 0.22 if rid == "bitcoin" else 0.18
        slots.append(_slot(hit, "core", w, cfg.equity_usd))
        used.add(rid)
        category_weight["layer-1"] = category_weight.get("layer-1", 0) + w

    core_budget = cfg.core_pct - sum(s.weight_pct for s in slots if s.tier == "core")
    growth_budget = cfg.growth_pct
    explor_budget = cfg.exploratory_pct

    for r in passed:
        if r.candidate.coin_id in used:
            continue
        mcap = r.candidate.market_cap
        # Rocket: large-caps are not 10x — skip anything above ~$1.5B (UNI/AAVE/LINK class)
        if cfg.rocket_mode and mcap >= 1_500_000_000:
            notes.append(f"skip {r.candidate.symbol}: large_cap_not_moonshot")
            continue
        if mcap >= 5_000_000_000:
            if cfg.rocket_mode or core_budget <= 0.02:
                notes.append(f"skip {r.candidate.symbol}: mega_cap_not_moonshot")
                continue
            tier, cap, budget_ref = "core", 0.10, "core"
        elif mcap >= 100_000_000:
            tier, cap, budget_ref = "growth", cfg.position_cap_non_core, "growth"
        else:
            tier, cap, budget_ref = "exploratory", cfg.exploratory_cap, "exploratory"

        budget = {"core": core_budget, "growth": growth_budget, "exploratory": explor_budget}[budget_ref]
        if budget <= 0.005:
            continue

        cat = r.candidate.category or "unknown"
        cat_key = cat if cat != "unknown" else f"unknown:{r.candidate.coin_id}"
        cat_left = cfg.category_cap - category_weight.get(cat_key, 0.0)
        if cat_left <= 0.005:
            notes.append(f"skip {r.candidate.symbol}: category_cap {cat}")
            continue

        # Size on gem_rank (ceiling) more than blended book score
        rank = r.score.gem_rank if cfg.rocket_mode else r.score.composite
        score_frac = min(1.0, max(0.25, (rank - cfg.composite_threshold) / 35.0))
        w = min(cap, cat_left, budget * 0.50 * score_frac + 0.025)
        w = round(w, 4)
        if w < 0.01:
            continue

        slots.append(_slot(r, tier, w, cfg.equity_usd))
        used.add(r.candidate.coin_id)
        category_weight[cat_key] = category_weight.get(cat_key, 0) + w
        if budget_ref == "core":
            core_budget -= w
        elif budget_ref == "growth":
            growth_budget -= w
        else:
            explor_budget -= w

        if len(slots) >= 14:
            break

    total = sum(s.weight_pct for s in slots)
    if total > 1.0 and total > 0:
        for s in slots:
            s.weight_pct = round(s.weight_pct / total, 4)
            s.notional_usd = round(cfg.equity_usd * s.weight_pct, 2)
        notes.append("normalized_weights_to_100pct")

    cash = max(0.0, 1.0 - sum(s.weight_pct for s in slots))
    if cash > 0.01:
        notes.append(f"cash_buffer={cash:.2%}")

    return Basket(equity_usd=cfg.equity_usd, slots=slots, notes=notes)


def _slot(r: RankedAsset, tier: str, weight: float, equity: float) -> BasketSlot:
    return BasketSlot(
        coin_id=r.candidate.coin_id,
        symbol=r.candidate.symbol,
        name=r.candidate.name,
        tier=tier,
        category=r.candidate.category,
        weight_pct=weight,
        notional_usd=round(equity * weight, 2),
        composite=round(r.score.composite, 2),
        price=r.candidate.price,
    )
