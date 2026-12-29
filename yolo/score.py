"""Five-pillar quality + asymmetric potential scoring.

Quality = survivability (momentum / onchain / narrative / fundamentals / liquidity).
Potential = room to re-rate (mcap sweet spot, peer gap, buzz-per-size, healthy turnover).
Composite (book) = 0.55·quality + 0.45·potential.
Research Desk ranks by potential (with quality floor applied upstream).
"""

from __future__ import annotations

from statistics import median
from typing import Iterable

from yolo.clients.defillama import DefiLlamaClient
from yolo.clients.dexscreener import DexScreenerClient
from yolo.config import YoloConfig
from yolo.models import Candidate, ScoreBreakdown


def build_category_stats(candidates: Iterable[Candidate]) -> dict[str, dict[str, float]]:
    """Per-category mcap median / max for peer-gap potential."""
    buckets: dict[str, list[float]] = {}
    for c in candidates:
        mcap = float(c.market_cap or 0)
        if mcap <= 0:
            continue
        cat = c.category or "unknown"
        buckets.setdefault(cat, []).append(mcap)
    out: dict[str, dict[str, float]] = {}
    for cat, caps in buckets.items():
        out[cat] = {
            "median": float(median(caps)),
            "max": float(max(caps)),
            "n": float(len(caps)),
        }
    return out


def score_candidate(
    c: Candidate,
    cfg: YoloConfig,
    llama: DefiLlamaClient | None = None,
    dex: DexScreenerClient | None = None,
    category_heat: dict[str, float] | None = None,
    category_stats: dict[str, dict[str, float]] | None = None,
) -> ScoreBreakdown:
    heat = category_heat or {}
    stats = category_stats or {}
    s = ScoreBreakdown()
    s.momentum = _momentum(c)
    s.onchain = _onchain(c, llama)
    s.narrative = _narrative(c, cfg, heat)
    s.fundamentals = _fundamentals(c)
    s.liquidity_depth = _liquidity(c, dex)
    s.potential = _potential(c, cfg, heat, stats)
    s.compute()
    fh = (c.extra.get("free_heat") or {})
    s.details = {
        "price_change_24h": c.price_change_24h,
        "price_change_7d": c.price_change_7d,
        "volume_24h": c.volume_24h,
        "market_cap": c.market_cap,
        "trending_rank": c.trending_rank,
        "peer_median_mcap": (stats.get(c.category or "unknown") or {}).get("median"),
        "quality": round(s.quality, 2),
        "potential": round(s.potential, 2),
        "free_heat": fh.get("heat"),
        "fear_greed": fh.get("fear_greed"),
    }
    return s


def _clamp(x: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, x))


def _momentum(c: Candidate) -> float:
    # Sustained > spike: reward 7d alignment with 24h, penalize one-day blowoff
    d7 = c.price_change_7d
    d1 = c.price_change_24h
    base = 50.0
    base += _clamp(d7, -30, 80) * 0.55
    base += _clamp(d1, -20, 40) * 0.25
    if d1 > 40 and d7 < 10:
        base -= 20
    if c.trending_rank is not None:
        base += max(0, 12 - c.trending_rank)
    if c.market_cap > 0 and c.volume_24h > 0:
        turn = c.volume_24h / c.market_cap
        if 0.02 <= turn <= 0.5:
            base += 8
        elif turn > 1.5:
            base -= 15
    return _clamp(base)


def _onchain(c: Candidate, llama: DefiLlamaClient | None) -> float:
    """Quality on-chain proxies — no absolute mcap maturity bonus (that biased mega-caps)."""
    base = 45.0
    community = c.extra.get("community") or {}
    twitter = float(community.get("twitter_followers") or 0)
    reddit = float(community.get("reddit_subscribers") or 0)
    if twitter > 50_000:
        base += 15
    elif twitter > 10_000:
        base += 8
    if reddit > 20_000:
        base += 10
    elif reddit > 5_000:
        base += 5
    if llama:
        tvl = llama.find_tvl(c.name, c.symbol)
        if tvl is not None:
            c.extra["tvl"] = tvl
            if tvl > 100_000_000:
                base += 25
            elif tvl > 10_000_000:
                base += 15
            elif tvl > 1_000_000:
                base += 8
    return _clamp(base)


def _narrative(c: Candidate, cfg: YoloConfig, heat: dict[str, float]) -> float:
    base = 40.0
    cat = c.category or "unknown"
    if cat in cfg.preferred_categories:
        base += 15
    durable = {"real-world-assets-rwa", "layer-1", "layer-2", "decentralized-finance-defi", "depin"}
    noisy = {"meme-token", "solana-meme-coins"}
    if cat in durable:
        base += 12
    if cat in noisy:
        # Rocket book: memes are the product — mild penalty only (was -5)
        base -= 2 if cfg.rocket_mode else 5
    if cat.startswith("alpha-"):
        base += 10
        if c.extra.get("spot_executable"):
            base += 8
        if c.volume_24h >= 5_000_000:
            base += 8
    base += heat.get(cat, 0.0)
    if c.trending_rank is not None and c.trending_rank <= 7:
        base += 8
    fh = (c.extra.get("free_heat") or {}).get("heat")
    if fh is not None:
        base += min(12.0, max(-6.0, (float(fh) - 50.0) * 0.2))
    return _clamp(base)


