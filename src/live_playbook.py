"""v9.25 — Green-tape rocket mode + live playbook queue helpers."""

from __future__ import annotations

from typing import Any, Optional

from src.position_sizing import is_live_playbook_blocked


def is_green_tape_rocket(regime: str, breadth_pct_up5: float, cfg: Any) -> bool:
    """Bull + breadth = participate mode (still pullback-only live)."""
    if not bool(getattr(cfg, "green_tape_rocket_enabled", True)):
        return False
    if str(regime or "").lower() != "bull":
        return False
    return float(breadth_pct_up5 or 0.0) >= float(
        getattr(cfg, "green_tape_min_breadth_pct", 15.0)
    )


def effective_legacy_slots(regime: str, breadth_pct_up5: float, cfg: Any) -> int:
    """More legacy pullback slots on green tape; zero in bear."""
    if str(regime or "").lower() == "bear":
        return 0
    if is_green_tape_rocket(regime, breadth_pct_up5, cfg):
        return int(getattr(cfg, "green_tape_legacy_slots", 4))
    return int(getattr(cfg, "live_allowed_legacy_slots", 2))


def filter_shadow_blocked_from_queue(
    approved: list[dict],
    cfg: Any,
    regime: Optional[str] = None,
) -> tuple[list[dict], list[dict]]:
    """Remove live-blocked longs before sizing — do not waste cycle on dead signals."""
    if not bool(getattr(cfg, "live_bad_family_shadow_only", False)):
        return approved, []
    if not bool(getattr(cfg, "live_playbook_drop_shadow_from_queue", True)):
        return approved, []

    kept: list[dict] = []
    dropped: list[dict] = []
    for setup in approved:
        if (
            setup.get("direction", "long") == "long"
            and is_live_playbook_blocked(
                setup.get("setup_type", ""), cfg, regime=regime
            )
        ):
            dropped.append(setup)
        else:
            kept.append(setup)
    return kept, dropped


def passes_directional_funding_gate(
    direction: str,
    funding_rate_8h: float,
    max_apr: float,
) -> bool:
    """Long: block only when paying positive funding. Short: block when receiving negative."""
    threshold = float(max_apr) / (3 * 365)
    fr = float(funding_rate_8h or 0.0)
    if direction == "short":
        return fr >= -threshold
    return fr <= threshold
