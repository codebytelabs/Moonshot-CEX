"""YOLO portfolio API routes — mount on main FastAPI app."""

from __future__ import annotations

import json
import sqlite3

from fastapi import APIRouter, HTTPException
from loguru import logger

from yolo.config import YoloConfig
from yolo.ledger import Ledger
from yolo.pipeline import run_once
from yolo.store import YoloStore

router = APIRouter(prefix="/api/yolo", tags=["yolo"])


@router.get("/status")
def yolo_status():
    cfg = YoloConfig()
    ledger = Ledger(cfg.db_path)
    snap = ledger.latest_snapshot()
    store = YoloStore(cfg.db_path)
    basket = store.latest_basket()
    uni = (snap or {}).get("universe_top") or []
    alpha_n = sum(1 for u in uni if u.get("venue") == "alpha")
    return {
        "ok": True,
        "paper_mode": cfg.paper_mode,
        "live_armed": bool(cfg.live_armed and not cfg.paper_mode),
        "alpha_enabled": cfg.alpha_enabled,
        "equity_usd": (snap or {}).get("equity_usd") or cfg.equity_usd,
        "cash_usd": (snap or {}).get("cash_usd"),
        "invested_usd": (snap or {}).get("invested_usd"),
        "holdings_n": len((snap or {}).get("holdings") or []),
        "universe_n": len(uni),
        "alpha_in_universe": alpha_n,
        "has_basket": basket is not None,
        "db": str(cfg.db_path),
        "actions": (snap or {}).get("actions_summary"),
    }


@router.get("/portfolio")
def yolo_portfolio():
    cfg = YoloConfig()
    snap = Ledger(cfg.db_path).latest_snapshot()
    if not snap:
        raise HTTPException(404, "No PM snapshot yet — run a YOLO cycle")
    return snap


@router.get("/universe")
def yolo_universe(limit: int = 40):
    """Latest scored universe from DB scores table (Spot + Alpha)."""
    cfg = YoloConfig()
    store = YoloStore(cfg.db_path)
    snap = Ledger(cfg.db_path).latest_snapshot()
    if snap and snap.get("universe_top"):
        return {"items": snap["universe_top"][:limit], "source": "snapshot"}
    # fallback: latest run scores
    with sqlite3.connect(store.db_path) as c:
        c.row_factory = sqlite3.Row
        rows = c.execute(
            "SELECT payload_json FROM scores WHERE run_id=(SELECT MAX(id) FROM runs) ORDER BY composite DESC LIMIT ?",
            (limit,),
        ).fetchall()
    items = [json.loads(r["payload_json"]) for r in rows]
    items.sort(
        key=lambda x: float(x.get("gem_rank") or x.get("potential") or x.get("composite") or 0),
        reverse=True,
    )
    return {"items": items[:limit], "source": "scores"}


@router.get("/basket")
def yolo_basket():
    b = YoloStore(YoloConfig().db_path).latest_basket()
    if not b:
        raise HTTPException(404, "No basket yet")
    return b


@router.get("/orders")
def yolo_orders(limit: int = 40):
    return {"orders": Ledger(YoloConfig().db_path).recent_orders(limit)}


@router.get("/alpha/session")
def yolo_alpha_session():
    """Alpha autopilot session status (cookie-based retail fills)."""
    from yolo.alpha_session import AlphaSessionTrader, session_armed

    cfg = YoloConfig()
    trader = AlphaSessionTrader(cfg)
    ping = trader.ping() if session_armed(cfg) else {"ok": False, "armed": False, "error": "no_cookie"}
    return {
        "alpha_enabled": cfg.alpha_enabled,
        "alpha_only_live": cfg.alpha_only_live,
        "session_present": session_armed(cfg),
        "autopilot_armed": bool(cfg.alpha_only_live and ping.get("ok")),
        "ping": ping,
        "session_file": str(__import__("yolo.alpha_session", fromlist=["SESSION_FILE"]).SESSION_FILE),
        "how": "Paste BINANCE_WEB_COOKIE (+ optional BINANCE_CSRF) into data/yolo/alpha_session.env then restart moonshot-yolo",
    }


@router.get("/equity/history")
def yolo_equity_history(limit: int = 200):
    hist = Ledger(YoloConfig().db_path).equity_history(limit)
    peak = max((p["v"] for p in hist), default=0.0)
    return {"history": hist, "peak": peak, "n": len(hist)}


