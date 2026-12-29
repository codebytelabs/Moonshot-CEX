"""Smoke tests for MoonshotDEX filters + score + PM trail."""

from __future__ import annotations

from dex.config import DexConfig
from dex.filters import pair_to_candidate, passes_hard_filters
from dex.gate import safety_score
from dex.models import DexCandidate, GateResult, Holding
from dex.pm import manage
from dex.score import score_candidate


def _pair(**kw):
    import time

    base = {
        "chainId": "base",
        "dexId": "uniswap",
        "url": "https://dexscreener.com/base/x",
        "pairAddress": "0xpair",
        "baseToken": {"address": "0xabc", "name": "Gem", "symbol": "GEM"},
        "priceUsd": "0.01",
        "marketCap": 2_000_000,
        "fdv": 2_000_000,
        "liquidity": {"usd": 80_000},
        "volume": {"h24": 200_000, "h6": 50_000, "h1": 10_000},
        "txns": {"h24": {"buys": 400, "sells": 200}},
        "priceChange": {"m5": 1, "h1": 3, "h6": 12, "h24": 25},
        "pairCreatedAt": int(time.time() * 1000) - 5 * 86_400_000,
        "info": {
            "socials": [{"type": "twitter", "url": "https://x.com/x"}],
            "websites": [{"url": "https://gem.xyz"}],
        },
        "boosts": {"active": 2},
    }
    base.update(kw)
    return base


def test_hard_filters_pass():
    cfg = DexConfig()
    cfg.require_socials = False
    c = pair_to_candidate(_pair())
    assert c is not None
    ok, reasons = passes_hard_filters(c, cfg)
    assert ok, reasons


def test_quality_rejects_illiquid_large_cap():
    from dex.quality import passes_quality

    cfg = DexConfig()
    cold = DexCandidate(
        chain="solana",
        address="0x1",
        symbol="MEW",
        name="mew",
        market_cap=33_000_000,
        volume_24h=86_000,
        volume_h6=5_000,
        liquidity_usd=200_000,
        txns_24h=200,
        price_change_h6=-1,
        price_change_h24=-5,
        age_days=400,
        social_count=2,
        has_twitter=True,
        source="meta",
    )
    ok, reasons = passes_quality(cold, cfg)
    assert not ok
    assert any("illiquid" in r or "not_trending" in r or "stale" in r for r in reasons)


def test_hard_filters_reject_young():
    cfg = DexConfig()
    import time

    c = pair_to_candidate(_pair(pairCreatedAt=int(time.time() * 1000) - 86_400_000))
    ok, reasons = passes_hard_filters(c, cfg)
    assert not ok
    assert any("age_" in r for r in reasons)


def test_score_prefers_momentum_room():
    gate = GateResult(passed=True, checks={"goplus": {"is_honeypot": "0", "buy_tax": "0", "sell_tax": "0"}})
    hot = DexCandidate(
        chain="base",
        address="0x1",
        symbol="HOT",
        name="Hot",
        price_usd=0.01,
        market_cap=3_000_000,
        liquidity_usd=120_000,
        volume_24h=400_000,
        txns_24h=1500,
        buys_24h=900,
        sells_24h=600,
        traders_24h=900,
        price_change_h6=20,
        price_change_h24=40,
        age_days=7,
        has_twitter=True,
        has_telegram=True,
        social_count=3,
        meta="AI",
        source="meta",
    )
    cold = DexCandidate(
        chain="base",
        address="0x2",
        symbol="COLD",
        name="Cold",
        price_usd=0.01,
        market_cap=28_000_000,
        liquidity_usd=55_000,
        volume_24h=110_000,
        txns_24h=220,
        buys_24h=100,
        sells_24h=120,
        traders_24h=100,
        price_change_h6=0.5,
        price_change_h24=-5,
        age_days=100,
        social_count=1,
        has_twitter=True,
    )
    hs = score_candidate(hot, gate)
    cs = score_candidate(cold, gate)
    assert hs.composite > cs.composite


