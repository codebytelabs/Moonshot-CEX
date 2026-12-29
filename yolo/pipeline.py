"""End-to-end YOLO pipeline + maintain loop (Binance Spot + Alpha)."""

from __future__ import annotations

import json
import time
from typing import Any

from loguru import logger

from yolo.alerts import notify
from yolo.basket import build_basket
from yolo.clients import HttpClient
from yolo.clients.binance_alpha import BinanceAlphaClient
from yolo.clients.coingecko import CoinGeckoClient
from yolo.clients.defillama import DefiLlamaClient
from yolo.clients.dexscreener import DexScreenerClient
from yolo.clients.goplus import GoPlusClient
from yolo.config import YoloConfig
from yolo.gate import evaluate_gate
from yolo.ingest import ingest_universe
from yolo.ledger import Ledger
from yolo.models import RankedAsset
from yolo.pm import manage_portfolio
from yolo.score import build_category_stats, score_candidate
from yolo.store import YoloStore


def run_once(cfg: YoloConfig | None = None) -> dict[str, Any]:
    cfg = cfg or YoloConfig()
    store = YoloStore(cfg.db_path)
    run_id = store.start_run()
    http = HttpClient(cfg.http_timeout)
    cg = CoinGeckoClient(cfg, http)
    goplus = GoPlusClient(cfg, http)
    llama = DefiLlamaClient(cfg, http)
    dex = DexScreenerClient(cfg, http)
    alpha = BinanceAlphaClient(cfg, http) if cfg.alpha_enabled else None

    executor = None
    funding = None

    if cfg.live_armed and not cfg.paper_mode:
        from yolo.executor import LiveSpotExecutor

        logger.warning("[yolo] LIVE ARMED — Binance Spot (+ Alpha discovery)")
        executor = LiveSpotExecutor()
        listed = executor.refresh_markets()
        try:
            funding = executor.ensure_spot_funding(keep_futures=2.0)
        except Exception as e:
            logger.warning(f"[yolo] funding step skipped: {e}")
            funding = {"error": str(e)}
        snap = executor.equity_snapshot()
        cfg.equity_usd = max(snap["equity_usd"], snap["cash_usd"], 1.0)
        from yolo.alpha_session import session_armed

        if session_armed(cfg) and cfg.alpha_only_live:
            logger.warning("[yolo] ALPHA AUTOPILOT ARMED — session cookie live fills enabled")
        else:
            logger.warning(
                "[yolo] Alpha discovery ON — paste session to data/yolo/alpha_session.env for Alpha fills"
            )
        logger.warning(f"[yolo] live equity≈${cfg.equity_usd:.2f} funding={funding}")
        if alpha:
            alpha.refresh_markets()
    else:
        cfg.paper_mode = True
        listed = set()

    try:
        candidates = ingest_universe(cg, cfg, alpha=alpha)

        # Free buzz/heat (no paid social APIs)
        try:
            from yolo.heat import attach_free_heat

            # Always allow a small DexScreener budget for heat even if YOLO_USE_DEX=0
            attach_free_heat(candidates, cfg, http, dex if dex else DexScreenerClient(cfg, http))
        except Exception as e:
            logger.warning(f"[yolo] free_heat: {e}")

        if executor and cfg.binance_only:
            before = len(candidates)
            filtered: list = []
            for c in candidates:
                if c.coin_id in ("bitcoin", "ethereum"):
                    filtered.append(c)
                    continue
                is_alpha = c.source == "binance_alpha" or c.extra.get("venue") == "alpha"
                if is_alpha:
                    # Keep Alpha names that pass volume/mcap (gate does rest)
                    if (c.market_cap or 0) >= cfg.alpha_min_mcap or (c.volume_24h or 0) >= cfg.alpha_min_volume:
                        filtered.append(c)
                    continue
                if not executor.has_pair(c.symbol):
                    continue
                if (c.market_cap or 0) >= cfg.live_min_mcap or (
                    c.trending_rank is not None and (c.market_cap or 0) >= cfg.live_min_mcap * 0.4
                ):
                    filtered.append(c)
            candidates = filtered
            logger.info(f"[yolo] binance+alpha filter {before}→{len(candidates)} spot_pairs≈{len(listed)}")

        heat: dict[str, float] = {}
        for c in candidates:
            if c.trending_rank is not None:
                heat[c.category] = heat.get(c.category, 0) + max(0, 10 - (c.trending_rank or 10))
            if c.source == "binance_alpha":
                heat[c.category] = heat.get(c.category, 0) + 6
        cat_stats = build_category_stats(candidates)

        ranked: list[RankedAsset] = []
        for c in candidates:
            gate = evaluate_gate(c, goplus, cfg)
            if not gate.passed:
                ranked.append(
                    RankedAsset(
                        candidate=c,
                        gate=gate,
                        score=score_candidate(c, cfg, category_heat=heat, category_stats=cat_stats),
                    )
                )
                continue
            is_alpha = c.source == "binance_alpha" or c.extra.get("venue") == "alpha"
            if executor and cfg.binance_only and c.coin_id not in ("bitcoin", "ethereum"):
                if not is_alpha and not executor.has_pair(c.symbol):
                    gate.passed = False
                    gate.reasons.append("not_on_binance_spot")
                    ranked.append(
                        RankedAsset(
                            candidate=c,
                            gate=gate,
                            score=score_candidate(c, cfg, category_heat=heat, category_stats=cat_stats),
                        )
                    )
                    continue
                # Alpha-only without Spot twin: keep for ranking; execution may alert
                if is_alpha and c.extra.get("alpha_only") and not c.extra.get("cex_coin"):
                    if executor.has_pair(c.symbol):
                        c.extra["spot_executable"] = True
                        c.extra["alpha_only"] = False
            sc = score_candidate(
                c,
                cfg,
                llama=llama,
                dex=dex if cfg.use_dex else None,
                category_heat=heat,
                category_stats=cat_stats,
            )
            ranked.append(RankedAsset(candidate=c, gate=gate, score=sc))

        survivors = [r for r in ranked if r.gate.passed]
        # Research / top5: asymmetric potential first (quality still in gem_rank blend)
        survivors.sort(key=lambda r: r.score.gem_rank, reverse=True)
        basket = build_basket(ranked, cfg)

        ledger = Ledger(cfg.db_path)
        if executor:
            cash = executor.spot_usdt_free()
            ledger.set_cash_equity(cash, cfg.equity_usd)

        # Attach alpha client to executor for optional session orders
        if executor is not None:
            executor.alpha_client = alpha
            executor.cfg = cfg

        pm = manage_portfolio(
            cfg=cfg,
            ledger=ledger,
            ranked=ranked,
            basket=basket,
            executor=executor,
        )
        if funding:
            pm["funding"] = funding

        alpha_n = sum(1 for r in survivors if r.candidate.source == "binance_alpha")
        score_rows = [r.to_dict() for r in ranked]
        store.save_scores(run_id, score_rows)
        basket_dict = basket.to_dict()
        store.save_basket(run_id, basket_dict)

        summary = {
            "candidates": len(candidates),
            "gate_pass": len(survivors),
            "gate_fail": len(ranked) - len(survivors),
            "alpha_survivors": alpha_n,
            "basket_slots": len(basket.slots),
            "equity_usd": pm.get("equity_usd"),
            "cash_usd": pm.get("cash_usd"),
            "holdings": len(pm.get("holdings") or []),
            "orders": len(pm.get("orders") or []),
            "fills": len(pm.get("fills") or []),
            "actions": pm.get("actions_summary"),
            "top5": [
                {
                    "symbol": r.candidate.symbol,
                    "composite": round(r.score.composite, 1),
                    "quality": round(r.score.quality, 1),
                    "potential": round(r.score.potential, 1),
                    "cat": r.candidate.category,
                    "venue": r.candidate.extra.get("venue")
                    or ("alpha" if r.candidate.source == "binance_alpha" else "spot"),
                }
                for r in survivors[:5]
            ],
            "paper_mode": cfg.paper_mode,
            "live_armed": cfg.live_armed and not cfg.paper_mode,
            "alpha_enabled": cfg.alpha_enabled,
            "funding": funding,
        }
        store.finish_run(run_id, "ok", summary)
        msg = (
            f"YOLO #{run_id} live={summary['live_armed']} eq=${summary['equity_usd']} "
            f"alpha_pass={alpha_n} holds={summary['holdings']} fills={summary['fills']}"
        )
        notify(cfg, msg)
        logger.info(msg)
        return {
            "run_id": run_id,
            "summary": summary,
            "basket": basket_dict,
            "pm": pm,
            "ranked": survivors[:30],
        }
    except Exception as e:
        store.finish_run(run_id, "error", {"error": str(e)})
        logger.exception(f"[yolo] run failed: {e}")
        raise
    finally:
        http.close()


def maintain_forever(cfg: YoloConfig | None = None) -> None:
    cfg = cfg or YoloConfig()
    store = YoloStore(cfg.db_path)
    logger.info(
        f"[yolo] loop every {cfg.loop_hours}h paper={cfg.paper_mode} live={cfg.live_armed} alpha={cfg.alpha_enabled}"
    )
    while True:
        prev = store.latest_basket()
        out = run_once(cfg)
        cur = out["basket"]
        if prev:
            prev_ids = {s["coin_id"] for s in prev.get("slots", [])}
            cur_ids = {s["coin_id"] for s in cur.get("slots", [])}
            added = cur_ids - prev_ids
            removed = prev_ids - cur_ids
            if added or removed:
                notify(cfg, f"YOLO basket delta +{added} -{removed}")
        sleep_s = max(300.0, cfg.loop_hours * 3600)
        logger.info(f"[yolo] sleeping {sleep_s:.0f}s")
        time.sleep(sleep_s)


def print_basket(basket: dict[str, Any]) -> None:
    print(json.dumps(basket, indent=2))
