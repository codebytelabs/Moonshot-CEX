"""End-to-end MoonshotDEX — discovery → risk → size → paper/live book."""

from __future__ import annotations

import time
from collections import Counter
from typing import Any

from loguru import logger

from dex.blacklist import FailBlacklist
from dex.circuit import check_daily_loss
from dex.clients_ds import DexScreener
from dex.config import DexConfig
from dex.gate import evaluate_gate
from dex.ingest import ingest_universe
from dex.models import RankedGem
from dex.nav import build_live_nav
from dex.pm import manage
from dex.score import desk_rank_key, score_candidate
from dex.store import DexStore
from dex.uniswap_exec import UniswapExecutor
from dex.wallet_balances import fetch_wallet_balances
from yolo.clients import HttpClient
from yolo.clients.goplus import GoPlusClient
from yolo.config import YoloConfig


def _goplus(cfg: DexConfig, http: HttpClient) -> GoPlusClient:
    yc = YoloConfig()
    yc.goplus_base = cfg.goplus_base
    yc.http_timeout = cfg.http_timeout
    return GoPlusClient(yc, http)


def _wallet_status(cfg: DexConfig) -> dict[str, Any]:
    out: dict[str, Any] = {
        "configured": bool(cfg.private_key and cfg.wallet_address),
        "address": cfg.wallet_address[:6] + "…" + cfg.wallet_address[-4:]
        if len(cfg.wallet_address) > 10
        else cfg.wallet_address,
        "match": None,
        "note": "",
    }
    if not cfg.private_key or not cfg.wallet_address:
        out["note"] = "set PVT_KEY_WALLET + EVM_WALLET_ADDRESS"
        return out
    try:
        from eth_account import Account

        derived = Account.from_key(cfg.private_key).address
        out["match"] = derived.lower() == cfg.wallet_address.lower()
        out["note"] = "key_matches_address" if out["match"] else "KEY_ADDRESS_MISMATCH"
    except Exception as e:
        out["note"] = f"verify_failed:{type(e).__name__}"
    return out


def _is_tradeable(r: RankedGem, cfg: DexConfig) -> bool:
    reasons = " ".join(r.gate.reasons)
    if not r.gate.passed:
        return False
    if "honeypot" in reasons or "blacklist" in reasons:
        return False
    if r.score.safety < 35 or r.score.composite < cfg.composite_min:
        return False
    c = r.candidate
    if c.chain == "robinhood":
        if not cfg.rh_live_enabled:
            return False
        return bool((r.gate.checks or {}).get("rh_structural_ok"))
    if "goplus_unavailable" in reasons and "skipped" not in reasons:
        return False
    return True


def _apply_live_fills(
    cfg: DexConfig,
    execu: UniswapExecutor,
    fills: list[dict],
    bl: FailBlacklist | None = None,
) -> list[dict]:
    """Execute on-chain for live-armed fills; annotate tx / failures; ban retries."""
    out = []
    for f in fills:
        if f.get("paper") or not cfg.live_armed:
            out.append(f)
            continue
        side = f.get("side")
        chain = f.get("chain") or ""
        addr = f.get("address") or ""
        labels = f.get("labels") or []
        pair = f.get("pair_address") or ""
        px = float(f.get("price") or 0)
        if side == "buy":
            res = execu.buy_token(
                chain=chain,
                token=addr,
                usd=float(f.get("usd") or 0),
                pair=pair,
                symbol=str(f.get("symbol") or ""),
                labels=labels,
                price_usd=px,
            )
        elif side == "sell":
            res = execu.sell_token(
                chain=chain,
                token=addr,
                qty=float(f.get("qty") or 0),
                pair=pair,
                labels=labels,
                price_usd=px,
            )
        else:
            res = {"ok": False, "error": "unknown_side"}
        f = dict(f)
        f["live"] = res
        f["paper"] = False
        if not res.get("ok"):
            f["live_error"] = res.get("error")
            logger.error(f"[dex] live {side} failed {f.get('symbol')}: {res.get('error')}")
            if bl and f.get("coin_id") and side == "buy":
                bl.ban(str(f["coin_id"]), reason=str(res.get("error") or "tx_fail")[:80])
        out.append(f)
    return out