def test_alpha_ranks_volume_over_boost_spam():
    from dex.models import RankedGem
    from dex.score import desk_rank_key, score_candidate

    gate_ok = GateResult(passed=True, reasons=["robinhood_unverified_goplus"], checks={"goplus": "robinhood_manual_review", "liquidity_usd": 12_000_000})
    gate_boost = GateResult(passed=True, reasons=["robinhood_unverified_goplus"], checks={"goplus": "robinhood_manual_review", "liquidity_usd": 80_000})
    cashcat = DexCandidate(
        chain="robinhood",
        address="0xcash",
        symbol="CASHCAT",
        name="Cash Cat",
        market_cap=211_000_000,
        liquidity_usd=12_000_000,
        volume_24h=27_000_000,
        txns_24h=12000,
        buys_24h=7000,
        sells_24h=5000,
        traders_24h=7000,
        price_change_h6=12,
        price_change_h24=49,
        age_days=10,
        has_twitter=True,
        has_telegram=True,
        has_website=True,
        social_count=4,
        boosts=10,
        source="geckoterminal_trending",
    )
    micro = DexCandidate(
        chain="robinhood",
        address="0xmicro",
        symbol="BOW",
        name="BOW",
        market_cap=500_000,
        liquidity_usd=80_000,
        volume_24h=800_000,
        txns_24h=900,
        buys_24h=500,
        sells_24h=400,
        traders_24h=500,
        price_change_h6=200,
        price_change_h24=500,
        age_days=2,
        boosts=500,
        social_count=0,
        source="boost_top",
    )
    rc = RankedGem(candidate=cashcat, gate=gate_ok, score=score_candidate(cashcat, gate_ok))
    rb = RankedGem(candidate=micro, gate=gate_boost, score=score_candidate(micro, gate_boost))
    assert desk_rank_key(rc) > desk_rank_key(rb)


def test_tp1_tp2_and_rotate():
    from dex.models import Holding, RankedGem, ScoreBreakdown
    from dex.pm import manage

    cfg = DexConfig()
    cfg.paper_mode = True
    cfg.live_armed = False
    cfg.max_positions = 2
    cfg.composite_min = 50
    cfg.tp1_pct = 0.35
    cfg.tp1_sell_frac = 0.30
    cfg.tp2_pct = 0.80
    cfg.tp2_sell_frac = 0.30
    cfg.rotate_enabled = True
    cfg.rotate_edge = 5
    cfg.rotate_max_pnl = 0.50
    cfg.rh_live_enabled = True
    cfg.min_order_usd = 5
    cfg.position_cap = 0.4
    cfg.cash_floor = 0.1
    cfg.cut_loss_pct = -0.25
    cfg.trail_arm_pct = 0.50
    cfg.trail_pct = 0.22

    gate = GateResult(
        passed=True,
        reasons=["robinhood_unverified_goplus"],
        checks={"rh_structural_ok": True, "goplus": "robinhood_structural", "liquidity_usd": 200_000},
    )
    h = Holding(
        coin_id="robinhood:0xweak",
        symbol="WEAK",
        chain="robinhood",
        address="0xweak",
        qty=1000,
        original_qty=1000,
        cost_usd=100,
        entry_price=0.1,
        mark=0.135,
        peak_price=0.135,
        entry_composite=60,
    )
    strong_c = DexCandidate(
        chain="robinhood",
        address="0xstrong",
        symbol="STRONG",
        name="Strong",
        price_usd=1.0,
        market_cap=5_000_000,
        liquidity_usd=200_000,
        volume_24h=2_000_000,
        txns_24h=5000,
        buys_24h=3000,
        traders_24h=3000,
        has_twitter=True,
        has_telegram=True,
        social_count=3,
    )
    sc = ScoreBreakdown(
        momentum=70, liquidity=70, room=70, social=70, safety=55, narrative=60, potential=70, composite=72
    )
    strong = RankedGem(candidate=strong_c, gate=gate, score=sc)

    cash, holds, fills = manage(cfg, 50, [h], [strong], {"robinhood:0xweak": 0.135})
    assert any(f.get("reason", "").startswith("tp1") for f in fills)
    assert holds and holds[0].tp1_done
    assert holds[0].qty < 1000

    holds[0].mark = 0.19
    cash2, holds2, fills2 = manage(cfg, cash, holds, [strong], {"robinhood:0xweak": 0.19})
    assert any(f.get("reason", "").startswith("tp2") for f in fills2)

    cfg.max_positions = 1
    weak_hold = Holding(
        coin_id="robinhood:0xweak2",
        symbol="WEAK2",
        chain="robinhood",
        address="0xweak2",
        qty=100,
        original_qty=100,
        cost_usd=100,
        entry_price=1.0,
        mark=1.05,
        peak_price=1.05,
        entry_composite=55,
    )
    cash3, holds3, fills3 = manage(
        cfg, 200, [weak_hold], [strong], {"robinhood:0xweak2": 1.05, "robinhood:0xstrong": 1.0}
    )
    assert any("rotate_for_STRONG" in str(f.get("reason")) for f in fills3)
    assert any(h.symbol == "STRONG" for h in holds3)


