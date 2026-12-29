"""Hard filters + pair → DexCandidate."""

from __future__ import annotations

import time
from typing import Any

from dex.config import DexConfig
from dex.models import DexCandidate


def _f(x: Any, default: float = 0.0) -> float:
    try:
        return float(x if x is not None else default)
    except (TypeError, ValueError):
        return default


def pair_to_candidate(p: dict[str, Any], *, source: str = "dexscreener", meta: str = "") -> DexCandidate | None:
    base = p.get("baseToken") or {}
    addr = (base.get("address") or "").strip()
    chain = (p.get("chainId") or "").strip()
    if not addr or not chain:
        return None
    created = p.get("pairCreatedAt")
    age_days = 0.0
    if created:
        age_days = max(0.0, (time.time() * 1000 - float(created)) / 86_400_000)

    tx = p.get("txns") or {}
    h24 = tx.get("h24") or {}
    buys = int(h24.get("buys") or 0)
    sells = int(h24.get("sells") or 0)
    # Public DS rarely exposes makers; fall back to buy-side as trader proxy
    makers = p.get("makers") or p.get("traders") or h24.get("makers")
    try:
        traders = int(makers) if makers is not None else buys
    except (TypeError, ValueError):
        traders = buys
    vol = p.get("volume") or {}
    pc = p.get("priceChange") or {}
    info = p.get("info") or {}
    socials = info.get("socials") or []
    websites = info.get("websites") or []
    has_tw = any((s.get("type") or s.get("platform") or "").lower() in ("twitter", "x") for s in socials)
    has_tg = any((s.get("type") or s.get("platform") or "").lower() == "telegram" for s in socials)

    return DexCandidate(
        chain=chain,
        address=addr,
        symbol=(base.get("symbol") or "?").upper(),
        name=base.get("name") or base.get("symbol") or "?",
        pair_address=p.get("pairAddress") or "",
        dex_id=p.get("dexId") or "",
        price_usd=_f(p.get("priceUsd")),
        market_cap=_f(p.get("marketCap") or p.get("fdv")),
        fdv=_f(p.get("fdv")),
        liquidity_usd=_f((p.get("liquidity") or {}).get("usd")),
        volume_24h=_f(vol.get("h24")),
        volume_h6=_f(vol.get("h6")),
        volume_h1=_f(vol.get("h1")),
        txns_24h=buys + sells,
        buys_24h=buys,
        sells_24h=sells,
        traders_24h=traders,
        price_change_m5=_f(pc.get("m5")),
        price_change_h1=_f(pc.get("h1")),
        price_change_h6=_f(pc.get("h6")),
        price_change_h24=_f(pc.get("h24")),
        age_days=age_days,
        boosts=int((p.get("boosts") or {}).get("active") or 0),
        social_count=len(socials) + len(websites),
        has_twitter=has_tw,
        has_telegram=has_tg,
        has_website=bool(websites),
        meta=meta,
        source=source,
        url=p.get("url") or f"https://dexscreener.com/{chain}/{p.get('pairAddress') or addr}",
        extra={
            "pair": {"dexId": p.get("dexId"), "labels": p.get("labels")},
            "labels": list(p.get("labels") or []),
        },
    )


def passes_hard_filters(c: DexCandidate, cfg: DexConfig) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    if cfg.chains and c.chain not in cfg.chains:
        reasons.append(f"chain_{c.chain}")
    if c.age_days < cfg.min_age_days:
        reasons.append(f"age_{c.age_days:.1f}d")
    if c.liquidity_usd < cfg.min_liquidity_usd:
        reasons.append("liq_low")
    if c.volume_24h < cfg.min_volume_24h:
        reasons.append("vol_low")
    if c.txns_24h < cfg.min_txns_24h:
        reasons.append("txns_low")
    if c.market_cap < cfg.min_mcap or c.market_cap > cfg.max_mcap:
        reasons.append("mcap_band")
    if cfg.require_socials and c.social_count < 1 and not c.has_twitter:
        reasons.append("no_socials")
    return (len(reasons) == 0, reasons)
