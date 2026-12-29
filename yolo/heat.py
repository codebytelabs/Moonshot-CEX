"""Free-tier social/trading heat — no LunarCrush.

Sources:
  - CoinGecko community_data (followers, reddit activity) — already on candidate via enrich
  - DexScreener pair activity (txns, short-window volume, boosts)
  - Alternative.me Fear & Greed (global mood multiplier)
"""

from __future__ import annotations

from typing import Any

from loguru import logger

from yolo.clients import HttpClient
from yolo.clients.dexscreener import DexScreenerClient
from yolo.config import YoloConfig
from yolo.models import Candidate


def fetch_fear_greed(http: HttpClient) -> float | None:
    """0–100 Fear & Greed. None on failure."""
    try:
        data = http.get_json("https://api.alternative.me/fng/", params={"limit": "1"})
        row = (data.get("data") or [None])[0]
        if not row:
            return None
        return float(row.get("value"))
    except Exception as e:
        logger.debug(f"[heat] fear_greed: {e}")
        return None


def dexscreener_activity(dex: DexScreenerClient, symbol: str) -> dict[str, float]:
    """Trading-activity heat proxies from top DexScreener pairs for symbol."""
    out = {
        "txns_24h": 0.0,
        "vol_h1": 0.0,
        "vol_h24": 0.0,
        "buys_h1": 0.0,
        "boosts": 0.0,
        "price_change_h1": 0.0,
    }
    try:
        pairs = dex.search(symbol)[:8]
    except Exception:
        return out
    for p in pairs:
        try:
            tx = p.get("txns") or {}
            h24 = tx.get("h24") or {}
            h1 = tx.get("h1") or {}
            out["txns_24h"] += float(h24.get("buys") or 0) + float(h24.get("sells") or 0)
            out["buys_h1"] += float(h1.get("buys") or 0)
            vol = p.get("volume") or {}
            out["vol_h1"] += float(vol.get("h1") or 0)
            out["vol_h24"] += float(vol.get("h24") or 0)
            boosts = p.get("boosts") or {}
            out["boosts"] += float(boosts.get("active") or 0)
            pc = p.get("priceChange") or {}
            # keep max abs short-term move across pairs
            out["price_change_h1"] = max(
                out["price_change_h1"], abs(float(pc.get("h1") or 0))
            )
        except (TypeError, ValueError):
            continue
    return out


def compute_free_heat(
    c: Candidate,
    *,
    fear_greed: float | None = None,
    dex_act: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Return heat 0–100 + component breakdown (all free signals)."""
    base = 40.0
    parts: dict[str, float] = {}

    # 1) CoinGecko trending
    if c.trending_rank is not None:
        t = max(0.0, 18.0 - float(c.trending_rank) * 1.5)
        parts["trending"] = t
        base += t

    # 2) Community density (followers / mcap) — not live firehose, but free
    community = c.extra.get("community") or {}
    twitter = float(community.get("twitter_followers") or 0)
    reddit = float(community.get("reddit_subscribers") or 0)
    reddit_posts = float(community.get("reddit_average_posts_48h") or 0)
    mcap = float(c.market_cap or 0)
    if twitter > 0 and mcap > 0:
        fps = twitter / (mcap / 1_000_000)
        dens = min(18.0, fps / 40.0)  # ~720 followers/$1M → 18
        parts["twitter_density"] = dens
        base += dens
    if reddit_posts > 0:
        rp = min(10.0, reddit_posts * 2.0)
        parts["reddit_posts"] = rp
        base += rp
    elif reddit > 5_000:
        parts["reddit_size"] = 4.0
        base += 4.0

    # 3) Exchange turnover (CEX volume / mcap) — attention that pays fees
    vol = float(c.volume_24h or 0)
    if mcap > 0 and vol > 0:
        turn = vol / mcap
        if 0.05 <= turn <= 0.45:
            parts["turnover"] = 12.0
            base += 12.0
        elif 0.02 <= turn < 0.05 or 0.45 < turn <= 0.9:
            parts["turnover"] = 6.0
            base += 6.0
        elif turn > 1.5:
            parts["turnover"] = -8.0
            base -= 8.0

    # 4) DexScreener short-window activity
    dex_act = dex_act or {}
    tx = float(dex_act.get("txns_24h") or 0)
    if tx >= 5_000:
        parts["dex_txns"] = 12.0
        base += 12.0
    elif tx >= 1_000:
        parts["dex_txns"] = 7.0
        base += 7.0
    elif tx >= 200:
        parts["dex_txns"] = 3.0
        base += 3.0

    vh1 = float(dex_act.get("vol_h1") or 0)
    if vh1 >= 500_000:
        parts["dex_vol_h1"] = 10.0
        base += 10.0
    elif vh1 >= 100_000:
        parts["dex_vol_h1"] = 5.0
        base += 5.0

    boosts = float(dex_act.get("boosts") or 0)
    if boosts > 0:
        parts["dex_boosts"] = min(8.0, boosts * 2.0)
        base += parts["dex_boosts"]

    # 5) Global Fear & Greed — mild amplifier (greed helps moonshots; extreme greed caps)
    if fear_greed is not None:
        fg = float(fear_greed)
        if 45 <= fg <= 70:
            parts["fear_greed"] = 4.0
            base += 4.0
        elif fg > 80:
            parts["fear_greed"] = -3.0  # late-cycle froth
            base -= 3.0
        elif fg < 25:
            parts["fear_greed"] = 2.0  # contrarian bounce room
            base += 2.0

    heat = max(0.0, min(100.0, base))
    return {
        "heat": round(heat, 2),
        "parts": parts,
        "fear_greed": fear_greed,
        "dex": dex_act,
    }


def attach_free_heat(
    candidates: list[Candidate],
    cfg: YoloConfig,
    http: HttpClient,
    dex: DexScreenerClient | None,
) -> float | None:
    """Attach extra['free_heat'] for each candidate. Returns fear_greed used."""
    fg = fetch_fear_greed(http)
    # Cap Dex lookups to avoid rate limits (Spot seeds + trending first)
    ranked = sorted(
        candidates,
        key=lambda c: (
            0 if c.source == "spot_rocket_seed" else 1,
            0 if c.trending_rank is not None else 1,
            c.trending_rank or 99,
        ),
    )
    dex_budget = 12 if cfg.use_dex or dex else 0
    for i, c in enumerate(ranked):
        act: dict[str, float] = {}
        if dex and i < dex_budget and c.symbol:
            act = dexscreener_activity(dex, c.symbol)
        payload = compute_free_heat(c, fear_greed=fg, dex_act=act)
        c.extra["free_heat"] = payload
    logger.info(f"[heat] free_heat attached n={len(candidates)} fear_greed={fg} dex_budget={dex_budget}")
    return fg
