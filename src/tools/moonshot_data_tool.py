"""
MoonshotDataTool — bridges agent to existing Moonshot-CEX data sources.
Provides --equity, --positions, --regime, --closed_trades, --funding, --oi flags.
"""
from __future__ import annotations

import json
from typing import Any

from loguru import logger

from ..agent.tools import Tool


class MoonshotDataTool(Tool):
    name = "moonshot_data"
    description = (
        "Access live Moonshot-CEX data. "
        "Args: action (equity|positions|regime|closed_trades|funding|oi|recent_trades), "
        "symbol (optional), limit (optional int), days (optional int), strategy (optional)."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["equity", "positions", "regime", "closed_trades", "funding", "oi", "recent_trades"]},
            "symbol": {"type": "string"},
            "limit": {"type": "integer", "default": 10},
            "days": {"type": "integer", "default": 7},
            "strategy": {"type": "string"},
        },
        "required": ["action"],
    }

    def __init__(
        self,
        risk_manager=None,
        position_manager=None,
        bigbrother=None,
        db=None,
    ) -> None:
        self._risk = risk_manager
        self._pm = position_manager
        self._bb = bigbrother
        self._db = db

    async def run(
        self,
        action: str,
        symbol: str = "",
        limit: int = 10,
        days: int = 7,
        strategy: str = "",
    ) -> Any:
        try:
            if action == "equity":
                return self._get_equity()
            elif action == "positions":
                return self._get_positions()
            elif action == "regime":
                return self._get_regime()
            elif action == "recent_trades":
                return await self._get_recent_trades(limit)
            elif action == "closed_trades":
                return await self._get_closed_trades(days=days, strategy=strategy, limit=limit)
            elif action == "funding":
                return {"note": f"Funding data for {symbol} — fetch from exchange API", "symbol": symbol}
            elif action == "oi":
                return {"note": f"OI data for {symbol} — fetch from exchange API", "symbol": symbol}
            else:
                return {"error": f"Unknown action: {action}"}
        except Exception as exc:
            logger.warning(f"[MoonshotDataTool] action={action} failed: {exc}")
            return {"error": str(exc)}

    def _get_equity(self) -> dict:
        if self._risk:
            try:
                return {"equity_usd": self._risk.equity, "available": self._risk.available_cash}
            except Exception:
                pass
        return {"equity_usd": 0.0, "available": 0.0, "note": "RiskManager not available"}

    def _get_positions(self) -> list[dict]:
        if self._pm:
            try:
                positions = self._pm.get_open_positions()
                return [
                    {
                        "symbol": p.symbol,
                        "side": p.side,
                        "amount_usd": getattr(p, "amount_usd", 0),
                        "pnl": getattr(p, "unrealized_pnl", 0),
                        "entry_price": getattr(p, "entry_price", 0),
                    }
                    for p in positions
                ]
            except Exception:
                pass
        return []

    def _get_regime(self) -> dict:
        if self._bb:
            try:
                return {"regime": self._bb.regime, "mode": self._bb.mode}
            except Exception:
                pass
        return {"regime": "unknown", "mode": "unknown"}

    async def _get_recent_trades(self, limit: int) -> list[dict]:
        if self._db:
            try:
                cursor = self._db["trades"].find(
                    {"status": "closed"}, {"_id": 0}
                ).sort("close_time", -1).limit(limit)
                trades = []
                async for t in cursor:
                    trades.append({
                        "symbol": t.get("symbol"),
                        "pnl": t.get("realized_pnl", 0),
                        "exit_reason": t.get("exit_reason"),
                        "setup_type": t.get("setup_type"),
                    })
                wins = sum(1 for t in trades if t["pnl"] > 0)
                return {"trades": trades, "win_rate": wins / len(trades) if trades else 0}
            except Exception as exc:
                return {"error": str(exc)}
        return {"error": "DB not available"}

    async def _get_closed_trades(self, days: int, strategy: str, limit: int) -> list[dict]:
        return await self._get_recent_trades(limit)
