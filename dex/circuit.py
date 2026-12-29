"""Daily loss circuit breaker — pause entries, keep exits."""

from __future__ import annotations

from datetime import date
from typing import Any

from loguru import logger

from dex.config import DexConfig
from dex.store import DexStore


def check_daily_loss(store: DexStore, cfg: DexConfig, equity: float) -> dict[str, Any]:
    """Update day open; return {paused, day_pnl_pct, day_open}."""
    today = date.today().isoformat()
    day_key = store.get_meta("day_open_date", "")
    day_open = float(store.get_meta("day_open_equity", "0") or 0)
    if day_key != today or day_open <= 0:
        store.set_meta("day_open_date", today)
        store.set_meta("day_open_equity", f"{equity:.6f}")
        store.set_meta("daily_loss_paused", "0")
        day_open = equity
        day_key = today

    pnl_pct = (equity / day_open - 1.0) if day_open > 0 else 0.0
    paused = pnl_pct <= -abs(cfg.daily_max_loss_pct)
    if paused and store.get_meta("daily_loss_paused") != "1":
        store.set_meta("daily_loss_paused", "1")
        logger.warning(
            f"[dex.circuit] daily loss kill: equity=${equity:.2f} "
            f"open=${day_open:.2f} pnl={pnl_pct:.1%} (cap={cfg.daily_max_loss_pct:.0%})"
        )
    elif not paused:
        store.set_meta("daily_loss_paused", "0")

    return {
        "paused": paused or store.get_meta("daily_loss_paused") == "1",
        "day_pnl_pct": round(pnl_pct, 4),
        "day_open": round(day_open, 2),
        "date": day_key,
    }
