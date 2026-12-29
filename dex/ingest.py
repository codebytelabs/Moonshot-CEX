"""Universe ingest aligned with DexScreener Trending UX.

DexScreener's public Trending board is driven heavily by **token boosts** (⚡)
+ on-chain heat — not GeckoTerminal alone. We mirror that, then grade.

Order:
  1) DexScreener boosts top/latest  (matches ⚡ on their UI)
  2) GeckoTerminal trending pools
  3) CoinGecko trending → contracts
  4) DexScreener metas (secondary)
"""

from __future__ import annotations

from loguru import logger

from dex.clients_ds import DexScreener
from dex.clients_gt import GT_TO_DS, GeckoTerminal
from dex.config import DexConfig
from dex.filters import pair_to_candidate, passes_hard_filters
from dex.hygiene import name_is_toxic, reject_toxic
from dex.models import DexCandidate
from dex.quality import passes_quality, quality_notes
from yolo.clients import HttpClient
from yolo.clients.coingecko import CoinGeckoClient
from yolo.config import YoloConfig


def ingest_universe(cfg: DexConfig, ds: DexScreener | None = None, http: HttpClient | None = None) -> list[DexCandidate]:
    http = http or HttpClient(cfg.http_timeout)
    ds = ds or DexScreener(cfg, http)
    gt = GeckoTerminal(cfg, http)
    by_id: dict[str, DexCandidate] = {}
    reject_counts: dict[str, int] = {}

    def _bump(reason: str) -> None:
        reject_counts[reason] = reject_counts.get(reason, 0) + 1

    def _accept(c: DexCandidate, *, soft: bool = False) -> None:
        """soft=True → discovery/hot list (looser age/mcap); still blocks toxic + rug-shaped junk."""
        ok_t, reason = reject_toxic(c)
        if not ok_t:
            _bump(reason)
            return
        # Structural: use relaxed copy for hot discovery
        cfg_use = cfg
        if soft:
            # temporary overrides via shallow mutate on a clone-like namespace
            class _C:
                pass

            cfg_use = _C()
            for k, v in cfg.__dict__.items():
                setattr(cfg_use, k, v)
            cfg_use.min_age_days = min(cfg.min_age_days, cfg.hot_min_age_days)
            cfg_use.max_mcap = max(cfg.max_mcap, cfg.hot_max_mcap)
            cfg_use.min_mcap = min(cfg.min_mcap, cfg.hot_min_mcap)
            cfg_use.min_price_change_h6 = cfg.hot_min_h6
            cfg_use.min_volume_24h = min(cfg.min_volume_24h, cfg.hot_min_vol)
            cfg_use.min_liquidity_usd = min(cfg.min_liquidity_usd, cfg.hot_min_liq)
            cfg_use.min_txns_24h = min(cfg.min_txns_24h, 50)
            cfg_use.require_socials = False
            cfg_use.min_vol_mcap_pct = min(cfg.min_vol_mcap_pct, 0.3)
            cfg_use.min_vol_h6_share = 0.0
            cfg_use.max_age_days = 365.0

        ok, hard = passes_hard_filters(c, cfg_use)  # type: ignore[arg-type]
        if not ok:
            for r in hard:
                _bump(r)
            return
        if soft:
            # light quality only
            if c.price_change_h24 < -60 and c.price_change_h6 < 0:
                _bump("hot_dumping")
                return
            if c.liquidity_usd > 0 and c.volume_24h / c.liquidity_usd > 40:
                _bump("hot_wash")
                return
            c.extra["hot"] = True
        else:
            okq, soft_r = passes_quality(c, cfg)
            if not okq:
                for r in soft_r:
                    _bump(r)
                return
            c.extra["hot"] = False
        c.extra["quality"] = quality_notes(c)
        prev = by_id.get(c.coin_id)
        if prev is None or _rank_key(c) > _rank_key(prev):
            by_id[c.coin_id] = c

    def _enrich(chain: str, addr: str, source: str, meta: str = "", *, soft: bool = True, boost: int = 0) -> None:
        if cfg.chains and chain not in cfg.chains:
            return
        try:
            pair = ds.best_pair(chain, addr)
            if not pair:
                return
            c = pair_to_candidate(pair, source=source, meta=meta)
            if not c:
                return
            if boost:
                c.boosts = max(c.boosts, boost)
                c.extra["ds_boost"] = boost
            _accept(c, soft=soft)
        except Exception as e:
            logger.debug(f"[dex.ingest] {source} {chain}: {e}")

    # ── 1) DexScreener BOOSTS = what you see as ⚡ on Trending
    try:
        n_boost = 0
        for label, fn in (("boost_top", ds.token_boosts_top), ("boost_latest", ds.token_boosts_latest)):
            for b in fn()[:35]:
                chain, addr = b.get("chainId") or "", b.get("tokenAddress") or ""
                if not chain or not addr:
                    continue
                amt = int(b.get("totalAmount") or b.get("amount") or 0)
                _enrich(chain, addr, source=label, meta=f"⚡{amt}" if amt else "DS-boost", soft=True, boost=amt)
                n_boost += 1
        logger.info(f"[dex.ingest] DS boosts processed≈{n_boost} desk={len(by_id)}")
    except Exception as e:
        logger.warning(f"[dex.ingest] boosts failed: {e}")

    # ── 2) GeckoTerminal trending
    try:
        rows = gt.trending_pools_global(1)
        for net in ("base", "solana", "eth", "arbitrum"):
            ds_chain = GT_TO_DS.get(net, net)
            if cfg.chains and ds_chain not in cfg.chains:
                continue
            try:
                rows.extend(gt.trending_pools_network(net, 1))
            except Exception:
                pass
        seen: set[str] = set()
        for row in rows:
            chain, addr = row.get("ds_chain") or "", row.get("address") or ""
            key = f"{chain}:{addr.lower()}"
            if not addr or key in seen:
                continue
            seen.add(key)
            bad, reason = name_is_toxic(row.get("symbol") or "", row.get("name") or "")
            if bad:
                _bump(reason)
                continue
            _enrich(chain, addr, source="geckoterminal_trending", meta="GT-trending", soft=True)
        logger.info(f"[dex.ingest] after GT desk={len(by_id)}")
    except Exception as e:
        logger.warning(f"[dex.ingest] GT failed: {e}")

    # ── 3) CoinGecko trending
    try:
        yc = YoloConfig()
        yc.http_timeout = cfg.http_timeout
        cg = CoinGeckoClient(yc, http)
        for t in cg.trending()[:12]:
            try:
                cg.enrich(t)
            except Exception:
                continue
            for platform, addr in (t.platforms or {}).items():
                ds_chain = _cg_to_ds(platform)
                if not ds_chain or not addr:
                    continue
                _enrich(ds_chain, addr, source="coingecko_trending", meta=f"CG#{t.trending_rank}", soft=True)
                c = by_id.get(f"{ds_chain}:{addr.lower()}")
                if c:
                    c.extra["cg_trending_rank"] = t.trending_rank
        logger.info(f"[dex.ingest] after CG desk={len(by_id)}")
    except Exception as e:
        logger.warning(f"[dex.ingest] CG failed: {e}")

    # ── 4) DS metas
    try:
        for m in ds.metas_trending()[:8]:
            slug, name = m.get("slug") or "", m.get("name") or ""
            if not slug:
                continue
            try:
                detail = ds.meta_pairs(slug)
            except Exception:
                continue
            pairs = sorted(detail.get("pairs") or [], key=_pair_heat, reverse=True)[:10]
            for p in pairs:
                c = pair_to_candidate(p, source="meta", meta=name)
                if c:
                    _accept(c, soft=True)
        logger.info(f"[dex.ingest] after metas desk={len(by_id)}")
    except Exception as e:
        logger.warning(f"[dex.ingest] metas failed: {e}")

    out = sorted(by_id.values(), key=_rank_key, reverse=True)[: cfg.max_candidates]
    top_rej = sorted(reject_counts.items(), key=lambda x: -x[1])[:10]
    logger.info(f"[dex.ingest] PASS={len(out)} rejects={top_rej}")
    return out


