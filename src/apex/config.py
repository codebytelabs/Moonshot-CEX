"""Typed configuration and risk profiles for Moonshot-CEX v10 (Apex Crypto)."""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass
from typing import Any, Mapping

CORE_MAJORS: tuple[str, ...] = (
    "BTCUSDT",
    "ETHUSDT",
    "SOLUSDT",
    "BNBUSDT",
    "XRPUSDT",
)

CARRY_UNIVERSE_20: tuple[str, ...] = (
    "BTCUSDT",
    "ETHUSDT",
    "SOLUSDT",
    "BNBUSDT",
    "XRPUSDT",
    "DOGEUSDT",
    "ADAUSDT",
    "AVAXUSDT",
    "LINKUSDT",
    "SUIUSDT",
    "DOTUSDT",
    "LTCUSDT",
    "BCHUSDT",
    "UNIUSDT",
    "AAVEUSDT",
    "NEARUSDT",
    "APTUSDT",
    "ARBUSDT",
    "OPUSDT",
    "TRXUSDT",
)

VALID_TREND_MODES: tuple[str, ...] = (
    "dual_momentum_top2",
    "donchian_dual_mom_hybrid",
    "blended_donchian",
)

VALID_EXECUTION_MODES: tuple[str, ...] = ("paper", "live")


@dataclass(frozen=True)
class ProfileSpec:
    """Preset risk/return profile for Apex Crypto."""

    name: str
    vol_target: float
    trend_mode: str
    carry_capital_eff: float
    dd_step1: float
    dd_step2: float


PROFILE_PRESETS: dict[str, ProfileSpec] = {
    "shield": ProfileSpec(
        name="shield",
        vol_target=0.25,
        trend_mode="dual_momentum_top2",
        carry_capital_eff=0.50,
        dd_step1=-0.07,
        dd_step2=-0.12,
    ),
    "balanced": ProfileSpec(
        name="balanced",
        vol_target=0.35,
        trend_mode="dual_momentum_top2",
        carry_capital_eff=0.50,
        dd_step1=-0.09,
        dd_step2=-0.15,
    ),
    "growth": ProfileSpec(
        name="growth",
        vol_target=0.50,
        trend_mode="dual_momentum_top2",
        carry_capital_eff=0.50,
        dd_step1=-0.12,
        dd_step2=-0.20,
    ),
}


