"""Shadow / paper execution model — fees + slippage so sim isn't fantasy."""

from __future__ import annotations

from typing import Any


def apply_buy_costs(usd: float, *, fee_bps: int = 100, slip_bps: int = 800) -> dict[str, float]:
    """Return effective spend and fill price penalty for a buy."""
    fee = usd * fee_bps / 10_000
    slip = usd * slip_bps / 10_000
    notional = max(0.0, usd - fee - slip)
    return {"usd_in": usd, "fee": fee, "slip": slip, "usd_filled": notional}


def apply_sell_costs(usd: float, *, fee_bps: int = 100, slip_bps: int = 1000) -> dict[str, float]:
    fee = usd * fee_bps / 10_000
    slip = usd * slip_bps / 10_000
    return {"usd_gross": usd, "fee": fee, "slip": slip, "usd_out": max(0.0, usd - fee - slip)}


def shadow_annotate_fill(fill: dict[str, Any], *, side: str, fee_bps: int, slip_bps: int) -> dict[str, Any]:
    f = dict(fill)
    usd = float(f.get("usd") or 0)
    if side == "buy":
        c = apply_buy_costs(usd, fee_bps=fee_bps, slip_bps=slip_bps)
        f["shadow"] = c
        f["usd"] = round(c["usd_in"], 2)
        f["usd_filled"] = round(c["usd_filled"], 2)
        # worse entry: reduce qty economically via higher effective price
        px = float(f.get("price") or 0)
        if px > 0 and c["usd_filled"] > 0:
            f["qty"] = c["usd_filled"] / px
            f["price"] = px * (1 + (fee_bps + slip_bps) / 10_000)
    else:
        c = apply_sell_costs(usd, fee_bps=fee_bps, slip_bps=slip_bps)
        f["shadow"] = c
        f["usd"] = round(c["usd_out"], 2)
    f["paper"] = True
    f["shadow_mode"] = True
    return f
