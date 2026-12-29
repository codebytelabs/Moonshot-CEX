"""Unit tests for YOLO gate, score, basket (no network)."""

from __future__ import annotations

from yolo.basket import build_basket
from yolo.config import YoloConfig
from yolo.gate import BLUECHIP_IDS, evaluate_gate
from yolo.models import Candidate, GateResult, RankedAsset, ScoreBreakdown
from yolo.score import build_category_stats, score_candidate


class FakeGoPlus:
    def __init__(self, payload=None):
        self.payload = payload

    def token_security(self, platform, address):
        return self.payload


def test_bluechip_gate_passes():
    cfg = YoloConfig()
    c = Candidate(coin_id="bitcoin", symbol="BTC", name="Bitcoin", market_cap=1e12)
    g = evaluate_gate(c, FakeGoPlus(), cfg)
    assert g.passed
    assert "bitcoin" in BLUECHIP_IDS


def test_honeypot_fails():
    cfg = YoloConfig()
    c = Candidate(
        coin_id="scam",
        symbol="SCAM",
        name="Scam",
        market_cap=1_000_000,
        platforms={"ethereum": "0xabc"},
    )
    g = evaluate_gate(c, FakeGoPlus({"is_honeypot": "1"}), cfg)
    assert not g.passed
    assert "honeypot" in g.reasons


def test_score_penalizes_one_day_spike():
    cfg = YoloConfig()
    spike = Candidate(
        coin_id="x",
        symbol="X",
        name="X",
        price_change_24h=80,
        price_change_7d=2,
        volume_24h=1e6,
        market_cap=1e7,
    )
    steady = Candidate(
        coin_id="y",
        symbol="Y",
        name="Y",
        price_change_24h=5,
        price_change_7d=25,
        volume_24h=1e6,
        market_cap=1e7,
        category="layer-1",
    )
    assert score_candidate(steady, cfg).quality > score_candidate(spike, cfg).quality


def test_free_heat_rewards_trending_and_turnover():
    from yolo.heat import compute_free_heat

    hot = Candidate(
        coin_id="hot",
        symbol="HOT",
        name="Hot",
        market_cap=80_000_000,
        volume_24h=12_000_000,
        trending_rank=2,
        extra={"community": {"twitter_followers": 80_000, "reddit_average_posts_48h": 4}},
    )
    cold = Candidate(
        coin_id="cold",
        symbol="COLD",
        name="Cold",
        market_cap=80_000_000,
        volume_24h=100_000,
        extra={"community": {}},
    )
    h = compute_free_heat(hot, fear_greed=55, dex_act={"txns_24h": 8000, "vol_h1": 200_000, "boosts": 2})
    c = compute_free_heat(cold, fear_greed=55, dex_act={})
    assert h["heat"] > c["heat"]


def test_gem_potential_beats_megacap_on_asymmetric_rank():
    """Mid-cap gem with peer room + buzz should outrank BTC on potential / gem_rank."""
    cfg = YoloConfig()
    btc = Candidate(
        coin_id="bitcoin",
        symbol="BTC",
        name="Bitcoin",
        category="layer-1",
        market_cap=1.2e12,
        volume_24h=4e10,
        price_change_24h=1,
        price_change_7d=3,
    )
    gem = Candidate(
        coin_id="gemmy",
        symbol="GEM",
        name="Gemmy",
        category="layer-1",
        market_cap=80_000_000,
        volume_24h=12_000_000,  # ~15% turnover — healthy
        price_change_24h=8,
        price_change_7d=28,
        trending_rank=3,
        source="binance_alpha",
        extra={
            "venue": "alpha",
            "community": {"twitter_followers": 45_000},
            "spot_executable": True,
        },
    )
    peers = [
        btc,
        gem,
        Candidate(
            coin_id="peer-big",
            symbol="BIG",
            name="BigPeer",
            category="layer-1",
            market_cap=5e9,
            volume_24h=2e8,
        ),
        Candidate(
            coin_id="peer-mid",
            symbol="MID",
            name="MidPeer",
            category="layer-1",
            market_cap=400_000_000,
            volume_24h=3e7,
        ),
    ]
    stats = build_category_stats(peers)
    heat = {"layer-1": 8.0}
    sb = score_candidate(btc, cfg, category_heat=heat, category_stats=stats)
    sg = score_candidate(gem, cfg, category_heat=heat, category_stats=stats)
    assert sg.potential > sb.potential
    assert sg.gem_rank > sb.gem_rank
    # BTC can still win pure liquidity/quality on absolute volume — but not potential
    assert sb.liquidity_depth >= sg.liquidity_depth


def test_basket_caps_and_tiers():
    cfg = YoloConfig(equity_usd=10_000, composite_threshold=50, rocket_mode=True)
    assets = []
    for cid, sym, mcap in (("bitcoin", "BTC", 1e12), ("ethereum", "ETH", 4e11)):
        c = Candidate(coin_id=cid, symbol=sym, name=sym, market_cap=mcap, price=1, category="layer-1")
        sc = ScoreBreakdown(
            momentum=70, onchain=70, narrative=70, fundamentals=70, liquidity_depth=70, potential=40
        )
        sc.compute()
        assets.append(RankedAsset(c, GateResult(True), sc))
    for i in range(8):
        c = Candidate(
            coin_id=f"meme{i}",
            symbol=f"M{i}",
            name=f"Meme{i}",
            market_cap=2e8,
            price=1,
            category="meme-token",
            volume_24h=5e6,
        )
        sc = ScoreBreakdown(
            momentum=80, onchain=60, narrative=60, fundamentals=55, liquidity_depth=70, potential=75
        )
        sc.compute()
        assets.append(RankedAsset(c, GateResult(True), sc))

    b = build_basket(assets, cfg)
    assert any(s.symbol == "BTC" for s in b.slots)
    assert "rocket_mode=spot_moonshots" in b.notes
    # Rocket: meme sleeve should dominate ballast
    meme_w = sum(s.weight_pct for s in b.slots if s.category == "meme-token")
    core_w = sum(s.weight_pct for s in b.slots if s.tier == "core")
    assert meme_w > core_w
    assert meme_w <= cfg.category_cap + 0.01
    assert sum(s.weight_pct for s in b.slots) <= 1.01


def test_rocket_skips_low_buzz_names():
    cfg = YoloConfig(equity_usd=5_000, composite_threshold=50, rocket_mode=True)
    sleepy = Candidate(
        coin_id="sleepy",
        symbol="ZZZ",
        name="Sleepy",
        market_cap=150_000_000,
        volume_24h=100_000,  # below rocket volume floor
        price=1,
        category="layer-2",
    )
    sc = ScoreBreakdown(
        momentum=40, onchain=60, narrative=60, fundamentals=60, liquidity_depth=40, potential=50
    )
    sc.compute()
    b = build_basket([RankedAsset(sleepy, GateResult(True), sc)], cfg)
    assert all(s.symbol != "ZZZ" for s in b.slots)