def run_once(cfg: DexConfig | None = None) -> dict[str, Any]:
    cfg = cfg or DexConfig()
    store = DexStore(cfg.db_path)
    http = HttpClient(cfg.http_timeout)
    ds = DexScreener(cfg, http)
    goplus = _goplus(cfg, http)
    execu = UniswapExecutor(cfg, http)

    balances = fetch_wallet_balances(cfg, http)
    wallet = _wallet_status(cfg)
    wallet["balances"] = balances
    live_equity = float(balances.get("equity_usd") or 0)

    candidates = ingest_universe(cfg, ds, http)
    ranked: list[RankedGem] = []
    for c in candidates:
        gate = evaluate_gate(c, goplus, cfg)
        score = score_candidate(c, gate)
        ranked.append(RankedGem(candidate=c, gate=gate, score=score))

    ranked.sort(key=desk_rank_key, reverse=True)

    hot = ranked[: cfg.desk_top_n]
    tradeable = [r for r in ranked if _is_tradeable(r, cfg)]
    desk_rows = []
    for r in hot:
        row = r.to_desk_row()
        row["tradeable"] = _is_tradeable(r, cfg)
        row["hot"] = bool(r.candidate.extra.get("hot") or r.candidate.source.startswith("boost"))
        row["ds_boost"] = r.candidate.extra.get("ds_boost") or r.candidate.boosts
        desk_rows.append(row)
    store.save_desk(desk_rows)
    store.set_meta("quarantine_n", str(max(0, len(ranked) - len(tradeable))))

    chain_mix = dict(Counter(r.candidate.chain for r in hot))
    quarantine = [r for r in ranked if r not in tradeable]
    desk = desk_rows

    live_on = bool(cfg.live_armed and cfg.private_key and wallet.get("match") and not cfg.paper_mode)
    # Autonomous book: paper sim OR live — live stays off until explicit arm
    run_book = bool(cfg.autonomous and (cfg.paper_trades or live_on))

    fills: list[dict] = []
    holdings = store.load_holdings()
    cash = store.cash()
    bl = FailBlacklist(store, ttl_sec=float(cfg.fail_blacklist_hours) * 3600)
    circuit: dict[str, Any] = {"paused": False}

    if run_book:
        if live_on:
            cash = live_equity
            store.set_meta("nav_reset_onchain", "1")
            equity_source = "live_wallet"
        else:
            if store.get_meta("initialized") != "1":
                seed = float(cfg.equity_usd)
                store.set_cash(seed)
                store.set_meta("initialized", "1")
                cash = seed
            equity_source = "shadow_paper" if cfg.paper_trades else "paper_sim"

        marks = {r.candidate.coin_id: r.candidate.price_usd for r in ranked}
        for h in holdings:
            if h.coin_id not in marks:
                marks[h.coin_id] = h.mark or h.entry_price

        if live_on:
            invested_pre = sum(h.market_usd for h in holdings)
            cash = max(0.0, live_equity - invested_pre)

        eq_pre = cash + sum(h.market_usd for h in holdings)
        circuit = check_daily_loss(store, cfg, eq_pre)
        blocked = {k for k in bl.snapshot()}
        allow_entries = not circuit.get("paused")

        cash, holdings, fills = manage(
            cfg,
            cash,
            holdings,
            tradeable,
            marks,
            allow_entries=allow_entries,
            blocked_ids=blocked,
        )

        if live_on and fills:
            fills = _apply_live_fills(cfg, execu, fills, bl)
            failed_buys = {
                f["coin_id"]
                for f in fills
                if f.get("side") == "buy" and f.get("live") and not f["live"].get("ok")
            }
            if failed_buys:
                for f in fills:
                    if f.get("coin_id") in failed_buys and f.get("side") == "buy":
                        cash += float(f.get("usd") or 0)
                holdings = [h for h in holdings if h.coin_id not in failed_buys]
            for f in fills:
                if f.get("side") == "sell" and f.get("live") and not f["live"].get("ok"):
                    logger.error(
                        f"[dex] CRITICAL sell failed on-chain: {f.get('symbol')} {f.get('live_error')}"
                    )

        for f in fills:
            store.add_fill(f)

        if live_on:
            nav = build_live_nav(cfg, http, holdings, sync=True)
            holdings = nav["holdings"]
            cash = nav["cash_usd"]
            invested = nav["invested_usd"]
            equity = nav["equity_usd"]
            balances = nav["balances"]
            wallet["balances"] = balances
            live_equity = cash
        else:
            invested = sum(h.market_usd for h in holdings)
            equity = cash + invested

        store.set_cash(cash)
        store.save_holdings(holdings)
    else:
        if store.get_meta("nav_reset_onchain") != "1" and not cfg.paper_trades:
            store.save_holdings([])
            with store._conn() as c:
                c.execute("DELETE FROM nav")
                c.execute("DELETE FROM fills")
            store.set_meta("nav_reset_onchain", "1")
            holdings = []
        invested = sum(h.market_usd for h in holdings)
        equity = live_equity if live_equity > 0 else cash + invested
        cash = live_equity if not holdings else cash
        equity_source = "onchain_wallet"
        store.set_cash(cash)

    store.record_nav(equity, cash)

    out = {
        "desk": "moonshot_dex",
        "equity_source": equity_source if run_book else "onchain_wallet",
        "binance_connected": False,
        "paper_mode": not live_on,
        "paper_trades": cfg.paper_trades,
        "live_armed": live_on,
        "autonomous": run_book,
        "equity_usd": round(equity, 2),
        "cash_usd": round(cash, 2),
        "invested_usd": round(invested if run_book else 0.0, 2),
        "peak_equity": round(max(store.peak_equity(), equity), 2),
        "holdings": [h.to_dict() for h in holdings],
        "gems": desk,
        "fills": fills or store.recent_fills(20),
        "n_scanned_pass_filter": len(candidates),
        "n_gate_pass": len(tradeable),
        "n_quarantine": len(quarantine),
        "n_tradeable": len(tradeable),
        "n_discovered": len(desk),
        "quarantine_preview": [r.to_desk_row() for r in quarantine[:5]],
        "chain_mix": chain_mix,
        "chains": list(cfg.chains),
        "primary_chain": cfg.primary_chain,
        "wallet": wallet,
        "balances": balances,
        "nav": store.nav_history(120),
        "circuit": circuit,
        "fail_blacklist": bl.snapshot() if run_book else {},
        "guards": {
            "min_age_days": cfg.min_age_days,
            "max_age_days": cfg.max_age_days,
            "min_liq": cfg.min_liquidity_usd,
            "min_vol": cfg.min_volume_24h,
            "min_vol_mcap_pct": cfg.min_vol_mcap_pct,
            "min_h6": cfg.min_price_change_h6,
            "max_entry_h24": cfg.max_entry_h24,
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
            "risk_seconds": cfg.risk_seconds,
            "discovery_minutes": cfg.discovery_minutes,
            "daily_max_loss": cfg.daily_max_loss_pct,
        },
    }
    logger.info(
        f"[dex] equity=${equity:.2f} src={out['equity_source']} desk={len(desk)} "
        f"tradeable={len(tradeable)} auto={run_book} live={live_on} "
        f"holds={len(holdings)} fills={len(fills)} wallet=${live_equity:.2f}"
    )
    http.close()
    return out


