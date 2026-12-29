"""Portfolio manager — SL / TP1 / TP2 / trail / rotate into stronger alpha."""

from __future__ import annotations

from typing import Any

from loguru import logger

from dex.chains import BLOCKED_SYMBOLS, get_chain
from dex.config import DexConfig
from dex.hygiene import name_is_toxic
from dex.models import Holding, RankedGem
from dex.shadow import shadow_annotate_fill
from dex.sizing import confidence, size_usd


def manage(
    cfg: DexConfig,
    cash: float,
    holdings: list[Holding],
    gems: list[RankedGem],
    marks: dict[str, float],
    *,
    allow_entries: bool = True,
    blocked_ids: set[str] | None = None,
) -> tuple[float, list[Holding], list[dict[str, Any]]]:
    """Return updated cash, holdings, fills. Marks keyed by coin_id."""
    fills: list[dict[str, Any]] = []
    blocked = {b.lower() for b in (blocked_ids or set())}
    paperish = cfg.paper_mode or not cfg.live_armed

    for h in holdings:
        px = marks.get(h.coin_id) or h.mark or h.entry_price
        h.mark = px
        if px > h.peak_price:
            h.peak_price = px
        if h.original_qty <= 0:
            h.original_qty = h.qty
        if not h.trail_armed and h.pnl_pct >= cfg.trail_arm_pct:
            h.trail_armed = True
            logger.info(f"[dex.pm] trail armed {h.symbol} pnl={h.pnl_pct:.1%}")

    keep: list[Holding] = []
    desk_ok = {
        g.candidate.coin_id
        for g in gems
        if g.gate.passed and g.score.composite >= cfg.composite_min
    }

    for h in holdings:
        events = _exit_events(cfg, h, desk_ok)
        for ev in events:
            qty = ev["qty"]
            if qty <= 0 or qty > h.qty + 1e-18:
                continue
            usd = qty * h.mark
            fill = {
                "side": "sell",
                "symbol": h.symbol,
                "coin_id": h.coin_id,
                "chain": h.chain,
                "address": h.address,
                "qty": qty,
                "usd": round(usd, 2),
                "price": h.mark,
                "reason": ev["reason"],
                "paper": paperish,
            }
            if paperish and cfg.paper_trades:
                fill = shadow_annotate_fill(
                    fill, side="sell", fee_bps=cfg.shadow_fee_bps, slip_bps=cfg.shadow_slip_bps
                )
                cash += float(fill.get("usd") or 0)
            else:
                cash += usd
            h.qty -= qty
            fills.append(fill)
            logger.info(f"[dex.pm] SELL {h.symbol} ${fill.get('usd', usd):.2f} {ev['reason']}")
            if ev.get("tp1"):
                h.tp1_done = True
            if ev.get("tp2"):
                h.tp2_done = True
        if h.qty * h.mark >= 1.0 and h.qty > 0:
            keep.append(h)
        elif h.qty > 0:
            cash += h.qty * h.mark
            h.qty = 0.0

    holdings = keep

    if not allow_entries:
        return cash, holdings, fills

    buys = _buy_candidates(cfg, gems, {h.coin_id for h in holdings}, blocked)
    if cfg.rotate_enabled and buys and len(holdings) >= cfg.max_positions:
        cash, holdings, rot = _maybe_rotate(cfg, cash, holdings, buys[0], paperish=paperish)
        fills.extend(rot)
        buys = _buy_candidates(cfg, gems, {h.coin_id for h in holdings}, blocked)

    invested = sum(h.market_usd for h in holdings)
    equity = cash + invested
    deployable = max(0.0, equity * (1.0 - cfg.cash_floor) - invested)
    slots = max(0, cfg.max_positions - len(holdings))

    for g in buys:
        if slots <= 0 or deployable < cfg.min_order_usd:
            break
        size = size_usd(cfg, equity, min(cash, deployable), g)
        if size < cfg.min_order_usd:
            continue
        c = g.candidate
        fill = {
            "side": "buy",
            "symbol": c.symbol,
            "coin_id": c.coin_id,
            "chain": c.chain,
            "address": c.address,
            "pair_address": c.pair_address,
            "labels": list((c.extra or {}).get("labels") or []),
            "qty": size / c.price_usd,
            "usd": round(size, 2),
            "price": c.price_usd,
            "composite": round(g.score.composite, 1),
            "potential": round(g.score.potential, 1),
            "safety": round(g.score.safety, 1),
            "confidence": round(confidence(g), 3),
            "paper": paperish,
            "url": c.url,
        }
        if paperish and cfg.paper_trades:
            fill = shadow_annotate_fill(
                fill, side="buy", fee_bps=cfg.shadow_fee_bps, slip_bps=cfg.shadow_slip_bps
            )
            size = float(fill.get("usd") or size)
            qty = float(fill.get("qty") or (size / c.price_usd))
            entry_px = float(fill.get("price") or c.price_usd)
        else:
            qty = size / c.price_usd
            entry_px = c.price_usd

        cash -= size
        deployable -= size
        slots -= 1
        holdings.append(
            Holding(
                coin_id=c.coin_id,
                symbol=c.symbol,
                chain=c.chain,
                address=c.address,
                qty=qty,
                original_qty=qty,
                cost_usd=size,
                entry_price=entry_px,
                mark=c.price_usd,
                peak_price=c.price_usd,
                entry_composite=g.score.composite,
                entry_potential=g.score.potential,
                entry_safety=g.score.safety,
                pair_address=c.pair_address,
            )
        )
        fills.append(fill)
        logger.info(
            f"[dex.pm] BUY {c.symbol} ${size:.2f} composite={g.score.composite:.1f} "
            f"pot={g.score.potential:.1f} safe={g.score.safety:.1f}"
        )
        invested = sum(x.market_usd for x in holdings)
        equity = cash + invested

    return cash, holdings, fills