def _fundamentals(c: Candidate) -> float:
    """Dev activity — no absolute mcap maturity bonus."""
    base = 40.0
    dev = c.extra.get("developer") or {}
    commits = float(dev.get("commit_count_4_weeks") or 0)
    stars = float(dev.get("stars") or 0)
    forks = float(dev.get("forks") or 0)
    if commits >= 20:
        base += 25
    elif commits >= 5:
        base += 12
    elif commits == 0 and c.market_cap < 50_000_000:
        base -= 10
    if stars > 500:
        base += 10
    if forks > 100:
        base += 5
    return _clamp(base)


def _liquidity(c: Candidate, dex: DexScreenerClient | None) -> float:
    base = 35.0
    if c.volume_24h >= 50_000_000:
        base += 35
    elif c.volume_24h >= 5_000_000:
        base += 25
    elif c.volume_24h >= 500_000:
        base += 15
    elif c.volume_24h < 50_000 and c.market_cap < 20_000_000:
        base -= 20
    if dex and c.symbol:
        liq = dex.best_liquidity_usd(c.symbol)
        c.extra["dex_liquidity_usd"] = liq
        if liq >= 5_000_000:
            base += 20
        elif liq >= 500_000:
            base += 10
        elif liq > 0 and liq < 50_000:
            base -= 15
    return _clamp(base)


def _potential(
    c: Candidate,
    cfg: YoloConfig,
    heat: dict[str, float],
    cat_stats: dict[str, dict[str, float]],
) -> float:
    """Asymmetric upside — favors mid/small caps with peer room + buzz-per-size + clean turnover."""
    base = 38.0
    mcap = float(c.market_cap or 0)
    cat = c.category or "unknown"

    # Mcap sweet spot (industry low-cap band ~$20M–$500M; peak ~$50–250M)
    if 20_000_000 <= mcap <= 500_000_000:
        base += 20
        if 50_000_000 <= mcap <= 250_000_000:
            base += 10
    elif 5_000_000 <= mcap < 20_000_000:
        base += 8
    elif 500_000_000 < mcap <= 2_000_000_000:
        base += 4
    elif mcap > 50_000_000_000:
        base -= 28
    elif mcap > 5_000_000_000:
        base -= 18
    elif mcap > 1_000_000_000:
        base -= 10
    elif 0 < mcap < 5_000_000:
        base -= 6

    # Category peer gap — still small vs median peer ⇒ room to re-rate
    stats = cat_stats.get(cat) or {}
    peer_med = float(stats.get("median") or 0)
    if peer_med > 0 and mcap > 0:
        gap = peer_med / mcap
        if gap >= 5:
            base += 16
        elif gap >= 2:
            base += 11
        elif gap >= 1.2:
            base += 5
        elif gap < 0.5:
            base -= 8

    # Buzz-per-size (trending + social density)
    if c.trending_rank is not None:
        buzz = max(0, 15 - int(c.trending_rank))
        if mcap > 0:
            size_adj = min(1.5, 1_000_000_000 / max(mcap, 1_000_000))
            base += buzz * min(1.2, 0.45 + size_adj * 0.4)
        else:
            base += buzz * 0.4

    community = c.extra.get("community") or {}
    twitter = float(community.get("twitter_followers") or 0)
    if twitter > 0 and mcap > 0:
        followers_per_m = twitter / (mcap / 1_000_000)
        if followers_per_m > 500:
            base += 12
        elif followers_per_m > 100:
            base += 8
        elif followers_per_m > 20:
            base += 4

    # Healthy turnover (not dead, not wash)
    if mcap > 0 and c.volume_24h > 0:
        turn = c.volume_24h / mcap
        if 0.05 <= turn <= 0.40:
            base += 12
        elif 0.02 <= turn < 0.05 or 0.40 < turn <= 0.80:
            base += 5
        elif turn > 1.5:
            base -= 12

    base += min(10.0, float(heat.get(cat, 0.0)) * 0.5)

    if c.source == "binance_alpha" or cat.startswith("alpha-"):
        base += 12
        if c.extra.get("spot_executable"):
            base += 4

    if cat in cfg.preferred_categories:
        base += 5

    d7 = float(c.price_change_7d or 0)
    if 5 <= d7 <= 80:
        base += 8
    elif d7 > 120:
        base -= 10

    # Meme + buzz + momentum = classic moonshot shape on Spot
    if cat in {"meme-token", "solana-meme-coins"} and cfg.rocket_mode:
        base += 8
        if c.trending_rank is not None and c.trending_rank <= 10:
            base += 6
        if float(c.price_change_7d or 0) >= 15 and float(c.volume_24h or 0) >= 3_000_000:
            base += 6

    # Free heat (DexScreener activity + CG community density + Fear&Greed)
    fh = c.extra.get("free_heat") or {}
    heat_v = fh.get("heat")
    if heat_v is not None:
        base += (float(heat_v) - 50.0) * 0.30  # heat 80 → +9; heat 30 → -6
        parts = fh.get("parts") or {}
        if float(parts.get("dex_vol_h1") or 0) >= 5:
            base += 4
        if float(parts.get("trending") or 0) >= 10:
            base += 3

    return _clamp(base)
