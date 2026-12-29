"""MoonshotDEX API routes — Research Desk + autonomous book + wallet NAV."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from dex.config import DexConfig
from dex.nav import build_live_nav
from dex.pipeline import _wallet_status, run_once
from dex.store import DexStore
from dex.wallet_balances import fetch_wallet_balances
from yolo.clients import HttpClient

router = APIRouter(prefix="/api/dex", tags=["moonshot-dex"])


@router.get("/dashboard")
def dashboard() -> dict[str, Any]:
    cfg = DexConfig()
    store = DexStore(cfg.db_path)
    http = HttpClient(cfg.http_timeout)
    wallet = _wallet_status(cfg)

    gems = store.latest_desk(cfg.desk_top_n)
    chain_mix: dict[str, int] = {}
    for g in gems:
        ch = g.get("chain") or "?"
        chain_mix[ch] = chain_mix.get(ch, 0) + 1

    live_on = bool(cfg.live_armed and cfg.private_key and wallet.get("match") and not cfg.paper_mode)
    run_book = bool(cfg.autonomous and (cfg.paper_trades or live_on))

    holdings_objs = store.load_holdings()

    # Always wallet-true NAV when we have a matched key (even if trading paused)
    if wallet.get("match") and holdings_objs:
        nav = build_live_nav(cfg, http, holdings_objs, sync=True)
        store.save_holdings(nav["holdings"])
        balances = nav["balances"]
        wallet["balances"] = balances
        cash = nav["cash_usd"]
        invested = nav["invested_usd"]
        equity = nav["equity_usd"]
        holdings = [h.to_dict() for h in nav["holdings"]]
        equity_source = "live_wallet" if live_on else "wallet_paused"
        store.set_cash(cash)
    elif live_on:
        nav = build_live_nav(cfg, http, holdings_objs, sync=True)
        store.save_holdings(nav["holdings"])
        balances = nav["balances"]
        wallet["balances"] = balances
        cash = nav["cash_usd"]
        invested = nav["invested_usd"]
        equity = nav["equity_usd"]
        holdings = [h.to_dict() for h in nav["holdings"]]
        equity_source = "live_wallet"
        store.set_cash(cash)
    elif cfg.paper_trades and run_book:
        balances = fetch_wallet_balances(cfg, http)
        wallet["balances"] = balances
        cash = store.cash()
        holdings = [h.to_dict() for h in holdings_objs]
        invested = sum(h.get("market_usd") or 0 for h in holdings)
        equity = cash + invested
        equity_source = "paper_sim"
    else:
        balances = fetch_wallet_balances(cfg, http)
        wallet["balances"] = balances
        onchain = float(balances.get("equity_usd") or 0)
        cash = onchain
        invested = 0.0
        equity = onchain
        holdings = [h.to_dict() for h in holdings_objs] if holdings_objs else []
        if holdings:
            invested = sum(h.get("market_usd") or 0 for h in holdings)
            equity = cash + invested
            equity_source = "wallet_paused"
        else:
            equity_source = "onchain_wallet"

    http.close()

    return {
        "desk": "moonshot_dex",
        "equity_source": equity_source,
        "binance_connected": False,
        "paper_mode": not live_on,
        "paper_trades": cfg.paper_trades,
        "live_armed": live_on,
        "autonomous": run_book,
        "equity_usd": round(equity, 2),
        "cash_usd": round(cash, 2),
        "invested_usd": round(invested, 2),
        "peak_equity": round(max(store.peak_equity(), equity), 2),
        "holdings": holdings,
        "gems": gems,
        "fills": store.recent_fills(40) if run_book else [],
        "nav": store.nav_history(120),
        "equity_history": [
            {
                "t": int(
                    __import__("datetime")
                    .datetime.fromisoformat(row["ts"].replace("Z", "+00:00"))
                    .timestamp()
                )
                if row.get("ts")
                else i,
                "v": row["equity"],
                "cash_usd": row["cash"],
                "ts": row["ts"],
            }
            for i, row in enumerate(store.nav_history(120))
        ],
        "chains": list(cfg.chains),
        "chain_mix": chain_mix,
        "n_discovered": len(gems),
        "n_gate_pass": sum(1 for g in gems if g.get("gate_passed")),
        "n_tradeable": sum(1 for g in gems if g.get("tradeable")),
        "wallet": wallet,
        "balances": balances,
        "guards": {
            "min_age_days": cfg.min_age_days,
            "max_age_days": cfg.max_age_days,
            "min_liq": cfg.min_liquidity_usd,
            "min_vol": cfg.min_volume_24h,
            "min_vol_mcap_pct": cfg.min_vol_mcap_pct,
            "min_h6": cfg.min_price_change_h6,
            "mcap": [cfg.min_mcap, cfg.max_mcap],
            "boosts": cfg.include_boosts,
            "composite_min": cfg.composite_min,
            "cut_loss": cfg.cut_loss_pct,
            "tp1": cfg.tp1_pct,
            "tp2": cfg.tp2_pct,
            "trail_arm": cfg.trail_arm_pct,
            "trail": cfg.trail_pct,
            "rotate": cfg.rotate_enabled,
            "rh_live": cfg.rh_live_enabled,
            "risk_minutes": cfg.risk_minutes,
        },
    }


@router.post("/cycle")
def force_cycle() -> dict[str, Any]:
    return run_once(DexConfig())


@router.get("/wallet")
def wallet() -> dict[str, Any]:
    cfg = DexConfig()
    http = HttpClient(cfg.http_timeout)
    store = DexStore(cfg.db_path)
    st = _wallet_status(cfg)
    live_on = bool(cfg.live_armed and cfg.private_key and st.get("match") and not cfg.paper_mode)
    if live_on:
        nav = build_live_nav(cfg, http, store.load_holdings(), sync=True)
        st["balances"] = nav["balances"]
        st["equity_usd"] = nav["equity_usd"]
        st["cash_usd"] = nav["cash_usd"]
        st["invested_usd"] = nav["invested_usd"]
    else:
        bal = fetch_wallet_balances(cfg, http)
        st["balances"] = bal
    http.close()
    return st
