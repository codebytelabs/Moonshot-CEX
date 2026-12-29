"""Portfolio manager — rate, cut-loss, rotate capital into higher conviction."""

from __future__ import annotations

from loguru import logger

from yolo.actions import Action, rate_holding
from yolo.config import YoloConfig
from yolo.ledger import Holding, Ledger, OrderIntent
from yolo.models import Basket, RankedAsset


# Cut-loss floors by tier (pnl_pct)
CUT_LOSS = {"core": -25.0, "growth": -20.0, "exploratory": -30.0}


def manage_portfolio(
    *,
    cfg: YoloConfig,
    ledger: Ledger,
    ranked: list[RankedAsset],
    basket: Basket,
    executor=None,
) -> dict:
    ledger.bootstrap_cash(cfg.equity_usd)
    by_id = {r.candidate.coin_id: r for r in ranked}
    target = {s.coin_id: s for s in basket.slots}

    holdings = ledger.list_holdings()
    cash = ledger.get_cash()

    # Mark-to-market holdings from ranked prices
    equity_positions = 0.0
    rated: list[Holding] = []
    for h in holdings:
        r = by_id.get(h.coin_id)
        if r and r.candidate.price > 0:
            h.mark = r.candidate.price
            h.composite = r.score.composite
            h.market_usd = h.qty * h.mark
            if h.avg_entry > 0:
                h.pnl_pct = (h.mark / h.avg_entry - 1.0) * 100.0
        equity_positions += h.market_usd
        rated.append(h)

    equity = cash + equity_positions
    if equity <= 0:
        equity = cfg.equity_usd

    for h in rated:
        h.weight_pct = h.market_usd / equity if equity else 0.0
        tgt = target.get(h.coin_id)
        target_w = tgt.weight_pct if tgt else 0.0
        r = by_id.get(h.coin_id)
        gate_ok = True if r is None else r.gate.passed
        composite = h.composite if h.composite else (r.score.composite if r else 0.0)
        cut = CUT_LOSS.get(h.tier, -20.0)
        action, reason = rate_holding(
            composite=composite,
            gate_passed=gate_ok,
            threshold=cfg.composite_threshold,
            pnl_pct=h.pnl_pct,
            target_weight=target_w,
            current_weight=h.weight_pct,
            cut_loss_pct=cut,
            is_held=True,
            gem_rank=r.score.gem_rank if r else None,
            potential=r.score.potential if r else None,
            rocket_mode=cfg.rocket_mode,
        )
        # Dropped from rocket/target basket → rotate out (rocket: always; else soft)
        if h.coin_id not in target and action == Action.HOLD:
            if cfg.rocket_mode or composite < cfg.composite_threshold + 5:
                action, reason = Action.SELL, "not_in_target_basket"
        h.action = action.value
        h.action_reason = reason
        h.composite = composite
        ledger.upsert_holding(h)

    # Rate target names not held
    watch: list[dict] = []
    for slot in basket.slots:
        if any(h.coin_id == slot.coin_id for h in rated):
            continue
        r = by_id.get(slot.coin_id)
        if not r or not r.gate.passed:
            continue
        action, reason = rate_holding(
            composite=r.score.composite,
            gate_passed=True,
            threshold=cfg.composite_threshold,
            pnl_pct=None,
            target_weight=slot.weight_pct,
            current_weight=0.0,
            cut_loss_pct=-100.0,
            is_held=False,
            gem_rank=r.score.gem_rank,
            potential=r.score.potential,
            rocket_mode=cfg.rocket_mode,
        )
        watch.append(
            {
                "coin_id": slot.coin_id,
                "symbol": slot.symbol,
                "name": slot.name,
                "composite": round(r.score.composite, 2),
                "quality": round(r.score.quality, 2),
                "potential": round(r.score.potential, 2),
                "gem_rank": round(r.score.gem_rank, 2),
                "target_weight": slot.weight_pct,
                "action": action.value,
                "action_reason": reason,
                "tier": slot.tier,
                "category": slot.category,
                "price": slot.price,
                "venue": r.candidate.extra.get("venue")
                or ("alpha" if r.candidate.source == "binance_alpha" else "spot"),
                "chain": r.candidate.extra.get("chain"),
                "alpha_symbol": r.candidate.extra.get("alpha_symbol") or "",
                "spot_executable": bool(
                    r.candidate.extra.get("spot_executable", True)
                    or (not r.candidate.extra.get("alpha_only"))
                ),
                "alpha_only": bool(r.candidate.extra.get("alpha_only")),
                "market_cap": r.candidate.market_cap,
                "volume_24h": r.candidate.volume_24h,
            }
        )

    orders = _plan_orders(cfg, rated, watch, cash, equity, by_id)
    fills: list[dict] = []
    if cfg.paper_mode:
        fills = _apply_paper(ledger, orders, by_id, rated, cash, equity)
    elif executor is not None and orders:
        qty_map = {h.coin_id: h.qty for h in rated}
        raw = executor.execute_intents(orders, qty_map)
        fills = _apply_live_fills(ledger, raw, by_id, rated)
        # reconcile cash/equity from exchange
        try:
            snap_ex = executor.equity_snapshot()
            ledger.set_cash_equity(snap_ex["cash_usd"], snap_ex["equity_usd"])
        except Exception as e:
            logger.error(f"[yolo.pm] equity sync failed: {e}")
    # refresh after fills
    holdings_after = ledger.list_holdings()
    cash_after = ledger.get_cash()
    mkt = sum(h.market_usd for h in holdings_after)
    equity_after = cash_after + mkt
    if cfg.paper_mode:
        ledger.set_cash_equity(cash_after, equity_after)
    else:
        equity_after = cash_after + mkt
        ledger.set_cash_equity(cash_after, equity_after)

    snapshot = {
        "equity_usd": round(equity_after, 2),
        "cash_usd": round(cash_after, 2),
        "invested_usd": round(mkt, 2),
        "paper_mode": cfg.paper_mode,
        "live_armed": (not cfg.paper_mode) and getattr(cfg, "live_armed", False),
        "holdings": [h.to_dict() for h in holdings_after],
        "watchlist": watch,
        "orders": [o.to_dict() for o in orders],
        "fills": fills,
        "actions_summary": _action_counts(holdings_after, watch),
        "universe_top": [
            {
                "symbol": r.candidate.symbol,
                "composite": round(r.score.composite, 1),
                "quality": round(r.score.quality, 1),
                "potential": round(r.score.potential, 1),
                "gem_rank": round(r.score.gem_rank, 1),
                "venue": r.candidate.extra.get("venue")
                or ("alpha" if r.candidate.source == "binance_alpha" else "spot"),
                "chain": r.candidate.extra.get("chain"),
                "category": r.candidate.category,
                "market_cap": r.candidate.market_cap,
                "volume_24h": r.candidate.volume_24h,
                "spot_executable": r.candidate.extra.get("spot_executable", True),
                "alpha_only": r.candidate.extra.get("alpha_only", False),
                "gate_passed": r.gate.passed,
            }
            for r in sorted(ranked, key=lambda x: x.score.gem_rank, reverse=True)[:25]
            if r.gate.passed
        ],
    }
    real_fills = [
        f for f in fills if not f.get("error") and float(f.get("usd") or 0) > 0
    ]
    order_status = (
        "filled"
        if real_fills
        else ("alert" if fills else "planned")
    )
    ledger.save_orders(orders, status=order_status)
    ledger.save_snapshot(snapshot)
    logger.info(
        f"[yolo.pm] equity={equity_after:.0f} cash={cash_after:.0f} "
        f"holds={len(holdings_after)} orders={len(orders)} fills={len(fills)}"
    )
    return snapshot