def test_cut_loss_and_trail():
    cfg = DexConfig()
    cfg.cut_loss_pct = -0.25
    cfg.trail_arm_pct = 0.40
    cfg.trail_pct = 0.20
    cfg.max_positions = 5
    cfg.composite_min = 99
    h = Holding(
        coin_id="base:0x1",
        symbol="GEM",
        chain="base",
        address="0x1",
        qty=1000,
        original_qty=1000,
        cost_usd=100,
        entry_price=0.1,
        mark=0.06,
        peak_price=0.1,
    )
    cash, holds, fills = manage(cfg, 100, [h], [], {"base:0x1": 0.06})
    assert any(f.get("reason", "").startswith("cut_loss") for f in fills)
    assert cash > 100

    winner = Holding(
        coin_id="base:0x2",
        symbol="WIN",
        chain="base",
        address="0x2",
        qty=1000,
        original_qty=1000,
        cost_usd=100,
        entry_price=0.1,
        mark=0.15,
        peak_price=0.2,
        trail_armed=True,
    )
    cash2, holds2, fills2 = manage(cfg, 100, [winner], [], {"base:0x2": 0.15})
    assert any(f.get("reason", "").startswith("trail_stop") for f in fills2)


def test_size_scales_with_confidence():
    from dex.models import RankedGem, ScoreBreakdown
    from dex.sizing import size_usd

    cfg = DexConfig()
    cfg.position_cap = 0.2
    cfg.min_order_usd = 5
    cfg.max_order_usd = 1000
    gate = GateResult(passed=True, checks={"goplus": {"is_honeypot": "0", "buy_tax": "0", "sell_tax": "0"}})
    hot = RankedGem(
        candidate=DexCandidate(
            chain="base",
            address="0x1",
            symbol="HOT",
            name="Hot",
            price_usd=1,
            market_cap=3_000_000,
            liquidity_usd=400_000,
            volume_24h=1_000_000,
            has_twitter=True,
            has_telegram=True,
        ),
        gate=gate,
        score=ScoreBreakdown(potential=80, safety=90, composite=75, details={"alpha": 52}),
    )
    cold = RankedGem(
        candidate=DexCandidate(
            chain="base",
            address="0x2",
            symbol="COLD",
            name="Cold",
            price_usd=1,
            market_cap=3_000_000,
            liquidity_usd=50_000,
            volume_24h=100_000,
        ),
        gate=GateResult(passed=True, checks={"goplus": "unavailable"}),
        score=ScoreBreakdown(potential=40, safety=40, composite=58, details={"alpha": 30}),
    )
    assert size_usd(cfg, 1000, 1000, hot) > size_usd(cfg, 1000, 1000, cold)


def test_toxic_scam_name_blocked():
    from dex.hygiene import name_is_toxic, reject_toxic

    bad, reason = name_is_toxic("SCAM", "Scam Altman")
    assert bad
    c = DexCandidate(chain="solana", address="x", symbol="SCAM", name="Scam Altman")
    ok, _ = reject_toxic(c)
    assert not ok


def test_tenov_name_ok():
    from dex.hygiene import name_is_toxic

    bad, _ = name_is_toxic("TENOV", "Vlad Tenov")
    assert not bad
