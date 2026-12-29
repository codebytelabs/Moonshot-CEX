"""TradFi / stock perp symbol filter — shared across ranking and entry gates."""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.config import Settings


def tradfi_blocklist(cfg: "Settings") -> frozenset[str]:
    raw = str(getattr(cfg, "tradfi_symbol_blocklist", "") or "")
    return frozenset(s.strip().upper() for s in raw.split(",") if s.strip())


def symbol_base(symbol: str) -> str:
    if not symbol:
        return ""
    return symbol.split("/")[0].split(":")[0].upper()


def is_tradfi_blocked_symbol(symbol: str, cfg: "Settings | None" = None) -> bool:
    """True when symbol is a Binance TradFi/stock perp (requires agreement)."""
    from src.config import get_settings

    cfg = cfg or get_settings()
    return symbol_base(symbol) in tradfi_blocklist(cfg)
