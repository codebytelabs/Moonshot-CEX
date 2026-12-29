"""Diagnostic Beta-Bernoulli Bayesian decay tracker for Moonshot-CEX v10.

Strictly telemetry / diagnostic: never blocks mechanical Trend or Carry sleeves.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

_PRIOR_STRENGTH: float = 10.0
_DECAY: float = 0.985


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class _PriorState:
    sleeve: str
    regime: str
    decayed_wins: float = 0.0
    decayed_losses: float = 0.0
    raw_wins: int = 0
    raw_losses: int = 0
    observations: int = 0
    sum_r: float = 0.0
    sum_r_decayed: float = 0.0
    weight_r_decayed: float = 0.0
    updated_at: str = ""

    def to_dict(self, prior_alpha: float, prior_beta: float) -> dict[str, Any]:
        alpha = prior_alpha + self.decayed_wins
        beta = prior_beta + self.decayed_losses
        denom = alpha + beta
        post_mean = alpha / denom if denom > 0 else 0.5
        post_var = (alpha * beta) / ((denom * denom) * (denom + 1.0)) if denom > 0 else 0.0
        raw_wr = self.raw_wins / self.observations if self.observations > 0 else 0.5
        avg_r = self.sum_r_decayed / self.weight_r_decayed if self.weight_r_decayed > 0 else 0.0
        raw_avg_r = self.sum_r / self.observations if self.observations > 0 else 0.0
        return {
            "sleeve": self.sleeve,
            "regime": self.regime,
            "alpha": round(alpha, 6),
            "beta": round(beta, 6),
            "decayed_wins": round(self.decayed_wins, 6),
            "decayed_losses": round(self.decayed_losses, 6),
            "effective_n": round(self.decayed_wins + self.decayed_losses, 6),
            "observations": self.observations,
            "raw_wins": self.raw_wins,
            "raw_losses": self.raw_losses,
            "raw_win_rate": round(raw_wr, 6),
            "posterior_mean": round(post_mean, 6),
            "posterior_variance": round(post_var, 6),
            "sum_r": round(self.sum_r, 6),
            "sum_r_decayed": round(self.sum_r_decayed, 6),
            "weight_r_decayed": round(self.weight_r_decayed, 6),
            "avg_r": round(avg_r, 6),
            "raw_avg_r": round(raw_avg_r, 6),
            "updated_at": self.updated_at,
            "diagnostic_only": True,
        }


class BayesianDecayTracker:
    """Beta-Bernoulli conjugate prior tracker with exponential decay per (sleeve, regime).

    Diagnostic telemetry only: tracks rolling win rate, posterior mean, and avg R.
    Never blocks or gates validated mechanical Trend or Carry sleeve orders.
    """

    _PRIOR_STRENGTH: float = _PRIOR_STRENGTH
    _DECAY: float = _DECAY
    diagnostic_only: bool = True

    def __init__(
        self,
        prior_strength: float = _PRIOR_STRENGTH,
        decay: float = _DECAY,
        prior_win_rate: float = 0.5,
    ) -> None:
        if prior_strength <= 0:
            raise ValueError(f"prior_strength must be > 0, got {prior_strength}")
        if not (0.0 < decay <= 1.0):
            raise ValueError(f"decay must be in (0, 1], got {decay}")
        if not (0.0 < prior_win_rate < 1.0):
            raise ValueError(f"prior_win_rate must be in (0, 1), got {prior_win_rate}")

        self.prior_strength = float(prior_strength)
        self.decay = float(decay)
        self.prior_win_rate = float(prior_win_rate)
        self._prior_alpha = self.prior_strength * self.prior_win_rate
        self._prior_beta = self.prior_strength * (1.0 - self.prior_win_rate)
        self._states: dict[tuple[str, str], _PriorState] = {}

    def _get_or_create(self, sleeve: str, regime: str) -> _PriorState:
        key = (str(sleeve), str(regime))
        state = self._states.get(key)
        if state is None:
            state = _PriorState(sleeve=key[0], regime=key[1])
            self._states[key] = state
        return state

    def record_outcome(
        self,
        sleeve: str,
        regime: str,
        won: bool,
        r_multiple: float = 0.0,
        ts: str | None = None,
    ) -> dict[str, Any]:
        """Apply exponential decay and update the Beta-Bernoulli posterior for (sleeve, regime)."""
        state = self._get_or_create(sleeve, regime)
        r_val = float(r_multiple)

        state.decayed_wins = state.decayed_wins * self.decay + (1.0 if won else 0.0)
        state.decayed_losses = state.decayed_losses * self.decay + (0.0 if won else 1.0)
        state.observations += 1
        if won:
            state.raw_wins += 1
        else:
            state.raw_losses += 1
        state.sum_r += r_val
        state.sum_r_decayed = state.sum_r_decayed * self.decay + r_val
        state.weight_r_decayed = state.weight_r_decayed * self.decay + 1.0
        state.updated_at = ts or _utc_now_iso()

        return state.to_dict(self._prior_alpha, self._prior_beta)

    def get_prior(self, sleeve: str, regime: str) -> dict[str, Any]:
        """Return diagnostic posterior telemetry for (sleeve, regime)."""
        key = (str(sleeve), str(regime))
        state = self._states.get(key)
        if state is None:
            state = _PriorState(sleeve=key[0], regime=key[1])
        return state.to_dict(self._prior_alpha, self._prior_beta)

    def posterior_mean(self, sleeve: str, regime: str) -> float:
        """Return current posterior win-rate mean for (sleeve, regime)."""
        return float(self.get_prior(sleeve, regime)["posterior_mean"])

    def effective_sample_size(self, sleeve: str, regime: str) -> float:
        """Return exponentially decayed effective observation count for (sleeve, regime)."""
        return float(self.get_prior(sleeve, regime)["effective_n"])

    def summary(self) -> list[dict[str, Any]]:
        """Return telemetry summaries for all tracked (sleeve, regime) pairs."""
        return [
            self._states[key].to_dict(self._prior_alpha, self._prior_beta)
            for key in sorted(self._states)
        ]

    async def load_priors(self, db: Any | None) -> int:
        """Load persisted priors from db.apex_bayesian_priors (no-op if db is None)."""
        if db is None:
            return 0
        collection = db.apex_bayesian_priors
        cursor = collection.find({})
        docs: list[dict[str, Any]]
        if hasattr(cursor, "to_list") and callable(cursor.to_list):
            docs = await cursor.to_list(length=None)
        elif hasattr(cursor, "__aiter__"):
            docs = [doc async for doc in cursor]
        else:
            docs = list(cursor)

        loaded = 0
        for doc in docs:
            sleeve = doc.get("sleeve")
            regime = doc.get("regime")
            if sleeve is None or regime is None:
                continue
            decayed_wins = doc.get("decayed_wins")
            decayed_losses = doc.get("decayed_losses")
            if decayed_wins is None:
                decayed_wins = max(0.0, float(doc.get("alpha", self._prior_alpha)) - self._prior_alpha)
            if decayed_losses is None:
                decayed_losses = max(0.0, float(doc.get("beta", self._prior_beta)) - self._prior_beta)
            key = (str(sleeve), str(regime))
            self._states[key] = _PriorState(
                sleeve=key[0],
                regime=key[1],
                decayed_wins=float(decayed_wins),
                decayed_losses=float(decayed_losses),
                raw_wins=int(doc.get("raw_wins", 0)),
                raw_losses=int(doc.get("raw_losses", 0)),
                observations=int(doc.get("observations", 0)),
                sum_r=float(doc.get("sum_r", 0.0)),
                sum_r_decayed=float(doc.get("sum_r_decayed", 0.0)),
                weight_r_decayed=float(doc.get("weight_r_decayed", 0.0)),
                updated_at=str(doc.get("updated_at", "")),
            )
            loaded += 1
        return loaded

    async def save_prior(self, db: Any | None, sleeve: str, regime: str) -> bool:
        """Persist a single (sleeve, regime) prior into db.apex_bayesian_priors."""
        if db is None:
            return False
        doc = self.get_prior(sleeve, regime)
        doc["prior_strength"] = self.prior_strength
        doc["decay"] = self.decay
        doc["prior_win_rate"] = self.prior_win_rate
        await db.apex_bayesian_priors.update_one(
            {"sleeve": str(sleeve), "regime": str(regime)},
            {"$set": doc},
            upsert=True,
        )
        return True

    async def save_all_priors(self, db: Any | None) -> int:
        """Persist all tracked priors into db.apex_bayesian_priors."""
        if db is None:
            return 0
        saved = 0
        for sleeve, regime in sorted(self._states):
            if await self.save_prior(db, sleeve, regime):
                saved += 1
        return saved
