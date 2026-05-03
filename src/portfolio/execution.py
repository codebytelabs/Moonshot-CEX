from __future__ import annotations

import time
from typing import Callable, Dict, Optional

from loguru import logger

from .intent import StrategyIntent
from .position import PortfolioPosition, PositionLeg, PositionStatus


class MultiLegExecutionCoordinator:
    def __init__(self, execution_core, price_resolver: Optional[Callable[[str], float]] = None):
        self.execution_core = execution_core
        self.price_resolver = price_resolver

    async def execute_intent(self, intent: StrategyIntent, price_map: Optional[Dict[str, float]] = None) -> PortfolioPosition:
        ok, msg = intent.validate()
        if not ok:
            raise ValueError(msg)

        position = PortfolioPosition(
            strategy_id=intent.strategy_id,
            engine_name=intent.engine_name,
            intent_type=intent.intent_type.value,
            status=PositionStatus.OPENING,
            metadata={"reason": intent.reason, **intent.metadata},
        )

        try:
            for leg in intent.legs:
                price = self._resolve_price(leg.symbol, price_map)
                fill = await self._enter_leg(leg, price)
                filled_price = float(fill.get("filled_price") or price)
                filled_amount = float(fill.get("filled_amount") or 0.0)
                filled_notional = float(fill.get("amount_usd") or filled_price * filled_amount)
                filled_leverage = int(fill.get("leverage") or leg.leverage)
                position.legs.append(
                    PositionLeg(
                        symbol=leg.symbol,
                        side=leg.side,
                        entry_price=filled_price,
                        amount=filled_amount,
                        notional_usd=filled_notional,
                        margin_usd=leg.target_margin_usd or filled_notional / max(filled_leverage, 1),
                        leverage=filled_leverage,
                        hedge_role=leg.hedge_role,
                        exchange_order_ids=[str(fill.get("order_id"))] if fill.get("order_id") else [],
                        status=PositionStatus.OPEN,
                        fees_usd=float(fill.get("fee_usd") or 0.0),
                        metadata=leg.metadata,
                    )
                )

            position.status = PositionStatus.OPEN
            position.opened_at = time.time()
            position.fees_usd = sum(leg.fees_usd for leg in position.legs)
            return position
        except Exception as exc:
            logger.error(f"[MultiLegExecution] intent {intent.strategy_id} failed: {exc}")
            position.status = PositionStatus.FAILED
            position.close_reason = f"entry_failed:{exc}"
            await self.unwind_position(position, price_map, reason="partial_leg_failure")
            raise

    async def unwind_position(
        self,
        position: PortfolioPosition,
        price_map: Optional[Dict[str, float]] = None,
        reason: str = "unwind",
    ) -> PortfolioPosition:
        for leg in position.open_legs():
            try:
                price = self._resolve_price(leg.symbol, price_map)
                fill = await self.execution_core.exit_position(
                    symbol=leg.symbol,
                    amount=leg.amount,
                    price=price,
                    reason=reason,
                    direction=leg.side,
                )
                leg.status = PositionStatus.CLOSED
                leg.closed_at = time.time()
                leg.close_reason = reason
                leg.fees_usd += float(fill.get("fee_usd") or 0.0)
            except Exception as exc:
                leg.status = PositionStatus.FAILED
                leg.close_reason = f"unwind_failed:{exc}"
                position.status = PositionStatus.FAILED
                position.close_reason = "failed_unwind"
                logger.critical(f"[MultiLegExecution] failed unwind for {leg.symbol}: {exc}")
                return position

        position.status = PositionStatus.CLOSED
        position.closed_at = time.time()
        position.close_reason = reason
        position.fees_usd = sum(leg.fees_usd for leg in position.legs)
        return position

    async def _enter_leg(self, leg, price: float) -> dict:
        side = "buy" if leg.side == "long" else "sell"
        try:
            return await self.execution_core.enter_position(
                symbol=leg.symbol,
                side=side,
                amount_usd=leg.target_notional_usd,
                price=price,
                setup_type=leg.metadata.get("setup_type", "portfolio_engine"),
                leverage=leg.leverage,
                direction=leg.side,
            )
        except TypeError:
            return await self.execution_core.enter_position(
                symbol=leg.symbol,
                side=side,
                amount_usd=leg.target_notional_usd,
                price=price,
                setup_type=leg.metadata.get("setup_type", "portfolio_engine"),
            )

    def _resolve_price(self, symbol: str, price_map: Optional[Dict[str, float]]) -> float:
        if price_map and symbol in price_map:
            return float(price_map[symbol])
        if self.price_resolver:
            return float(self.price_resolver(symbol))
        raise ValueError(f"missing price for {symbol}")
