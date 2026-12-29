"""v9.23 — Centralized deferred size adjustments and live playbook gates."""

from __future__ import annotations

from typing import Any, Mapping, Optional


def parse_setup_type_csv(raw: str) -> frozenset[str]:
    return frozenset(s.strip() for s in str(raw or "").split(",") if s.strip())


def apply_deferred_size_adjustments(
    base_size_usd: float,
    setup: Mapping[str, Any],
    cfg: Any,
    *,
    volatile_choppy_gate: bool = False,
    btc_size_scale: float = 1.0,
    direction: str = "long",
    decision: Optional[Mapping[str, Any]] = None,
    is_strategy_signal: bool = False,
    green_tape_rocket: bool = False,
) -> tuple[float, dict[str, float]]:
    """Apply all setup-flag and context multipliers to base notional."""
    size = float(base_size_usd)
    mults: dict[str, float] = {"base": 1.0}
    decision = decision or setup.get("decision") or {}
    waive_halves = bool(
        green_tape_rocket
        and getattr(cfg, "green_tape_waive_half_stacks", True)
        and direction == "long"
    )

    if (
        btc_size_scale < 1.0
        and btc_size_scale > 0
        and direction == "long"
        and not is_strategy_signal
        and not waive_halves
    ):
        effective_btc = float(btc_size_scale)
        q_ta = float(setup.get("ta_score", 0.0))
        q_post = float(decision.get("posterior", 0.0))
        if q_ta >= 65 and q_post >= 0.58:
            effective_btc = min(1.0, btc_size_scale * 1.4)
        mults["btc_scale"] = effective_btc
        size *= effective_btc
    elif waive_halves and btc_size_scale < 1.0 and direction == "long":
        mults["btc_scale_waived"] = 1.0

    swarm_mult = float(setup.get("swarm_size_mult", 1.0) or 1.0)
    if 0 < swarm_mult < 1.0:
        mults["swarm"] = swarm_mult
        size *= swarm_mult

    if volatile_choppy_gate and not waive_halves:
        mults["volatile_choppy"] = 0.5
        size *= 0.5

    if setup.get("confluence_half_size"):
        mults["confluence_half"] = 0.5
        size *= 0.5

    if setup.get("short_live_half_size"):
        short_mult = float(getattr(cfg, "short_size_mult", 0.5))
        mults["short_live"] = short_mult
        size *= short_mult

    if setup.get("posterior_veto_half_size") and not waive_halves:
        mults["posterior_veto_half"] = 0.5
        size *= 0.5
    elif setup.get("posterior_veto_half_size") and waive_halves:
        mults["posterior_veto_waived"] = 1.0

    if setup.get("sideways_vwap_half_size"):
        mults["sideways_vwap_half"] = 0.5
        size *= 0.5

    if setup.get("choppy_pause_bypass_half_size") and not waive_halves:
        mults["choppy_pause_bypass_half"] = 0.5
        size *= 0.5
    elif setup.get("choppy_pause_bypass_half_size") and waive_halves:
        mults["choppy_bypass_waived"] = 1.0

    mults["combined"] = size / base_size_usd if base_size_usd > 0 else 0.0
    return size, mults


def format_size_multipliers(mults: Mapping[str, float]) -> str:
    parts = [f"{k}={v:.2f}" for k, v in mults.items() if k not in ("base", "combined")]
    combined = mults.get("combined", 1.0)
    detail = ", ".join(parts) if parts else "none"
    return f"combined={combined:.2f} ({detail})"


def should_apply_margin_floor(mults: Mapping[str, float]) -> bool:
    """Do not let account-size floor undo explicit de-risking multipliers."""
    return float(mults.get("combined", 1.0) or 1.0) >= 0.999


def is_live_playbook_blocked(
    setup_type: str,
    cfg: Any,
    regime: Optional[str] = None,
) -> bool:
    """Return True when a long setup must not enter live (shadow-only)."""
    st = str(setup_type or "")
    if st in ("synced_holding", "exchange_holding"):
        return False

    reg = str(regime or "").lower()
    if (
        bool(getattr(cfg, "live_sideways_vwap_promoted", False))
        and reg == "sideways"
        and st == "vwap_momentum_breakout"
    ):
        return False

    blocked = parse_setup_type_csv(getattr(cfg, "live_blocked_setup_types", ""))
    allowed = parse_setup_type_csv(getattr(cfg, "live_allowed_setup_types", ""))

    if st in blocked:
        return True
    if allowed and st not in allowed:
        return True
    return False
