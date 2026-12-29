"""Domain models for MoonshotDEX."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class DexCandidate:
    chain: str
    address: str
    symbol: str
    name: str
    pair_address: str = ""
    dex_id: str = ""
    price_usd: float = 0.0
    market_cap: float = 0.0
    fdv: float = 0.0
    liquidity_usd: float = 0.0
    volume_24h: float = 0.0
    volume_h6: float = 0.0
    volume_h1: float = 0.0
    txns_24h: int = 0
    buys_24h: int = 0
    sells_24h: int = 0
    traders_24h: int = 0  # DS makers if present; else buy-side activity proxy
    price_change_m5: float = 0.0
    price_change_h1: float = 0.0
    price_change_h6: float = 0.0
    price_change_h24: float = 0.0
    age_days: float = 0.0
    boosts: int = 0
    social_count: int = 0
    has_twitter: bool = False
    has_telegram: bool = False
    has_website: bool = False
    meta: str = ""
    source: str = "dexscreener"
    url: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def coin_id(self) -> str:
        return f"{self.chain}:{self.address.lower()}"


@dataclass
class GateResult:
    passed: bool
    reasons: list[str] = field(default_factory=list)
    checks: dict[str, Any] = field(default_factory=dict)

    def fail(self, reason: str) -> GateResult:
        self.passed = False
        self.reasons.append(reason)
        return self


@dataclass
class ScoreBreakdown:
    momentum: float = 0.0
    liquidity: float = 0.0
    room: float = 0.0  # mcap sweet spot / upside room
    social: float = 0.0
    safety: float = 0.0
    narrative: float = 0.0
    composite: float = 0.0
    potential: float = 0.0
    details: dict[str, Any] = field(default_factory=dict)

    def compute(self) -> float:
        # Fallback — score_candidate sets potential/composite directly
        self.composite = self.potential * 0.72 + self.safety * 0.28
        return self.composite


@dataclass
class RankedGem:
    candidate: DexCandidate
    gate: GateResult
    score: ScoreBreakdown
    ranked_at: str = field(default_factory=utc_now)

    def to_desk_row(self) -> dict[str, Any]:
        c, s = self.candidate, self.score
        return {
            "symbol": c.symbol,
            "name": c.name,
            "chain": c.chain,
            "address": c.address,
            "pair_address": c.pair_address,
            "dex_id": c.dex_id,
            "url": c.url,
            "price_usd": c.price_usd,
            "composite": round(s.composite, 1),
            "potential": round(s.potential, 1),
            "momentum": round(s.momentum, 1),
            "liquidity": round(s.liquidity, 1),
            "room": round(s.room, 1),
            "social": round(s.social, 1),
            "safety": round(s.safety, 1),
            "narrative": round(s.narrative, 1),
            "market_cap": c.market_cap,
            "fdv": c.fdv,
            "liquidity_usd": c.liquidity_usd,
            "volume_24h": c.volume_24h,
            "volume_h6": c.volume_h6,
            "volume_h1": c.volume_h1,
            "txns_24h": c.txns_24h,
            "buys_24h": c.buys_24h,
            "sells_24h": c.sells_24h,
            "traders_24h": c.traders_24h or c.buys_24h,
            "alpha": (s.details or {}).get("alpha"),
            "age_days": round(c.age_days, 1),
            "price_change_m5": c.price_change_m5,
            "price_change_h1": c.price_change_h1,
            "price_change_h6": c.price_change_h6,
            "price_change_h24": c.price_change_h24,
            "boosts": c.boosts,
            "meta": c.meta,
            "source": c.source,
            "has_twitter": c.has_twitter,
            "has_telegram": c.has_telegram,
            "has_website": c.has_website,
            "social_count": c.social_count,
            "vol_mcap_pct": (c.extra.get("quality") or {}).get("vol_mcap_pct"),
            "vol_h6_share": (c.extra.get("quality") or {}).get("vol_h6_share"),
            "source": c.source,
            "cg_trending_rank": c.extra.get("cg_trending_rank"),
            "gate_passed": self.gate.passed,
            "gate_reasons": list(self.gate.reasons),
            "venue": "dex",
            "tradeable": self.gate.passed and s.composite >= 58 and "goplus_unavailable" not in self.gate.reasons
            and "honeypot" not in " ".join(self.gate.reasons),
        }


@dataclass
class Holding:
    coin_id: str
    symbol: str
    chain: str
    address: str
    qty: float
    cost_usd: float
    entry_price: float
    mark: float = 0.0
    peak_price: float = 0.0
    trail_armed: bool = False
    tp1_done: bool = False
    tp2_done: bool = False
    entry_composite: float = 0.0
    entry_potential: float = 0.0
    entry_safety: float = 0.0
    pair_address: str = ""
    opened_at: str = field(default_factory=utc_now)
    original_qty: float = 0.0  # for TP fractions vs entry size

    @property
    def market_usd(self) -> float:
        return self.qty * self.mark

    @property
    def pnl_pct(self) -> float:
        if self.entry_price <= 0:
            return 0.0
        return (self.mark / self.entry_price) - 1.0

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["market_usd"] = round(self.market_usd, 2)
        d["pnl_pct"] = round(self.pnl_pct * 100, 2)
        return d