def _rank_key(c: DexCandidate) -> tuple:
    """Pre-gate shortlist: volume + txns + traders first."""
    import math

    vol = math.log10(max(1.0, c.volume_24h))
    txn = math.log10(max(1.0, float(c.txns_24h)))
    traders = math.log10(max(1.0, float(c.traders_24h or c.buys_24h or 1)))
    social = (2 if c.has_twitter else 0) + (1.5 if c.has_telegram else 0) + (1 if c.has_website else 0)
    boost = math.log10(max(1.0, float(c.extra.get("ds_boost") or c.boosts or 0) + 1)) * 0.15
    return (vol * 3 + txn * 2 + traders * 2 + social + boost, c.volume_24h, c.txns_24h)


def _pair_heat(p: dict) -> float:
    vol = float((p.get("volume") or {}).get("h24") or 0)
    pc = p.get("priceChange") or {}
    liq = float((p.get("liquidity") or {}).get("usd") or 0)
    labels = [str(x).lower() for x in (p.get("labels") or [])]
    v3_bonus = 1e12 if "v3" in labels else 0.0
    return v3_bonus + liq * 10 + max(0.0, float(pc.get("h6") or 0)) * 4 + vol * 0.00001


def _cg_to_ds(platform: str) -> str | None:
    return {
        "ethereum": "ethereum",
        "base": "base",
        "solana": "solana",
        "arbitrum-one": "arbitrum",
        "optimistic-ethereum": "optimism",
        "polygon-pos": "polygon",
        "binance-smart-chain": "bsc",
        "avalanche": "avalanche",
    }.get((platform or "").lower())