def _buy_candidates(
    cfg: DexConfig,
    gems: list[RankedGem],
    held: set[str],
    blocked: set[str] | None = None,
) -> list[RankedGem]:
    blocked = blocked or set()
    max_h24 = float(getattr(cfg, "max_entry_h24", 80.0) or 80.0)
    buys = []
    for g in gems:
        c = g.candidate
        if not g.gate.passed or g.score.composite < cfg.composite_min:
            continue
        if c.coin_id in held or c.price_usd <= 0:
            continue
        if c.coin_id.lower() in blocked:
            continue
        if (c.symbol or "").upper() in BLOCKED_SYMBOLS:
            continue
        toxic, _ = name_is_toxic(c.symbol, c.name)
        if toxic:
            continue
        if c.price_change_h24 > max_h24:
            continue
        if not _tradeable_reasons_ok(g, cfg):
            continue
        buys.append(g)
    buys.sort(key=lambda g: (g.score.composite, g.score.potential, g.score.safety), reverse=True)
    return buys


def _tradeable_reasons_ok(g: RankedGem, cfg: DexConfig) -> bool:
    reasons = " ".join(g.gate.reasons)
    if "honeypot" in reasons or "blacklist" in reasons:
        return False
    if cfg.live_armed and not cfg.paper_mode:
        if get_chain(g.candidate.chain) is None:
            return False
        if cfg.primary_chain and g.candidate.chain != cfg.primary_chain:
            return False
    if g.candidate.chain == "robinhood":
        if not cfg.rh_live_enabled:
            return False
        return "robinhood_microcap" not in reasons and "robinhood_struct" not in reasons
    if "goplus_unavailable" in reasons and "skipped" not in reasons:
        return False
    return True


def _exit_events(cfg: DexConfig, h: Holding, desk_ok: set[str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if h.pnl_pct <= cfg.cut_loss_pct:
        return [{"qty": h.qty, "reason": f"cut_loss_{h.pnl_pct:.1%}"}]

    if h.trail_armed and h.peak_price > 0:
        dd = (h.mark / h.peak_price) - 1.0
        if dd <= -cfg.trail_pct:
            return [{"qty": h.qty, "reason": f"trail_stop_{dd:.1%}"}]

    base = h.original_qty if h.original_qty > 0 else h.qty
    if not h.tp1_done and h.pnl_pct >= cfg.tp1_pct:
        q = min(h.qty, base * cfg.tp1_sell_frac)
        if q > 0:
            out.append({"qty": q, "reason": f"tp1_{h.pnl_pct:.1%}", "tp1": True})
    if not h.tp2_done and h.pnl_pct >= cfg.tp2_pct:
        q = min(h.qty, base * cfg.tp2_sell_frac)
        queued = sum(e["qty"] for e in out)
        q = min(q, max(0.0, h.qty - queued))
        if q > 0:
            out.append({"qty": q, "reason": f"tp2_{h.pnl_pct:.1%}", "tp2": True})

    if not out and h.coin_id not in desk_ok and h.pnl_pct < -0.05:
        out.append({"qty": h.qty, "reason": "not_in_desk"})

    return out


def _maybe_rotate(
    cfg: DexConfig,
    cash: float,
    holdings: list[Holding],
    challenger: RankedGem,
    *,
    paperish: bool,
) -> tuple[float, list[Holding], list[dict[str, Any]]]:
    fills: list[dict[str, Any]] = []
    candidates = [h for h in holdings if h.pnl_pct < cfg.rotate_max_pnl and not h.trail_armed]
    if not candidates:
        return cash, holdings, fills
    weak = min(candidates, key=lambda h: (h.entry_composite, h.pnl_pct, h.market_usd))
    if challenger.score.composite < weak.entry_composite + cfg.rotate_edge:
        return cash, holdings, fills

    usd = weak.market_usd
    fill = {
        "side": "sell",
        "symbol": weak.symbol,
        "coin_id": weak.coin_id,
        "chain": weak.chain,
        "address": weak.address,
        "qty": weak.qty,
        "usd": round(usd, 2),
        "price": weak.mark,
        "reason": f"rotate_for_{challenger.candidate.symbol}",
        "paper": paperish,
    }
    if paperish and cfg.paper_trades:
        fill = shadow_annotate_fill(
            fill, side="sell", fee_bps=cfg.shadow_fee_bps, slip_bps=cfg.shadow_slip_bps
        )
        cash += float(fill.get("usd") or 0)
    else:
        cash += usd
    fills.append(fill)
    logger.info(
        f"[dex.pm] ROTATE out {weak.symbol} (comp={weak.entry_composite:.1f}) "
        f"for {challenger.candidate.symbol} (comp={challenger.score.composite:.1f})"
    )
    holdings = [h for h in holdings if h.coin_id != weak.coin_id]
    return cash, holdings, fills
