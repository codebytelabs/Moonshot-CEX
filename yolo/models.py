"""Domain models for YOLO pipeline."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class Candidate:
    coin_id: str
    symbol: str
    name: str
    category: str = "unknown"
    market_cap: float = 0.0
    volume_24h: float = 0.0
    price: float = 0.0
    price_change_24h: float = 0.0
    price_change_7d: float = 0.0
    platforms: dict[str, str] = field(default_factory=dict)  # platform → contract
    source: str = "coingecko"
    trending_rank: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def primary_contract(self) -> tuple[str, str] | None:
        """Return (platform, address) preferring eth/bsc/base/sol."""
        prefer = (
            "ethereum",
            "binance-smart-chain",
            "base",
            "solana",
            "arbitrum-one",
            "polygon-pos",
        )
        for p in prefer:
            addr = self.platforms.get(p)
            if addr:
                return p, addr
        for p, addr in self.platforms.items():
            if addr:
                return p, addr
        return None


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
    onchain: float = 0.0
    narrative: float = 0.0
    fundamentals: float = 0.0
    liquidity_depth: float = 0.0
    quality: float = 0.0  # five-pillar survivability
    potential: float = 0.0  # asymmetric upside / gem room
    composite: float = 0.0  # book score: 0.55·Q + 0.45·P
    details: dict[str, Any] = field(default_factory=dict)

    def compute(self) -> float:
        self.quality = (
            self.momentum * 0.25
            + self.onchain * 0.20
            + self.narrative * 0.20
            + self.fundamentals * 0.20
            + self.liquidity_depth * 0.15
        )
        # Research Desk ranks by potential; book / PM uses blended composite
        self.composite = self.quality * 0.55 + self.potential * 0.45
        return self.composite

    @property
    def gem_rank(self) -> float:
        """Research ranking: overweight asymmetric potential, keep quality floor weight."""
        return self.quality * 0.35 + self.potential * 0.65


@dataclass
class RankedAsset:
    candidate: Candidate
    gate: GateResult
    score: ScoreBreakdown
    ranked_at: str = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, Any]:
        return {
            "coin_id": self.candidate.coin_id,
            "symbol": self.candidate.symbol,
            "name": self.candidate.name,
            "category": self.candidate.category,
            "price": self.candidate.price,
            "market_cap": self.candidate.market_cap,
            "volume_24h": self.candidate.volume_24h,
            "source": self.candidate.source,
            "venue": self.candidate.extra.get("venue")
            or ("alpha" if self.candidate.source == "binance_alpha" else "spot"),
            "chain": self.candidate.extra.get("chain"),
            "alpha_symbol": self.candidate.extra.get("alpha_symbol"),
            "cex_coin": self.candidate.extra.get("cex_coin"),
            "spot_executable": self.candidate.extra.get("spot_executable", True),
            "alpha_only": self.candidate.extra.get("alpha_only", False),
            "composite": round(self.score.composite, 2),
            "quality": round(self.score.quality, 2),
            "potential": round(self.score.potential, 2),
            "gem_rank": round(self.score.gem_rank, 2),
            "free_heat": (self.score.details or {}).get("free_heat"),
            "fear_greed": (self.score.details or {}).get("fear_greed"),
            "momentum": round(self.score.momentum, 2),
            "onchain": round(self.score.onchain, 2),
            "narrative": round(self.score.narrative, 2),
            "fundamentals": round(self.score.fundamentals, 2),
            "liquidity_depth": round(self.score.liquidity_depth, 2),
            "gate_passed": self.gate.passed,
            "gate_reasons": self.gate.reasons,
            "ranked_at": self.ranked_at,
        }


@dataclass
class BasketSlot:
    coin_id: str
    symbol: str
    name: str
    tier: str  # core | growth | exploratory
    category: str
    weight_pct: float
    notional_usd: float
    composite: float
    price: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Basket:
    equity_usd: float
    slots: list[BasketSlot]
    built_at: str = field(default_factory=utc_now)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "equity_usd": self.equity_usd,
            "built_at": self.built_at,
            "notes": self.notes,
            "slots": [s.to_dict() for s in self.slots],
            "total_weight": round(sum(s.weight_pct for s in self.slots), 4),
        }