def run_risk_only(cfg: DexConfig | None = None) -> dict[str, Any]:
    """Fast loop: refresh marks for open book + exits only (no discovery ingest)."""
    cfg = cfg or DexConfig()
    store = DexStore(cfg.db_path)
    http = HttpClient(cfg.http_timeout)
    ds = DexScreener(cfg, http)
    execu = UniswapExecutor(cfg, http)
    bl = FailBlacklist(store, ttl_sec=float(cfg.fail_blacklist_hours) * 3600)

    wallet = _wallet_status(cfg)
    balances = fetch_wallet_balances(cfg, http)
    wallet["balances"] = balances
    live_equity = float(balances.get("equity_usd") or 0)

    live_on = bool(cfg.live_armed and cfg.private_key and wallet.get("match") and not cfg.paper_mode)
    run_book = bool(cfg.autonomous and (cfg.paper_trades or live_on))
    holdings = store.load_holdings()
    cash = store.cash()
    fills: list[dict] = []

    if not run_book or not holdings:
        http.close()
        return {"ok": True, "mode": "risk_idle", "holds": len(holdings), "live": live_on}

    marks: dict[str, float] = {}
    for h in holdings:
        px = h.mark or h.entry_price
        try:
            pair = ds.best_pair(h.chain, h.address)
            if pair and pair.get("priceUsd"):
                px = float(pair["priceUsd"])
        except Exception:
            pass
        marks[h.coin_id] = px

    if live_on:
        invested_pre = sum((marks.get(h.coin_id) or h.mark or 0) * h.qty for h in holdings)
        for h in holdings:
            h.mark = marks.get(h.coin_id) or h.mark
        cash = max(0.0, live_equity - invested_pre)

    eq_pre = cash + sum((marks.get(h.coin_id) or h.mark) * h.qty for h in holdings)
    circuit = check_daily_loss(store, cfg, eq_pre)

    cash, holdings, fills = manage(
        cfg,
        cash,
        holdings,
        [],  # no desk → only hard SL/TP/trail
        marks,
        allow_entries=False,
        blocked_ids={k for k in bl.snapshot()},
    )

    if live_on and fills:
        fills = _apply_live_fills(cfg, execu, fills, bl)
        failed_buys = {
            f["coin_id"]
            for f in fills
            if f.get("side") == "buy" and f.get("live") and not f["live"].get("ok")
        }
        if failed_buys:
            for f in fills:
                if f.get("coin_id") in failed_buys and f.get("side") == "buy":
                    cash += float(f.get("usd") or 0)
            holdings = [h for h in holdings if h.coin_id not in failed_buys]

    for f in fills:
        store.add_fill(f)

    if live_on:
        nav = build_live_nav(cfg, http, holdings, sync=True)
        holdings = nav["holdings"]
        cash = nav["cash_usd"]
        equity = nav["equity_usd"]
    else:
        equity = cash + sum(h.market_usd for h in holdings)

    store.set_cash(cash)
    store.save_holdings(holdings)
    store.record_nav(equity, cash)
    check_daily_loss(store, cfg, equity)
    http.close()
    logger.info(
        f"[dex.risk] equity=${equity:.2f} holds={len(holdings)} fills={len(fills)} "
        f"circuit={circuit.get('paused')} live={live_on}"
    )
    return {
        "ok": True,
        "mode": "risk",
        "equity_usd": round(equity, 2),
        "fills": fills,
        "holds": len(holdings),
        "circuit": circuit,
    }


def maintain_forever(cfg: DexConfig | None = None) -> None:
    cfg = cfg or DexConfig()
    risk_sec = max(30.0, float(cfg.risk_seconds or 90.0))
    disc_sec = max(risk_sec, float(cfg.discovery_minutes or 15.0) * 60.0)
    logger.info(
        f"[dex] dual-loop risk={risk_sec:.0f}s discovery={disc_sec / 60:.0f}m "
        f"auto={cfg.autonomous} paper_trades={cfg.paper_trades} live={cfg.live_armed}"
    )
    last_disc = 0.0
    while True:
        try:
            now = time.time()
            if now - last_disc >= disc_sec:
                run_once(cfg)
                last_disc = now
            else:
                run_risk_only(cfg)
        except Exception as e:
            logger.exception(f"[dex] cycle failed: {e}")
        time.sleep(risk_sec)