def _parse_bool(raw: str | None, default: bool = False) -> bool:
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class ApexConfig:
    """Immutable runtime configuration for Moonshot-CEX v10 (Apex Crypto)."""

    profile: str = "balanced"
    vol_target: float = 0.35
    trend_mode: str = "dual_momentum_top2"
    carry_capital_eff: float = 0.50
    dd_step1: float = -0.09
    dd_step2: float = -0.15
    dd_mult_l1: float = 0.70
    dd_mult_l2: float = 0.40
    max_single_weight: float = 0.40
    hysteresis_band: float = 0.06
    min_order_usd: float = 15.0

    # Carry sleeve thresholds
    carry_max_slots: int = 5
    carry_entry_apr_24h: float = 0.095
    carry_entry_apr_72h: float = 0.0855
    carry_exit_apr_72h: float = 0.005
    carry_emergency_rate_8h: float = -0.0002
    carry_swap_buffer_apr: float = 0.12
    carry_min_hold_epochs: int = 9
    carry_min_oi_usd: float = 25_000_000.0
    carry_min_basis_bps: float = 0.0

    # Universes
    core_majors: tuple[str, ...] = CORE_MAJORS
    carry_universe: tuple[str, ...] = CARRY_UNIVERSE_20

    # Execution & safety (double-locked live default OFF)
    execution_mode: str = "paper"
    live_armed: bool = False
    starting_equity_usd: float = 10_000.0
    maker_fee_bps: float = 2.0
    taker_fee_bps: float = 5.0
    slippage_bps: float = 5.0
    spot_cost_bps_side: float = 12.0
    perp_cost_bps_side: float = 10.0
    nav_tieout_tolerance_usd: float = 0.05

    # Infrastructure
    mongo_uri: str = "mongodb://127.0.0.1:27017"
    mongo_db: str = "moonshot_cex_apex"
    api_host: str = "127.0.0.1"
    api_port: int = 8003
    shadow_adaptive_6h: bool = True

    def __post_init__(self) -> None:
        if self.profile not in PROFILE_PRESETS:
            raise ValueError(
                f"Unknown APEX_PROFILE '{self.profile}'. "
                f"Expected one of {tuple(PROFILE_PRESETS)}."
            )
        if self.trend_mode not in VALID_TREND_MODES:
            raise ValueError(
                f"Unknown APEX_TREND_MODE '{self.trend_mode}'. "
                f"Expected one of {VALID_TREND_MODES}."
            )
        if self.execution_mode not in VALID_EXECUTION_MODES:
            raise ValueError(
                f"Unknown APEX_EXECUTION_MODE '{self.execution_mode}'. "
                f"Expected one of {VALID_EXECUTION_MODES}."
            )
        if self.vol_target <= 0:
            raise ValueError(f"vol_target must be > 0, got {self.vol_target}")
        if not (self.dd_step2 < self.dd_step1 < 0):
            raise ValueError(
                f"Expected dd_step2 < dd_step1 < 0, got ({self.dd_step2}, {self.dd_step1})"
            )

    def is_live_unlocked(self) -> bool:
        """True only when BOTH execution_mode=='live' AND live_armed is True."""
        return self.execution_mode == "live" and self.live_armed is True

    def require_live_unlocked(self) -> None:
        """Raise PermissionError unless live execution is explicitly double-unlocked."""
        if not self.is_live_unlocked():
            raise PermissionError(
                "Live execution is locked: requires BOTH "
                "APEX_EXECUTION_MODE=live AND APEX_LIVE_ARMED=true."
            )

    def to_dict(self) -> dict[str, Any]:
        """Serialize configuration to a JSON-compatible dictionary."""
        data = asdict(self)
        data["core_majors"] = list(self.core_majors)
        data["carry_universe"] = list(self.carry_universe)
        data["live_unlocked"] = self.is_live_unlocked()
        return data

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "ApexConfig":
        """Build ApexConfig from environment variables with safe paper defaults."""
        source = os.environ if env is None else env

        profile_name = source.get("APEX_PROFILE", "balanced").strip().lower()
        if profile_name not in PROFILE_PRESETS:
            raise ValueError(
                f"Unknown APEX_PROFILE '{profile_name}'. "
                f"Expected one of {tuple(PROFILE_PRESETS)}."
            )
        preset = PROFILE_PRESETS[profile_name]

        trend_mode = source.get("APEX_TREND_MODE", preset.trend_mode).strip().lower()
        execution_mode = source.get("APEX_EXECUTION_MODE", "paper").strip().lower()
        live_armed = _parse_bool(source.get("APEX_LIVE_ARMED"), default=False)

        vol_target = float(source.get("APEX_VOL_TARGET", str(preset.vol_target)))
        starting_equity_usd = float(source.get("APEX_STARTING_EQUITY_USD", "10000.0"))
        hysteresis_band = float(source.get("APEX_HYSTERESIS_BAND", "0.06"))
        min_order_usd = float(source.get("APEX_MIN_ORDER_USD", "15.0"))
        api_port = int(source.get("APEX_API_PORT", "8003"))

        return cls(
            profile=preset.name,
            vol_target=vol_target,
            trend_mode=trend_mode,
            carry_capital_eff=preset.carry_capital_eff,
            dd_step1=preset.dd_step1,
            dd_step2=preset.dd_step2,
            hysteresis_band=hysteresis_band,
            min_order_usd=min_order_usd,
            execution_mode=execution_mode,
            live_armed=live_armed,
            starting_equity_usd=starting_equity_usd,
            mongo_uri=source.get("APEX_MONGO_URI", "mongodb://127.0.0.1:27017").strip(),
            mongo_db=source.get("APEX_MONGO_DB", "moonshot_cex_apex").strip(),
            api_host=source.get("APEX_API_HOST", "127.0.0.1").strip(),
            api_port=api_port,
        )