@router.get("/dashboard")
def yolo_dashboard():
    """Fund command-center payload: book + research gems + NAV + last run."""
    cfg = YoloConfig()
    ledger = Ledger(cfg.db_path)
    store = YoloStore(cfg.db_path)
    snap = ledger.latest_snapshot() or {}
    hist = ledger.equity_history(120)
    peak = max((p["v"] for p in hist), default=float(snap.get("equity_usd") or 0))

    # Research gems with five-pillar scores (latest run)
    gems: list[dict] = []
    last_run: dict | None = None
    try:
        with sqlite3.connect(store.db_path) as c:
            c.row_factory = sqlite3.Row
            run = c.execute(
                "SELECT id, started_at, finished_at, status, summary_json FROM runs ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if run:
                summary = {}
                if run["summary_json"]:
                    try:
                        summary = json.loads(run["summary_json"])
                    except Exception:
                        summary = {}
                last_run = {
                    "id": run["id"],
                    "started_at": run["started_at"],
                    "finished_at": run["finished_at"],
                    "status": run["status"],
                    "summary": summary,
                }
                rows = c.execute(
                    "SELECT payload_json FROM scores WHERE run_id=? ORDER BY composite DESC LIMIT 80",
                    (run["id"],),
                ).fetchall()
                gems = [json.loads(r["payload_json"]) for r in rows]
                gems = [g for g in gems if g.get("gate_passed", True)]
                gems.sort(
                    key=lambda x: float(
                        x.get("gem_rank") or x.get("potential") or x.get("composite") or 0
                    ),
                    reverse=True,
                )
                # Quality floor: avoid ranking pure junk on buzz alone
                gems = [
                    g
                    for g in gems
                    if float(g.get("quality") or g.get("composite") or 0) >= 40
                    or float(g.get("potential") or 0) >= 55
                ]
    except Exception as e:
        logger.warning(f"[yolo.dashboard] scores: {e}")

    if not gems and snap.get("universe_top"):
        gems = list(snap["universe_top"])

    uni = snap.get("universe_top") or gems
    alpha_n = sum(1 for u in uni if u.get("venue") == "alpha" or u.get("alpha_only"))
    spot_n = sum(1 for u in uni if not (u.get("venue") == "alpha" or u.get("alpha_only")))

    from yolo.alpha_session import AlphaSessionTrader, session_armed

    alpha_sess = {"session_present": session_armed(cfg), "alpha_only_live": cfg.alpha_only_live}
    if alpha_sess["session_present"]:
        alpha_sess["ping"] = AlphaSessionTrader(cfg).ping()
        alpha_sess["autopilot_armed"] = bool(cfg.alpha_only_live and alpha_sess["ping"].get("ok"))
    else:
        alpha_sess["autopilot_armed"] = False

    return {
        "ok": True,
        "desk": "yolo_spot_alpha",
        "paper_mode": cfg.paper_mode,
        "live_armed": bool(cfg.live_armed and not cfg.paper_mode),
        "alpha_enabled": cfg.alpha_enabled,
        "alpha_session": alpha_sess,
        "equity_usd": snap.get("equity_usd") or cfg.equity_usd,
        "cash_usd": snap.get("cash_usd"),
        "invested_usd": snap.get("invested_usd"),
        "peak_equity": peak,
        "holdings": snap.get("holdings") or [],
        "watchlist": snap.get("watchlist") or [],
        "fills": snap.get("fills") or [],
        "orders": ledger.recent_orders(25),
        "actions_summary": snap.get("actions_summary") or {},
        "gems": gems[:30],
        "universe_n": len(uni),
        "alpha_in_universe": alpha_n,
        "spot_in_universe": spot_n,
        "equity_history": hist,
        "last_run": last_run,
        "basket": store.latest_basket(),
    }


@router.post("/run")
def yolo_run():
    """Trigger one YOLO cycle (uses env YOLO_PAPER / YOLO_LIVE)."""
    try:
        out = run_once(YoloConfig())
        return {"ok": True, "summary": out["summary"], "pm": out.get("pm")}
    except Exception as e:
        logger.exception("yolo run failed")
        raise HTTPException(500, str(e)) from e
