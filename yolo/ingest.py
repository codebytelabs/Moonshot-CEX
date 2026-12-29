"""Universe ingest — trending + liquid markets + forced core anchors."""

from __future__ import annotations

import time

from loguru import logger

from yolo.clients.binance_alpha import BinanceAlphaClient
from yolo.clients.coingecko import CoinGeckoClient
from yolo.config import YoloConfig
from yolo.models import Candidate

CORE_SEED = ("bitcoin", "ethereum")
# Binance Spot-listed meme / high-beta seeds (CG ids) — rocket book needs these, not only Alpha
SPOT_ROCKET_SEEDS = (
    "pepe",
    "dogwifcoin",
    "bonk",
    "floki",
    "pudgy-penguins",
    "neiro",
    "first-neiro-on-ethereum",
    "book-of-meme",
    "meme",
    "constitutiondao",
    "notcoin",
    "hamster-kombat",
    "dogs-2",
    "ordinals",
    "1000sats-ordinals",
    "mog-coin",
    "turbo",
    "brett",
    "popcat",
    "goatseus-maximus",
    "act-i-the-ai-prophecy",
    "ai16z",
    "virtual-protocol",
    "aixbt",
)
STABLE_IDS = {
    "tether",
    "usd-coin",
    "first-digital-usd",
    "ethena-usde",
    "dai",
    "usds",
    "paypal-usd",
    "true-usd",
}


def ingest_universe(
    cg: CoinGeckoClient,
    cfg: YoloConfig,
    alpha: BinanceAlphaClient | None = None,
) -> list[Candidate]:
    by_id: dict[str, Candidate] = {}

    try:
        for c in cg.trending():
            if c.coin_id in STABLE_IDS:
                continue
            by_id[c.coin_id] = c
        logger.info(f"[yolo.ingest] trending={len(by_id)}")
    except Exception as e:
        logger.warning(f"[yolo.ingest] trending failed: {e}")

    try:
        markets = cg.markets(per_page=min(100, cfg.max_candidates + 20))
        for c in markets:
            if c.coin_id in STABLE_IDS:
                continue
            if c.coin_id in by_id:
                # merge market stats onto trending
                prev = by_id[c.coin_id]
                c.trending_rank = prev.trending_rank
                c.source = "trending+markets"
            by_id[c.coin_id] = c
        logger.info(f"[yolo.ingest] after markets={len(by_id)}")
    except Exception as e:
        logger.warning(f"[yolo.ingest] markets failed: {e}")

    for cid in CORE_SEED:
        if cid not in by_id:
            by_id[cid] = Candidate(
                coin_id=cid,
                symbol="BTC" if cid == "bitcoin" else "ETH",
                name="Bitcoin" if cid == "bitcoin" else "Ethereum",
                source="core_seed",
                category="layer-1",
                market_cap=1e12 if cid == "bitcoin" else 4e11,
            )
        else:
            by_id[cid].category = "layer-1"

    # Rocket: force-ingest Binance Spot meme/high-beta names so book isn't stuck on UNI/AAVE
    if cfg.rocket_mode or cfg.binance_only:
        try:
            seeds = cg.markets_by_ids(list(SPOT_ROCKET_SEEDS))
            for c in seeds:
                if c.coin_id in STABLE_IDS:
                    continue
                c.source = "spot_rocket_seed"
                if not c.category or c.category == "unknown":
                    c.category = "meme-token"
                if c.coin_id in by_id:
                    prev = by_id[c.coin_id]
                    c.trending_rank = prev.trending_rank or c.trending_rank
                    if prev.volume_24h > c.volume_24h:
                        c.volume_24h = prev.volume_24h
                by_id[c.coin_id] = c
            logger.info(f"[yolo.ingest] after spot_rocket_seeds={len(by_id)} (+{len(seeds)})")
        except Exception as e:
            logger.warning(f"[yolo.ingest] spot rocket seeds failed: {e}")

    # Prefer trending + rocket seeds, then volume — ensure seeds make the cut
    ordered = sorted(
        by_id.values(),
        key=lambda c: (
            0 if c.source == "spot_rocket_seed" else 1,
            0 if c.trending_rank is not None else 1,
            c.trending_rank or 99,
            -(c.volume_24h or 0),
        ),
    )
    selected = ordered[: max(cfg.max_candidates, 35 if cfg.rocket_mode else cfg.max_candidates)]
    # Always keep cores + rocket seeds that made by_id
    keep = set(CORE_SEED)
    if cfg.rocket_mode or cfg.binance_only:
        keep |= {c.coin_id for c in by_id.values() if c.source == "spot_rocket_seed"}
    for cid in keep:
        if cid not in {c.coin_id for c in selected} and cid in by_id:
            selected.append(by_id[cid])

    # Enrich only top-N (rate limits) — prioritize trending + cores
    enrich_ids = set(CORE_SEED)
    for c in selected:
        if c.trending_rank is not None or c.source == "spot_rocket_seed":
            enrich_ids.add(c.coin_id)
        if len(enrich_ids) >= cfg.enrich_limit + 8:
            break
    for c in selected:
        if len(enrich_ids) >= cfg.enrich_limit + 8:
            break
        enrich_ids.add(c.coin_id)

    enriched: list[Candidate] = []
    for c in selected:
        if c.coin_id in enrich_ids:
            try:
                enriched.append(cg.enrich(c))
                time.sleep(1.2)  # free-tier courtesy
            except Exception as e:
                logger.debug(f"[yolo.ingest] enrich {c.coin_id}: {e}")
                enriched.append(c)
        else:
            enriched.append(c)
    logger.info(f"[yolo.ingest] enriched={len(enrich_ids)}/{len(enriched)}")

    # Merge Binance Alpha gems (multi-chain curated desk)
    if alpha is not None and cfg.alpha_enabled:
        try:
            alpha_cands = alpha.candidates(
                min_volume=cfg.alpha_min_volume,
                min_mcap=cfg.alpha_min_mcap,
                max_n=cfg.alpha_max,
            )
            seen_sym = {c.symbol.upper() for c in enriched}
            for ac in alpha_cands:
                # Prefer Alpha metadata when same ticker already present from CG
                if ac.symbol.upper() in seen_sym:
                    for i, ec in enumerate(enriched):
                        if ec.symbol.upper() == ac.symbol.upper():
                            ec.extra.update({k: v for k, v in ac.extra.items() if v})
                            ec.extra["also_on_alpha"] = True
                            if ac.volume_24h > ec.volume_24h:
                                ec.volume_24h = ac.volume_24h
                            enriched[i] = ec
                            break
                else:
                    enriched.append(ac)
                    seen_sym.add(ac.symbol.upper())
            logger.info(f"[yolo.ingest] after alpha={len(enriched)}")
        except Exception as e:
            logger.warning(f"[yolo.ingest] alpha failed: {e}")

    return enriched
