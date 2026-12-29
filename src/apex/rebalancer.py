"""Low-turnover hysteresis drift-band rebalancer for Moonshot-CEX v10 (Apex Crypto)."""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from src.apex.models import MarketQuote, OrderIntent

_EPS = 1e-9


def plan_trend_rebalance(
    current_weights: Mapping[str, float],
    target_weights: Mapping[str, float],
    equity_usd: float,
    hysteresis_band: float = 0.06,
    min_order_usd: float = 15.0,
) -> list[OrderIntent]:
    """Emit drift-gated rebalance intents with SELL orders strictly before BUY orders.

    Rules:
      - Skip symbol if ``abs(target - current) <= hysteresis_band`` UNLESS it is a
        full exit (``target == 0.0 and current > 0.0``).
      - Skip order if notional delta ``< min_order_usd``.
      - Always order all ``SELL`` intents before any ``BUY`` intent so cash is freed
        before deploying buys.
    """
    eq = float(equity_usd)
    band = float(hysteresis_band)
    min_usd = float(min_order_usd)
    if not math.isfinite(eq) or eq <= 0.0:
        return []
    if band < 0.0:
        raise ValueError(f"hysteresis_band must be >= 0, got {hysteresis_band}")
    if min_usd < 0.0:
        raise ValueError(f"min_order_usd must be >= 0, got {min_order_usd}")

    sells: list[OrderIntent] = []
    buys: list[OrderIntent] = []

    all_symbols = sorted(set(current_weights.keys()) | set(target_weights.keys()))
    for sym in all_symbols:
        cur_w = float(current_weights.get(sym, 0.0))
        tgt_w = float(target_weights.get(sym, 0.0))
        delta_w = tgt_w - cur_w
        is_full_exit = tgt_w == 0.0 and cur_w > 0.0

        if not is_full_exit and abs(delta_w) <= band + 1e-12:
            continue

        notional_usd = abs(delta_w) * eq
        if notional_usd < min_usd - _EPS:
            continue

        if delta_w < 0.0:
            sells.append(
                OrderIntent(
                    symbol=sym,
                    side="SELL",
                    leg="spot",
                    qty=0.0,
                    notional_usd=notional_usd,
                    order_type="limit_maker",
                    reason="full_exit" if is_full_exit else "trend_rebalance",
                    reduce_only=is_full_exit,
                )
            )
        elif delta_w > 0.0:
            buys.append(
                OrderIntent(
                    symbol=sym,
                    side="BUY",
                    leg="spot",
                    qty=0.0,
                    notional_usd=notional_usd,
                    order_type="limit_maker",
                    reason="trend_rebalance",
                    reduce_only=False,
                )
            )

    # Deterministic order: largest notional first within sells, then within buys.
    sells.sort(key=lambda i: (-i.notional_usd, i.symbol))
    buys.sort(key=lambda i: (-i.notional_usd, i.symbol))
    return sells + buys


def execute_rebalance_plan(
    broker: Any,
    intents: Sequence[OrderIntent],
    quotes: Mapping[str, MarketQuote],
    dry_run: bool = False,
    run_id: str | None = None,
    prefer_maker: bool = True,
) -> dict[str, Any]:
    """Execute planned rebalance intents idempotently with sells strictly before buys."""
    ordered = [i for i in intents if i.side.upper() == "SELL"] + [
        i for i in intents if i.side.upper() == "BUY"
    ]
    planned_dicts = [intent.to_dict() for intent in ordered]
    planned_turnover = sum(float(i.notional_usd) for i in ordered)

    if dry_run:
        return {
            "run_id": run_id,
            "dry_run": True,
            "skipped_duplicate": False,
            "status": "dry_run",
            "planned_intents": planned_dicts,
            "executed_fills": [],
            "skipped": [],
            "turnover_usd": planned_turnover,
            "total_fees_usd": 0.0,
        }

    executed_map: dict[str, dict[str, Any]] | None = getattr(broker, "_executed_run_ids", None)
    if run_id is not None and executed_map is not None and run_id in executed_map:
        prev = executed_map[run_id]
        return {
            **prev,
            "skipped_duplicate": True,
            "status": "duplicate",
        }

    executed_fills: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    total_turnover = 0.0
    total_fees = 0.0

    for intent in ordered:
        quote = quotes.get(intent.symbol)
        if quote is None:
            skipped.append({"symbol": intent.symbol, "side": intent.side, "reason": "missing_quote"})
            continue

        side = intent.side.strip().upper()
        notional = float(intent.notional_usd)

        # Avoid failing a valid 100%-invested BUY purely due to fees when cash is tight.
        if side == "BUY" and hasattr(broker, "cash_usd"):
            fee_bps = (
                getattr(broker, "spot_maker_fee_bps", 0.0)
                if prefer_maker
                else getattr(broker, "spot_taker_fee_bps", 0.0)
            )
            max_buy_notional = float(broker.cash_usd) / (1.0 + float(fee_bps) / 10_000.0)
            if max_buy_notional < notional:
                notional = max(0.0, max_buy_notional)
            min_usd = float(getattr(getattr(broker, "cfg", None), "min_order_usd", 15.0))
            if notional < min_usd - _EPS:
                skipped.append({"symbol": intent.symbol, "side": side, "reason": "insufficient_cash"})
                continue

        client_oid = f"{run_id}:{intent.symbol}:{side}" if run_id else intent.client_order_id
        fill = broker.execute_spot_order(
            symbol=intent.symbol,
            side=side,
            notional_usd=notional,
            quote=quote,
            prefer_maker=prefer_maker,
            reason=intent.reason or "trend_rebalance",
            reduce_only=intent.reduce_only,
            client_order_id=client_oid,
        )
        executed_fills.append(fill.to_dict())
        total_turnover += float(fill.notional_usd)
        total_fees += float(fill.fee_usd)

    result: dict[str, Any] = {
        "run_id": run_id,
        "dry_run": False,
        "skipped_duplicate": False,
        "status": "executed",
        "planned_intents": planned_dicts,
        "executed_fills": executed_fills,
        "skipped": skipped,
        "turnover_usd": total_turnover,
        "total_fees_usd": total_fees,
    }
    if run_id is not None and executed_map is not None:
        executed_map[run_id] = result
    return result


class HysteresisRebalancer:
    """Object-oriented wrapper around plan_trend_rebalance and execute_rebalance_plan."""

    def __init__(self, hysteresis_band: float = 0.06, min_order_usd: float = 15.0) -> None:
        self.hysteresis_band = float(hysteresis_band)
        self.min_order_usd = float(min_order_usd)

    def plan(
        self,
        current_weights: Mapping[str, float],
        target_weights: Mapping[str, float],
        equity_usd: float,
    ) -> list[OrderIntent]:
        return plan_trend_rebalance(
            current_weights=current_weights,
            target_weights=target_weights,
            equity_usd=equity_usd,
            hysteresis_band=self.hysteresis_band,
            min_order_usd=self.min_order_usd,
        )

    def execute(
        self,
        broker: Any,
        intents: Sequence[OrderIntent],
        quotes: Mapping[str, MarketQuote],
        dry_run: bool = False,
        run_id: str | None = None,
        prefer_maker: bool = True,
    ) -> dict[str, Any]:
        return execute_rebalance_plan(
            broker=broker,
            intents=intents,
            quotes=quotes,
            dry_run=dry_run,
            run_id=run_id,
            prefer_maker=prefer_maker,
        )