def _action_counts(holdings: list[Holding], watch: list[dict]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for h in holdings:
        counts[h.action] = counts.get(h.action, 0) + 1
    for w in watch:
        counts[w["action"]] = counts.get(w["action"], 0) + 1
    return counts


def _plan_orders(
    cfg: YoloConfig,
    holdings: list[Holding],
    watch: list[dict],
    cash: float,
    equity: float,
    by_id: dict[str, RankedAsset] | None = None,
) -> list[OrderIntent]:
    """Plan sells/buys. Spot-executable first; Alpha-only alerts never consume cash."""
    orders: list[OrderIntent] = []
    by_id = by_id or {}
    min_n = max(11.0, cfg.min_live_notional)
    try:
        from yolo.alpha_session import session_armed

        alpha_live = bool(getattr(cfg, "alpha_only_live", False) and session_armed(cfg))
    except Exception:
        alpha_live = bool(getattr(cfg, "alpha_only_live", False) and getattr(cfg, "binance_web_cookie", ""))

    # 1) Forced exits
    for h in holdings:
        if h.action in (Action.STRONG_SELL.value, Action.SELL.value) and h.market_usd > 5:
            r = by_id.get(h.coin_id)
            venue = "alpha" if (r and r.candidate.source == "binance_alpha") else "spot"
            orders.append(
                OrderIntent(
                    side="sell",
                    coin_id=h.coin_id,
                    symbol=h.symbol,
                    notional_usd=round(h.market_usd, 2),
                    action=h.action,
                    reason=h.action_reason,
                    composite=h.composite,
                    venue=venue,
                    alpha_symbol=(r.candidate.extra.get("alpha_symbol") if r else "") or "",
                    spot_executable=True,
                )
            )

    freed = sum(o.notional_usd for o in orders if o.side == "sell")
    avail = cash + freed

    buys = [w for w in watch if w["action"] in (Action.STRONG_BUY.value, Action.BUY.value)]
    buys.sort(
        key=lambda w: (
            0 if w["action"] == Action.STRONG_BUY.value else 1,
            0 if _is_spot_executable(w, alpha_live) else 1,  # Spot before Alpha alerts
            -w["composite"],
        )
    )

    alpha_spent = 0.0
    alpha_buys_n = 0
    alpha_budget = equity * float(getattr(cfg, "alpha_max_book_pct", 0.35))
    alpha_max_n = int(getattr(cfg, "alpha_max_new_buys", 4))

    for w in buys:
        is_alpha = bool(w.get("alpha_only") or w.get("venue") == "alpha")
        # Alpha = research only unless YOLO_ALPHA_TRADE=1
        if is_alpha and not getattr(cfg, "alpha_trade", False):
            continue
        executable = _is_spot_executable(w, alpha_live)
        target_notional = equity * float(w.get("target_weight") or 0)
        size = min(target_notional, avail * 0.95) if executable else target_notional

        # Small books: bump qualifying Spot buys up to exchange minimum when cash allows
        if executable and 0 < size < min_n and avail >= min_n:
            size = min(min_n, avail * 0.95)

        if executable and size < min_n:
            continue

        # Cap Alpha sleeve when session-live
        if executable and is_alpha and alpha_live:
            if alpha_buys_n >= alpha_max_n:
                continue
            if alpha_spent + size > alpha_budget:
                size = alpha_budget - alpha_spent
                if size < min_n:
                    continue

        if executable and size > avail and w["action"] == Action.STRONG_BUY.value:
            # Rotate weakest HOLD first (low gem/composite, worse PnL) — never core for exploratory
            weak = sorted(
                [h for h in holdings if h.action == Action.HOLD.value and h.market_usd > min_n],
                key=lambda h: (
                    float(getattr(h, "composite", 0) or 0),
                    float(h.pnl_pct if h.pnl_pct is not None else 0),
                ),
            )
            for victim in weak:
                if size <= avail:
                    break
                if victim.tier == "core" and w.get("tier") == "exploratory":
                    continue
                sell_amt = min(victim.market_usd, size - avail + 10)
                orders.append(
                    OrderIntent(
                        side="sell",
                        coin_id=victim.coin_id,
                        symbol=victim.symbol,
                        notional_usd=round(sell_amt, 2),
                        action=Action.SELL.value,
                        reason=f"rotate_for_{w['symbol']}",
                        composite=victim.composite,
                        venue="spot",
                        spot_executable=True,
                    )
                )
                avail += sell_amt
                freed += sell_amt
            size = min(max(target_notional, min_n), avail * 0.95)

        if executable and (size < min_n or size > avail):
            continue

        # Alpha-only without session: still emit alert intent at $0 cash impact
        if not executable:
            orders.append(
                OrderIntent(
                    side="buy",
                    coin_id=w["coin_id"],
                    symbol=w["symbol"],
                    notional_usd=round(max(target_notional, min_n), 2),
                    action=w["action"],
                    reason=w["action_reason"],
                    composite=w["composite"],
                    venue=w.get("venue") or "alpha",
                    alpha_symbol=w.get("alpha_symbol") or "",
                    spot_executable=False,
                )
            )
            continue

        orders.append(
            OrderIntent(
                side="buy",
                coin_id=w["coin_id"],
                symbol=w["symbol"],
                notional_usd=round(size, 2),
                action=w["action"],
                reason=w["action_reason"],
                composite=w["composite"],
                venue=w.get("venue") or "spot",
                alpha_symbol=w.get("alpha_symbol") or "",
                spot_executable=True,
            )
        )
        avail -= size
        if is_alpha and alpha_live:
            alpha_spent += size
            alpha_buys_n += 1

    return orders


def _is_spot_executable(w: dict, alpha_live: bool) -> bool:
    if w.get("spot_executable") is False or w.get("alpha_only"):
        return alpha_live
    return True


def _apply_paper(
    ledger: Ledger,
    orders: list[OrderIntent],
    by_id: dict[str, RankedAsset],
    holdings: list[Holding],
    cash: float,
    equity: float,
) -> list[dict]:
    held = {h.coin_id: h for h in holdings}
    fills: list[dict] = []
    for o in orders:
        price = 0.0
        r = by_id.get(o.coin_id)
        if r and r.candidate.price > 0:
            price = r.candidate.price
        elif o.coin_id in held and held[o.coin_id].mark > 0:
            price = held[o.coin_id].mark
        if price <= 0 or o.notional_usd <= 0:
            continue

        if o.side == "sell":
            h = held.get(o.coin_id)
            if not h:
                continue
            sell_usd = min(o.notional_usd, h.market_usd)
            qty = sell_usd / price
            h.qty = max(0.0, h.qty - qty)
            h.market_usd = h.qty * price
            h.cost_usd = max(0.0, h.cost_usd - sell_usd)  # approx
            cash += sell_usd
            if h.qty * price < 5:
                ledger.delete_holding(h.coin_id)
                held.pop(o.coin_id, None)
            else:
                ledger.upsert_holding(h)
            fills.append({"side": "sell", "symbol": o.symbol, "usd": round(sell_usd, 2), "price": price})
        else:
            buy_usd = min(o.notional_usd, cash)
            if buy_usd < 10:
                continue
            qty = buy_usd / price
            cash -= buy_usd
            h = held.get(o.coin_id)
            if h:
                new_cost = h.cost_usd + buy_usd
                new_qty = h.qty + qty
                h.avg_entry = new_cost / new_qty if new_qty else price
                h.qty = new_qty
                h.cost_usd = new_cost
                h.mark = price
                h.market_usd = new_qty * price
                ledger.upsert_holding(h)
            else:
                name = r.candidate.name if r else o.symbol
                tier = "growth"
                cat = "unknown"
                if r:
                    cat = r.candidate.category
                nh = Holding(
                    coin_id=o.coin_id,
                    symbol=o.symbol,
                    name=name,
                    qty=qty,
                    avg_entry=price,
                    mark=price,
                    cost_usd=buy_usd,
                    market_usd=buy_usd,
                    weight_pct=buy_usd / equity if equity else 0,
                    pnl_pct=0.0,
                    tier=tier,
                    category=cat,
                    action=Action.HOLD.value,
                    action_reason="opened",
                    composite=o.composite,
                )
                ledger.upsert_holding(nh)
                held[o.coin_id] = nh
            fills.append({"side": "buy", "symbol": o.symbol, "usd": round(buy_usd, 2), "price": price})

    ledger.set_cash_equity(cash, cash + sum(h.market_usd for h in held.values()))
    return fills


def _apply_live_fills(
    ledger: Ledger,
    raw_fills: list[dict],
    by_id: dict[str, RankedAsset],
    holdings: list[Holding],
) -> list[dict]:
    """Update ledger from exchange fill reports (skip errors)."""
    held = {h.coin_id: h for h in holdings}
    # map symbol → coin_id
    sym_to_id = {h.symbol.upper(): h.coin_id for h in holdings}
    for r in by_id.values():
        sym_to_id[r.candidate.symbol.upper()] = r.candidate.coin_id

    out: list[dict] = []
    for f in raw_fills:
        if f.get("error") or not f.get("usd"):
            out.append(f)
            continue
        sym = str(f.get("symbol") or "").upper()
        coin_id = str(f.get("coin_id") or "") or sym_to_id.get(sym, sym.lower())
        price = float(f.get("price") or 0)
        qty = float(f.get("qty") or 0)
        usd = float(f.get("usd") or 0)
        if price <= 0 and usd > 0 and qty > 0:
            price = usd / qty
        if qty <= 0 and price > 0 and usd > 0:
            qty = usd / price
        if price <= 0 or qty <= 0:
            out.append(f)
            continue
        h = held.get(coin_id)
        if f.get("side") == "sell":
            if not h:
                out.append(f)
                continue
            h.qty = max(0.0, h.qty - qty)
            h.market_usd = h.qty * price
            h.mark = price
            if h.qty * price < 5:
                ledger.delete_holding(coin_id)
                held.pop(coin_id, None)
            else:
                ledger.upsert_holding(h)
        else:
            if h:
                new_cost = h.cost_usd + usd
                new_qty = h.qty + qty
                h.avg_entry = new_cost / new_qty if new_qty else price
                h.qty = new_qty
                h.cost_usd = new_cost
                h.mark = price
                h.market_usd = new_qty * price
                ledger.upsert_holding(h)
            else:
                r = by_id.get(coin_id)
                nh = Holding(
                    coin_id=coin_id,
                    symbol=sym,
                    name=r.candidate.name if r else sym,
                    qty=qty,
                    avg_entry=price,
                    mark=price,
                    cost_usd=usd,
                    market_usd=usd,
                    weight_pct=0.0,
                    pnl_pct=0.0,
                    tier="growth",
                    category=r.candidate.category if r else "unknown",
                    action=Action.HOLD.value,
                    action_reason="live_opened",
                    composite=r.score.composite if r else 0.0,
                )
                ledger.upsert_holding(nh)
                held[coin_id] = nh
        out.append(f)
    return out
