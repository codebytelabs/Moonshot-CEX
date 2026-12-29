"""v9.24+ — Pipeline setup merge with live-playbook slot guard + v9.25 rocket merge."""
from __future__ import annotations

from typing import Any

from src.live_playbook import effective_legacy_slots, is_green_tape_rocket
from src.position_sizing import is_live_playbook_blocked


def _symbols_with_allowed_live_candidates(
    regime_setups: list[dict],
    strategy_setups: list[dict],
    legacy_approved: list[dict],
    cfg: Any,
    current_regime: str,
) -> set[str]:
    allowed: set[str] = set()
    for setup in regime_setups + strategy_setups + legacy_approved:
        sym = setup.get("symbol", "")
        if not sym:
            continue
        if setup.get("direction") != "long":
            continue
        if is_live_playbook_blocked(
            setup.get("setup_type", ""), cfg, regime=current_regime
        ):
            continue
        allowed.add(sym)
    return allowed


def _is_shadow_blocked_long(
    setup: dict, live_gate_active: bool, cfg: Any, current_regime: str
) -> bool:
    return (
        live_gate_active
        and setup.get("direction", "long") == "long"
        and is_live_playbook_blocked(
            setup.get("setup_type", ""), cfg, regime=current_regime
        )
    )


def _should_defer_blocked_long(
    setup: dict,
    allowed_symbols: set[str],
    live_gate_active: bool,
    cfg: Any,
    current_regime: str,
) -> bool:
    if not live_gate_active:
        return False
    if setup.get("direction") != "long":
        return False
    if not is_live_playbook_blocked(
        setup.get("setup_type", ""), cfg, regime=current_regime
    ):
        return False
    sym = setup.get("symbol", "")
    return sym in allowed_symbols


def _claim_setup(
    setup: dict,
    seen_symbols: set[str],
    approved: list[dict],
) -> bool:
    sym = setup.get("symbol", "")
    if not sym or sym in seen_symbols:
        return False
    seen_symbols.add(sym)
    approved.append(setup)
    return True


def merge_pipeline_setups(
    regime_setups: list[dict],
    strategy_setups: list[dict],
    legacy_approved: list[dict],
    *,
    current_regime: str,
    live_gate_active: bool,
    cfg: Any,
    breadth_pct_up5: float = 0.0,
) -> dict:
    """Merge pipelines. v9.25 rocket: legacy pullbacks first on green tape; drop shadow blocked."""
    merge_deferred: list[dict] = []
    shadow_dropped: list[dict] = []
    sideways_vwap_capped: list[dict] = []
    rocket_mode = is_green_tape_rocket(current_regime, breadth_pct_up5, cfg)
    drop_shadow = live_gate_active and bool(
        getattr(cfg, "live_playbook_drop_shadow_from_queue", True)
    )
    sideways_promoted = (
        str(current_regime or "").lower() == "sideways"
        and bool(getattr(cfg, "live_sideways_vwap_promoted", False))
    )
    max_vwap_slots = int(getattr(cfg, "live_sideways_vwap_max_slots", 1))

    allowed_symbols: set[str] = set()
    if live_gate_active and not drop_shadow:
        allowed_symbols = _symbols_with_allowed_live_candidates(
            regime_setups, strategy_setups, legacy_approved, cfg, current_regime
        )

    seen_symbols: set[str] = set()
    approved: list[dict] = []
    legacy_added = 0
    regime_added = 0
    old_added = 0

    legacy_max = effective_legacy_slots(current_regime, breadth_pct_up5, cfg)

    def _add_legacy_pool() -> None:
        nonlocal legacy_added
        for setup in legacy_approved:
            if legacy_added >= legacy_max:
                break
            if _claim_setup(setup, seen_symbols, approved):
                legacy_added += 1

    def _add_regime_pool() -> None:
        nonlocal regime_added
        vwap_added = 0
        for setup in regime_setups:
            sym = setup.get("symbol", "")
            if sym in seen_symbols:
                continue
            setup_type = setup.get("setup_type", "")
            if (
                sideways_promoted
                and setup_type == "vwap_momentum_breakout"
                and vwap_added >= max_vwap_slots
            ):
                sideways_vwap_capped.append(
                    {
                        "symbol": sym,
                        "setup_type": setup_type,
                        "source": "regime",
                    }
                )
                continue
            if drop_shadow and _is_shadow_blocked_long(
                setup, live_gate_active, cfg, current_regime
            ):
                shadow_dropped.append(
                    {
                        "symbol": sym,
                        "setup_type": setup_type,
                        "source": "regime",
                    }
                )
                continue
            if _should_defer_blocked_long(
                setup, allowed_symbols, live_gate_active, cfg, current_regime
            ):
                merge_deferred.append(
                    {
                        "symbol": sym,
                        "setup_type": setup_type,
                        "source": "regime",
                    }
                )
                continue
            if _claim_setup(setup, seen_symbols, approved):
                regime_added += 1
                if sideways_promoted and setup_type == "vwap_momentum_breakout":
                    vwap_added += 1

    def _add_strategy_pool() -> None:
        nonlocal old_added
        for setup in strategy_setups:
            sym = setup.get("symbol", "")
            if sym in seen_symbols:
                continue
            if current_regime == "bear" and setup.get("direction") != "short":
                continue
            if drop_shadow and _is_shadow_blocked_long(
                setup, live_gate_active, cfg, current_regime
            ):
                shadow_dropped.append(
                    {
                        "symbol": sym,
                        "setup_type": setup.get("setup_type", ""),
                        "source": "strategy",
                    }
                )
                continue
            if _should_defer_blocked_long(
                setup, allowed_symbols, live_gate_active, cfg, current_regime
            ):
                merge_deferred.append(
                    {
                        "symbol": sym,
                        "setup_type": setup.get("setup_type", ""),
                        "source": "strategy",
                    }
                )
                continue
            if _claim_setup(setup, seen_symbols, approved):
                old_added += 1

    # v9.25: On green tape, fill pullback legacy slots before regime VWAP noise.
    if rocket_mode:
        _add_legacy_pool()
        _add_regime_pool()
        _add_strategy_pool()
        if legacy_added < legacy_max:
            for setup in legacy_approved:
                if legacy_added >= legacy_max:
                    break
                if _claim_setup(setup, seen_symbols, approved):
                    legacy_added += 1
    else:
        _add_regime_pool()
        _add_strategy_pool()
        legacy_slots = 0
        for setup in legacy_approved:
            if legacy_slots >= legacy_max:
                break
            if _claim_setup(setup, seen_symbols, approved):
                legacy_slots += 1
                legacy_added += 1

    if current_regime == "bear":
        approved = [s for s in approved if s.get("direction") == "short"]
        regime_added = len(approved)
        legacy_added = 0
        old_added = 0

    return {
        "approved": approved,
        "trace": {
            "merge_deferred_for_allowed_alt": merge_deferred,
            "shadow_dropped_from_queue": shadow_dropped,
            "sideways_vwap_slot_capped": sideways_vwap_capped,
            "rocket_mode": rocket_mode,
            "regime_added": regime_added,
            "old_added": old_added,
            "legacy_slots": legacy_added,
        },
    }
