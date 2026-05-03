from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CostModel:
    taker_fee_bps: float = 5.0
    maker_fee_bps: float = 2.0
    slippage_bps: float = 8.0
    spread_bps: float = 4.0
    failed_order_bps: float = 1.0
    stress_multiplier: float = 1.0

    def entry_exit_cost_usd(self, notional_usd: float, maker: bool = False) -> float:
        fee_bps = self.maker_fee_bps if maker else self.taker_fee_bps
        one_way_bps = (fee_bps + self.slippage_bps + self.spread_bps / 2) * self.stress_multiplier
        return abs(notional_usd) * (2 * one_way_bps) / 10_000

    def one_way_cost_usd(self, notional_usd: float, maker: bool = False) -> float:
        fee_bps = self.maker_fee_bps if maker else self.taker_fee_bps
        bps = (fee_bps + self.slippage_bps + self.spread_bps / 2) * self.stress_multiplier
        return abs(notional_usd) * bps / 10_000

    def funding_payment_usd(self, notional_usd: float, funding_rate: float, side: str) -> float:
        signed = abs(notional_usd) * funding_rate
        return signed if side == "short" else -signed

    def stressed(self, multiplier: float) -> "CostModel":
        return CostModel(
            taker_fee_bps=self.taker_fee_bps,
            maker_fee_bps=self.maker_fee_bps,
            slippage_bps=self.slippage_bps,
            spread_bps=self.spread_bps,
            failed_order_bps=self.failed_order_bps,
            stress_multiplier=multiplier,
        )
