"""Lean FastAPI server for Moonshot-CEX v10 (Apex Crypto) on 127.0.0.1:8003."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

from fastapi import FastAPI, Header, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from src.apex.broker import BinanceLiveBroker, PaperExchangeBroker
from src.apex.config import ApexConfig
from src.apex.market_data import ApexWarehouse, BinancePublicDataClient
from src.apex.scheduler import COL_NAV_SNAPSHOTS, ApexScheduler

logger = logging.getLogger("apex.server")

REPO_ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = REPO_ROOT / ".env"
DEFAULT_AUDIT_PATH = REPO_ROOT / "data" / "apex_v10_quant_audit.json"
DEFAULT_FRONTEND_INDEX = REPO_ROOT / "frontend" / "apex" / "index.html"

APP_VERSION = "10.0.0"
SERVICE_NAME = "moonshot-cex-apex"
_MONGO_TIMEOUT_MS = 2500
_MONGO_PING_TIMEOUT_SEC = 2.5
_EPS = 1e-9


def _load_dotenv_if_present() -> None:
    if not ENV_FILE.is_file():
        return
    try:
        from dotenv import load_dotenv

        load_dotenv(ENV_FILE, override=False)
    except Exception as exc:  # pragma: no cover - optional runtime convenience
        logger.debug("Skipping .env load: %s", exc)


def _is_truthy(raw: str | None) -> bool:
    if raw is None:
        return False
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _resolve_mongo_settings(cfg: ApexConfig) -> tuple[str, str]:
    uri = (
        os.getenv("MONGO_URL")
        or os.getenv("APEX_MONGO_URI")
        or cfg.mongo_uri
        or "mongodb://127.0.0.1:27017"
    ).strip()
    db_name = (
        os.getenv("APEX_DB_NAME")
        or os.getenv("APEX_MONGO_DB")
        or cfg.mongo_db
        or "moonshot_cex_apex"
    ).strip()
    return uri, db_name


async def _connect_mongo(uri: str, db_name: str) -> tuple[Any | None, Any | None, bool]:
    """Connect to MongoDB with short timeout; fall back cleanly to in-memory mode."""
    try:
        from motor.motor_asyncio import AsyncIOMotorClient
    except Exception as exc:
        logger.warning("motor unavailable (%s); running in-memory", exc)
        return None, None, False

    client = None
    try:
        client = AsyncIOMotorClient(
            uri,
            serverSelectionTimeoutMS=_MONGO_TIMEOUT_MS,
            connectTimeoutMS=_MONGO_TIMEOUT_MS,
            socketTimeoutMS=5000,
        )
        await asyncio.wait_for(
            client.admin.command("ping"),
            timeout=_MONGO_PING_TIMEOUT_SEC,
        )
        return client, client[db_name], True
    except Exception as exc:
        logger.warning("MongoDB unreachable (%s); falling back to in-memory mode", exc)
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
        return None, None, False


class ConnectionManager:
    """Safe WebSocket hub that prunes broken clients without traceback spam."""

    def __init__(self) -> None:
        self._connections: set[WebSocket] = set()

    @property
    def active_count(self) -> int:
        return len(self._connections)

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self._connections.add(websocket)

    def disconnect(self, websocket: WebSocket) -> None:
        self._connections.discard(websocket)

    async def broadcast(self, message: Mapping[str, Any]) -> int:
        """Broadcast JSON payload to all active sockets; prune any failing socket."""
        if not self._connections:
            return 0
        payload = dict(message)
        stale: list[WebSocket] = []
        sent = 0
        for ws in list(self._connections):
            try:
                await ws.send_json(payload)
                sent += 1
            except Exception as exc:
                stale.append(ws)
                logger.debug(
                    "Pruning broken WebSocket client (%s): %s",
                    type(exc).__name__,
                    exc,
                )
        for ws in stale:
            self._connections.discard(ws)
        return sent

    async def close_all(self) -> None:
        for ws in list(self._connections):
            try:
                await ws.close()
            except Exception:
                pass
            finally:
                self._connections.discard(ws)


class EmergencyHaltRequest(BaseModel):
    halted: bool


def _quote_mark_from_dict(quote: Any) -> float:
    if quote is None:
        return 0.0
    mark = float(getattr(quote, "mark_price", 0.0) or 0.0)
    if mark > 0:
        return mark
    bid = float(getattr(quote, "spot_bid", 0.0) or 0.0)
    ask = float(getattr(quote, "spot_ask", 0.0) or 0.0)
    return 0.5 * (bid + ask) if (bid > 0 and ask > 0) else 0.0


def _compute_regime_metrics(scheduler: ApexScheduler) -> dict[str, Any]:
    quotes = getattr(scheduler, "_last_quotes", {}) or {}
    btc_q = quotes.get("BTCUSDT")
    btc_price = _quote_mark_from_dict(btc_q) if btc_q is not None else None

    alloc = getattr(scheduler, "latest_trend_allocation", None) or {}
    breakdown = alloc.get("signal_breakdown") or {}
    btc_bd = breakdown.get("BTCUSDT") if isinstance(breakdown, dict) else None
    btc_vs_ema200 = None
    btc_ret20 = None
    if isinstance(btc_bd, dict):
        close = float(btc_bd.get("close") or 0.0)
        ema200 = float(btc_bd.get("ema200") or 0.0)
        if close > 0 and ema200 > 0:
            btc_vs_ema200 = (close / ema200) - 1.0
        if btc_price is None and close > 0:
            btc_price = close
        if btc_bd.get("ret_20d") is not None:
            btc_ret20 = float(btc_bd["ret_20d"])
        elif btc_bd.get("ret_60d") is not None:
            btc_ret20 = float(btc_bd["ret_60d"])

    # Fallback BTC 20d return from warehouse if available
    if btc_ret20 is None:
        warehouse = getattr(scheduler, "warehouse", None)
        if warehouse is not None and hasattr(warehouse, "read_klines"):
            try:
                btc_df = warehouse.read_klines("BTCUSDT", "1d", market="futures")
                if btc_df is not None and len(btc_df) >= 21 and "close" in btc_df.columns:
                    c_now = float(btc_df["close"].iloc[-1])
                    c_20 = float(btc_df["close"].iloc[-21])
                    if c_20 > 0:
                        btc_ret20 = (c_now / c_20) - 1.0
                    if btc_price is None and c_now > 0:
                        btc_price = c_now
                    if btc_vs_ema200 is None and len(btc_df) >= 20:
                        ema = float(btc_df["close"].ewm(span=200, adjust=False).mean().iloc[-1])
                        if ema > 0 and c_now > 0:
                            btc_vs_ema200 = (c_now / ema) - 1.0
            except Exception:
                pass

    vol_7d = float(alloc.get("vol_7d") or 0.0)
    vol_30d = float(alloc.get("vol_30d") or 0.0)
    vol_90d = float(alloc.get("vol_90d") or 0.0)

    if btc_vs_ema200 is not None:
        regime_label = "RISK_ON" if btc_vs_ema200 >= 0 else "RISK_OFF"
    else:
        gross = float(alloc.get("gross_exposure") or 0.0)
        regime_label = "RISK_ON" if gross > 0.0 else "DEFENSIVE"

    return {
        "label": regime_label,
        "btc_price": btc_price,
        "btc_vs_ema200": btc_vs_ema200,
        "btc_ret20": btc_ret20,
        "vol_7d": vol_7d,
        "vol_30d": vol_30d,
        "vol_90d": vol_90d,
        "ex_ante_vol": float(alloc.get("ex_ante_vol") or 0.0),
    }


def _compute_portfolio_breakdown(scheduler: ApexScheduler) -> dict[str, Any]:
    broker = scheduler.broker
    quotes = getattr(scheduler, "_last_quotes", {}) or {}
    snap = getattr(scheduler, "_last_snapshot", None)
    start_eq = float(scheduler.cfg.starting_equity_usd)
    nav_usd = float(snap.nav_usd) if snap is not None else float(getattr(broker, "cash_usd", start_eq))
    cash_usd = float(snap.cash_usd) if snap is not None else float(getattr(broker, "cash_usd", start_eq))
    spot_mv_usd = float(snap.spot_mv_usd) if snap is not None else 0.0
    perp_margin_usd = float(snap.perp_margin_usd) if snap is not None else 0.0
    perp_upnl_usd = float(snap.perp_upnl_usd) if snap is not None else 0.0
    accrued_funding_usd = float(snap.accrued_funding_usd) if snap is not None else float(getattr(broker, "accrued_funding_usd", 0.0))
    cumulative_fees_usd = float(snap.cumulative_fees_usd) if snap is not None else float(getattr(broker, "cumulative_fees_usd", 0.0))

    carry_slots = getattr(broker, "carry_slots", {}) or {}
    carry_qty_by_sym = {sym: float(slot.spot_qty) for sym, slot in carry_slots.items()}
    raw_spot_pos = (
        dict(snap.spot_positions)
        if snap is not None
        else dict(getattr(broker, "spot_positions", {}) or {})
    )
    trend_spot_qty = dict(getattr(broker, "_trend_spot_qty", {}) or {})

    spot_holdings: list[dict[str, Any]] = []
    trend_usd = 0.0
    carry_spot_usd = 0.0
    carry_margin_usd = 0.0

    for sym in sorted(raw_spot_pos):
        qty = float(raw_spot_pos[sym])
        if qty <= _EPS:
            continue
        q = quotes.get(sym)
        mark = _quote_mark_from_dict(q)
        if mark <= 0:
            last_marks = getattr(broker, "_last_mark_prices", {}) or {}
            mark = float(last_marks.get(sym, 0.0))
        mv = qty * mark
        c_qty = min(qty, carry_qty_by_sym.get(sym, 0.0))
        t_qty = trend_spot_qty.get(sym, max(0.0, qty - c_qty))
        t_mv = t_qty * mark
        c_mv = c_qty * mark
        trend_usd += t_mv
        carry_spot_usd += c_mv
        weight_pct = (mv / nav_usd) if nav_usd > _EPS else 0.0
        spot_holdings.append(
            {
                "symbol": sym,
                "qty": qty,
                "trend_qty": t_qty,
                "carry_qty": c_qty,
                "mark_price": mark,
                "market_value_usd": mv,
                "trend_value_usd": t_mv,
                "carry_value_usd": c_mv,
                "weight_pct": weight_pct,
                "sleeve": "BOTH" if (t_qty > _EPS and c_qty > _EPS) else ("CARRY" if c_qty > _EPS else "TREND"),
            }
        )

    carry_pairs: list[dict[str, Any]] = []
    for sym, slot in sorted(carry_slots.items()):
        slot_dict = slot.to_dict() if hasattr(slot, "to_dict") else dict(slot)
        q = quotes.get(sym)
        mark = _quote_mark_from_dict(q)
        margin = float(slot_dict.get("perp_margin_usd") or slot_dict.get("notional_usd") or 0.0)
        carry_margin_usd += margin
        spot_leg_val = float(slot_dict.get("spot_qty") or 0.0) * mark if mark > 0 else float(slot_dict.get("notional_usd") or 0.0)
        basis_bps = float(q.basis_bps) if q is not None else float(slot_dict.get("entry_basis_bps") or 0.0)
        funding_rate_8h = float(q.funding_rate_8h) if q is not None else 0.0
        margin_health = (margin + (margin - float(slot_dict.get("perp_qty") or 0.0) * mark)) / margin if (margin > _EPS and mark > 0) else 1.0
        carry_pairs.append(
            {
                **slot_dict,
                "mark_price": mark,
                "spot_value_usd": spot_leg_val,
                "current_basis_bps": basis_bps,
                "funding_rate_8h": funding_rate_8h,
                "current_apr": funding_rate_8h * 1095.0,
                "margin_health_ratio": margin_health,
            }
        )

    if carry_margin_usd <= _EPS and perp_margin_usd > _EPS:
        carry_margin_usd = perp_margin_usd
    carry_total_usd = carry_spot_usd + carry_margin_usd

    denom = nav_usd if nav_usd > _EPS else 1.0
    return {
        "ts": _utc_now_iso(),
        "mode": scheduler.cfg.execution_mode,
        "nav_usd": nav_usd,
        "starting_equity_usd": start_eq,
        "cash_usd": cash_usd,
        "spot_mv_usd": spot_mv_usd,
        "perp_margin_usd": perp_margin_usd,
        "perp_upnl_usd": perp_upnl_usd,
        "accrued_funding_usd": accrued_funding_usd,
        "cumulative_fees_usd": cumulative_fees_usd,
        "spot_holdings": spot_holdings,
        "carry_pairs": carry_pairs,
        "allocation": {
            "trend_usd": trend_usd,
            "trend_pct": trend_usd / denom,
            "carry_spot_usd": carry_spot_usd,
            "carry_margin_usd": carry_margin_usd,
            "carry_total_usd": carry_total_usd,
            "carry_pct": carry_total_usd / denom,
            "cash_usd": cash_usd,
            "cash_pct": cash_usd / denom,
        },
    }


def _build_carry_scanner_rows(scheduler: ApexScheduler) -> list[dict[str, Any]]:
    quotes = getattr(scheduler, "_last_quotes", {}) or {}
    carry_slots = getattr(scheduler.broker, "carry_slots", {}) or {}
    cfg = scheduler.cfg
    rows: list[dict[str, Any]] = []

    warehouse = getattr(scheduler, "warehouse", None)
    for sym in cfg.carry_universe:
        q = quotes.get(sym)
        if q is None:
            continue
        rate_8h = float(q.funding_rate_8h)
        spot_apr = rate_8h * 1095.0
        avg_24h_apr = spot_apr
        avg_72h_apr = spot_apr

        if warehouse is not None and hasattr(warehouse, "read_funding"):
            try:
                fdf = warehouse.read_funding(sym)
                if fdf is not None and not fdf.empty and "funding_rate" in fdf.columns:
                    vals = [float(x) for x in fdf["funding_rate"].tail(9).tolist()]
                    if len(vals) >= 3:
                        avg_24h_apr = (sum(vals[-3:]) / 3.0) * 1095.0
                    if len(vals) >= 9:
                        avg_72h_apr = (sum(vals[-9:]) / 9.0) * 1095.0
            except Exception:
                pass

        oi_usd = float(q.open_interest_usd)
        basis_bps = float(q.basis_bps)
        is_active = sym in carry_slots
        gate_reasons: list[str] = []
        if oi_usd < cfg.carry_min_oi_usd:
            gate_reasons.append("oi_low")
        if basis_bps < cfg.carry_min_basis_bps:
            gate_reasons.append("neg_basis")
        if avg_24h_apr < cfg.carry_entry_apr_24h:
            gate_reasons.append("apr_24h_low")
        if avg_72h_apr < cfg.carry_entry_apr_72h:
            gate_reasons.append("apr_72h_low")

        if is_active:
            status = "active"
            slot = carry_slots[sym]
            avg_24h_apr = float(getattr(slot, "avg_24h_apr", avg_24h_apr) or avg_24h_apr)
            avg_72h_apr = float(getattr(slot, "avg_72h_apr", avg_72h_apr) or avg_72h_apr)
        elif not gate_reasons:
            status = "eligible"
        else:
            status = "gated"

        rows.append(
            {
                "symbol": sym,
                "status": status,
                "gate_reasons": gate_reasons,
                "funding_rate_8h": rate_8h,
                "spot_apr": spot_apr,
                "avg_24h_apr": avg_24h_apr,
                "avg_72h_apr": avg_72h_apr,
                "basis_bps": basis_bps,
                "open_interest_usd": oi_usd,
                "mark_price": _quote_mark_from_dict(q),
            }
        )

    status_rank = {"active": 0, "eligible": 1, "gated": 2}
    rows.sort(key=lambda r: (status_rank.get(r["status"], 9), -r["avg_24h_apr"], -r["spot_apr"]))
    return rows


def create_app(
    *,
    scheduler: ApexScheduler | None = None,
    db: Any | None = None,
    audit_path: Path | None = None,
    frontend_index: Path | None = None,
) -> FastAPI:
    """Create the Moonshot-CEX v10 FastAPI application."""
    ws_manager = ConnectionManager()
    resolved_audit_path = Path(audit_path) if audit_path is not None else DEFAULT_AUDIT_PATH
    resolved_frontend_index = Path(frontend_index) if frontend_index is not None else DEFAULT_FRONTEND_INDEX

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        _load_dotenv_if_present()
        app.state.started_monotonic = time.monotonic()
        app.state.ws_manager = ws_manager

        owns_scheduler = scheduler is None
        owns_mongo = False
        mongo_client = None
        active_db = db
        data_client = None

        if scheduler is not None:
            app.state.scheduler = scheduler
            app.state.cfg = scheduler.cfg
            app.state.db = active_db if active_db is not None else getattr(scheduler, "db", None)
            app.state.mongo_connected = app.state.db is not None
            yield
            await ws_manager.close_all()
            return

        cfg = ApexConfig.from_env()
        mongo_uri, mongo_db_name = _resolve_mongo_settings(cfg)
        if active_db is None:
            mongo_client, active_db, mongo_connected = await _connect_mongo(mongo_uri, mongo_db_name)
            owns_mongo = mongo_client is not None
        else:
            mongo_connected = True

        data_client = BinancePublicDataClient()
        warehouse = ApexWarehouse()
        broker = BinanceLiveBroker(cfg) if cfg.is_live_unlocked() else PaperExchangeBroker(cfg)
        active_scheduler = ApexScheduler(
            cfg=cfg,
            broker=broker,
            data_client=data_client,
            warehouse=warehouse,
            db=active_db,
            broadcast_fn=ws_manager.broadcast,
        )

        app.state.cfg = cfg
        app.state.db = active_db
        app.state.mongo_client = mongo_client
        app.state.mongo_connected = mongo_connected
        app.state.data_client = data_client
        app.state.scheduler = active_scheduler

        disable_loop = _is_truthy(os.getenv("APEX_DISABLE_BACKGROUND_LOOP"))
        try:
            await active_scheduler._hydrate_from_db()
        except Exception as exc:
            logger.warning("Scheduler hydration degraded to clean state: %s", exc)

        if not disable_loop:
            active_scheduler.start()
            logger.info(
                "ApexScheduler started (profile=%s, mode=%s, mongo=%s)",
                cfg.profile,
                cfg.execution_mode,
                mongo_connected,
            )
        else:
            logger.info("APEX_DISABLE_BACKGROUND_LOOP enabled; scheduler loop not started")

        try:
            yield
        finally:
            if owns_scheduler:
                try:
                    await active_scheduler.stop()
                except Exception as exc:
                    logger.warning("Error stopping scheduler: %s", exc)
            await ws_manager.close_all()
            if data_client is not None:
                try:
                    await data_client.close()
                except Exception as exc:
                    logger.warning("Error closing BinancePublicDataClient: %s", exc)
            if owns_mongo and mongo_client is not None:
                try:
                    mongo_client.close()
                except Exception:
                    pass

    app = FastAPI(
        title="Moonshot-CEX v10 Apex Crypto API",
        version=APP_VERSION,
        lifespan=lifespan,
    )
    app.state.ws_manager = ws_manager
    app.state.started_monotonic = time.monotonic()
    app.state.mongo_connected = db is not None
    if scheduler is not None:
        app.state.scheduler = scheduler
        app.state.cfg = scheduler.cfg
        app.state.db = db if db is not None else getattr(scheduler, "db", None)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def _get_scheduler() -> ApexScheduler:
        sched = getattr(app.state, "scheduler", None)
        if sched is None:
            raise HTTPException(status_code=503, detail="Apex scheduler not initialized")
        return sched

    def _uptime_sec() -> float:
        started = float(getattr(app.state, "started_monotonic", time.monotonic()))
        return round(max(0.0, time.monotonic() - started), 2)

    @app.get("/")
    async def serve_cockpit() -> FileResponse:
        if not resolved_frontend_index.is_file():
            raise HTTPException(status_code=404, detail="Cockpit index.html not found")
        return FileResponse(resolved_frontend_index, media_type="text/html")

    @app.get("/api/apex/health")
    async def get_health() -> dict[str, Any]:
        sched = _get_scheduler()
        cfg = sched.cfg
        return {
            "ok": True,
            "service": SERVICE_NAME,
            "version": APP_VERSION,
            "profile": cfg.profile,
            "trend_mode": cfg.trend_mode,
            "execution_mode": cfg.execution_mode,
            "live_armed": bool(cfg.live_armed),
            "halted": bool(sched.halted),
            "mongo_connected": bool(getattr(app.state, "mongo_connected", False)),
            "uptime_sec": _uptime_sec(),
        }

    @app.get("/api/apex/state")
    async def get_state() -> dict[str, Any]:
        sched = _get_scheduler()
        summary = dict(sched.get_state_summary())
        portfolio = _compute_portfolio_breakdown(sched)
        regime = _compute_regime_metrics(sched)
        summary["regime"] = regime
        summary["btc_price"] = regime["btc_price"]
        summary["btc_vs_ema200"] = regime["btc_vs_ema200"]
        summary["btc_ret20"] = regime["btc_ret20"]
        summary["vol_7d"] = regime["vol_7d"]
        summary["vol_30d"] = regime["vol_30d"]
        summary["vol_90d"] = regime["vol_90d"]
        summary["active_trend_gross_pct"] = portfolio["allocation"]["trend_pct"]
        summary["active_carry_pct"] = portfolio["allocation"]["carry_pct"]
        summary["mongo_connected"] = bool(getattr(app.state, "mongo_connected", False))
        summary["uptime_sec"] = _uptime_sec()
        return summary

    @app.get("/api/apex/portfolio")
    async def get_portfolio() -> dict[str, Any]:
        sched = _get_scheduler()
        return _compute_portfolio_breakdown(sched)

    @app.get("/api/apex/sleeves")
    async def get_sleeves() -> dict[str, Any]:
        sched = _get_scheduler()
        alloc = getattr(sched, "latest_trend_allocation", None) or {}
        quotes = getattr(sched, "_last_quotes", {}) or {}
        held_weights: dict[str, float] = {}
        try:
            held_weights = {
                k: float(v) for k, v in (sched._current_trend_weights(quotes) if quotes else {}).items()
            }
        except Exception:
            held_weights = {}

        breakdown = alloc.get("signal_breakdown") or {}
        hrp_weights = alloc.get("hrp_weights") or {}
        target_weights = alloc.get("target_weights") or {}
        trend_rows: list[dict[str, Any]] = []
        for sym in sched.cfg.core_majors:
            bd = breakdown.get(sym, {}) if isinstance(breakdown, dict) else {}
            if not isinstance(bd, dict):
                bd = {}
            trend_rows.append(
                {
                    "symbol": sym,
                    "above_ema200": bool(bd.get("above_ema200", False)),
                    "close": bd.get("close"),
                    "ema200": bd.get("ema200"),
                    "ret_60d": bd.get("ret_60d"),
                    "ret_120d": bd.get("ret_120d"),
                    "score_60_120": bd.get("score_60_120"),
                    "rank": bd.get("rank"),
                    "selected": bool(bd.get("selected", False)),
                    "signal": float(bd.get("signal", 0.0) or 0.0),
                    "hrp_weight": float(hrp_weights.get(sym, 0.0) or 0.0),
                    "target_weight": float(target_weights.get(sym, 0.0) or 0.0),
                    "held_weight": float(held_weights.get(sym, 0.0) or 0.0),
                }
            )

        portfolio = _compute_portfolio_breakdown(sched)
        return {
            "ts": _utc_now_iso(),
            "trend_sleeve": {
                "trend_mode": sched.cfg.trend_mode,
                "profile": sched.cfg.profile,
                "vol_target": sched.cfg.vol_target,
                "gross_exposure": float(alloc.get("gross_exposure") or 0.0),
                "idle_cash_pct": float(alloc.get("idle_cash_pct") or 1.0),
                "dd_governor_state": alloc.get("dd_governor_state", "NOMINAL"),
                "dd_multiplier": float(alloc.get("dd_multiplier", 1.0) or 1.0),
                "ex_ante_vol": float(alloc.get("ex_ante_vol") or 0.0),
                "vol_7d": float(alloc.get("vol_7d") or 0.0),
                "vol_30d": float(alloc.get("vol_30d") or 0.0),
                "vol_90d": float(alloc.get("vol_90d") or 0.0),
                "hrp_weights": hrp_weights,
                "target_weights": target_weights,
                "held_weights": held_weights,
                "matrix": trend_rows,
            },
            "carry_sleeve": {
                "max_slots": sched.cfg.carry_max_slots,
                "entry_apr_24h": sched.cfg.carry_entry_apr_24h,
                "entry_apr_72h": sched.cfg.carry_entry_apr_72h,
                "exit_apr_72h": sched.cfg.carry_exit_apr_72h,
                "min_oi_usd": sched.cfg.carry_min_oi_usd,
                "active_slots": portfolio["carry_pairs"],
                "scanner": _build_carry_scanner_rows(sched),
            },
        }

    @app.get("/api/apex/trades")
    async def get_trades(limit: int = Query(default=100, ge=1, le=1000)) -> dict[str, Any]:
        sched = _get_scheduler()
        broker = sched.broker
        raw_fills = list(getattr(broker, "fills", []) or [])
        fills = [
            f.to_dict() if hasattr(f, "to_dict") else dict(f)
            for f in reversed(raw_fills[-limit:])
        ]
        raw_funding = list(getattr(broker, "funding_events", []) or [])
        funding_events = [dict(ev) for ev in reversed(raw_funding[-limit:])]
        return {
            "limit": limit,
            "fill_count": len(fills),
            "funding_count": len(funding_events),
            "fills": fills,
            "funding_events": funding_events,
        }

    @app.get("/api/apex/nav-history")
    async def get_nav_history(days: int = Query(default=90, ge=1, le=3650)) -> dict[str, Any]:
        sched = _get_scheduler()
        start_eq = float(sched.cfg.starting_equity_usd)
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
        docs: list[dict[str, Any]] = []

        active_db = getattr(app.state, "db", None)
        if active_db is None:
            active_db = getattr(sched, "db", None)
        if active_db is not None:
            try:
                col = active_db[COL_NAV_SNAPSHOTS]
                cursor = col.find({"ts": {"$gte": cutoff.isoformat()}})
                if hasattr(cursor, "sort"):
                    cursor = cursor.sort("ts", 1)
                if hasattr(cursor, "to_list"):
                    docs = [dict(d) for d in await cursor.to_list(length=5000)]
                elif hasattr(cursor, "__aiter__"):
                    docs = [dict(d) async for d in cursor]
                else:
                    docs = [dict(d) for d in cursor]
            except Exception as exc:
                logger.warning("Failed reading nav history from Mongo: %s", exc)
                docs = []

        docs.sort(key=lambda d: str(d.get("ts", "")))

        if not docs and getattr(sched, "_last_snapshot", None) is not None:
            snap = sched._last_snapshot
            docs = [
                {
                    "ts": snap.ts or _utc_now_iso(),
                    "nav_usd": float(snap.nav_usd),
                    "drawdown_pct": float(snap.drawdown_pct),
                    "dd_governor_state": snap.dd_governor_state.value,
                    "btc_benchmark_nav": start_eq,
                    "btc_price": _compute_regime_metrics(sched)["btc_price"],
                }
            ]

        base_nav = float(docs[0].get("nav_usd") or start_eq) if docs else start_eq
        base_btc = float(docs[0].get("btc_benchmark_nav") or base_nav) if docs else start_eq
        points: list[dict[str, Any]] = []
        for d in docs:
            nav = float(d.get("nav_usd") or start_eq)
            btc_nav = float(d.get("btc_benchmark_nav") or start_eq)
            points.append(
                {
                    "ts": str(d.get("ts", "")),
                    "nav_usd": nav,
                    "nav_norm": (nav / base_nav) * 100.0 if base_nav > _EPS else 100.0,
                    "btc_benchmark_nav": btc_nav,
                    "btc_norm": (btc_nav / base_btc) * 100.0 if base_btc > _EPS else 100.0,
                    "drawdown_pct": float(d.get("drawdown_pct") or 0.0),
                    "dd_governor_state": str(d.get("dd_governor_state") or "NOMINAL"),
                    "btc_price": d.get("btc_price"),
                }
            )

        return {
            "days": days,
            "count": len(points),
            "starting_equity_usd": start_eq,
            "points": points,
        }

    @app.get("/api/apex/nav-tieout")
    async def get_nav_tieout() -> dict[str, Any]:
        sched = _get_scheduler()
        try:
            report = await sched.run_tieout(persist=False)
        except TypeError:
            report = await sched.run_tieout()
        data = report.to_dict() if hasattr(report, "to_dict") else dict(report)
        checks = list(getattr(report, "checks", data.get("checks", [])) or [])
        breaks = list(getattr(report, "breaks", data.get("breaks", [])) or [])
        return {
            "ts": data.get("ts", _utc_now_iso()),
            "passed": bool(data.get("passed", False)),
            "break_count": int(data.get("break_count", len(breaks))),
            "checks": checks,
            "breaks": breaks,
            "diff_usd": float(data.get("diff_usd", 0.0)),
            "tolerance_usd": float(data.get("tolerance_usd", sched.cfg.nav_tieout_tolerance_usd)),
            "computed_nav_usd": float(data.get("computed_nav_usd", 0.0)),
            "reported_nav_usd": float(data.get("reported_nav_usd", 0.0)),
            "cash_usd": float(data.get("cash_usd", 0.0)),
            "spot_mv_usd": float(data.get("spot_mv_usd", 0.0)),
            "perp_margin_usd": float(data.get("perp_margin_usd", 0.0)),
            "perp_upnl_usd": float(data.get("perp_upnl_usd", 0.0)),
            "accrued_funding_usd": float(data.get("accrued_funding_usd", 0.0)),
            "cumulative_fees_usd": float(data.get("cumulative_fees_usd", 0.0)),
            "notes": list(data.get("notes") or []),
        }

    @app.get("/api/apex/audit")
    async def get_audit() -> JSONResponse:
        if not resolved_audit_path.is_file():
            return JSONResponse(
                status_code=404,
                content={"ok": False, "error": f"Audit file not found: {resolved_audit_path.name}"},
            )
        try:
            payload = json.loads(resolved_audit_path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Failed to parse quant audit JSON: {exc}") from exc
        return JSONResponse(content=payload)

    @app.get("/api/apex/promotion-gate")
    async def get_promotion_gate() -> dict[str, Any]:
        sched = _get_scheduler()
        report = await sched.get_promotion_gate()
        return report.to_dict() if hasattr(report, "to_dict") else dict(report)

    @app.post("/api/apex/rebalance/dry-run")
    async def post_rebalance_dry_run() -> dict[str, Any]:
        sched = _get_scheduler()
        return await sched.dry_run_rebalance()

    @app.post("/api/apex/emergency-halt")
    async def post_emergency_halt(
        payload: EmergencyHaltRequest,
        x_apex_admin_token: str | None = Header(default=None, alias="X-Apex-Admin-Token"),
    ) -> dict[str, Any]:
        expected_token = os.getenv("APEX_ADMIN_TOKEN", "").strip()
        if expected_token:
            supplied = (x_apex_admin_token or "").strip()
            if not supplied or not hmac.compare_digest(supplied, expected_token):
                raise HTTPException(status_code=401, detail="Invalid or missing X-Apex-Admin-Token")
        sched = _get_scheduler()
        await sched.set_halted(bool(payload.halted))
        return {
            "ok": True,
            "halted": bool(sched.halted),
            "ts": _utc_now_iso(),
        }

    @app.websocket("/ws")
    async def websocket_endpoint(websocket: WebSocket) -> None:
        await ws_manager.connect(websocket)
        try:
            sched = getattr(app.state, "scheduler", None)
            if sched is not None:
                await websocket.send_json(
                    {"type": "state_update", "data": sched.get_state_summary()}
                )
            while True:
                raw = await websocket.receive_text()
                if raw.strip().lower() == "ping":
                    await websocket.send_json({"type": "pong", "ts": _utc_now_iso()})
        except WebSocketDisconnect:
            pass
        except Exception as exc:
            logger.debug("WebSocket session ended (%s): %s", type(exc).__name__, exc)
        finally:
            ws_manager.disconnect(websocket)

    return app


app = create_app()


if __name__ == "__main__":  # pragma: no cover
    import uvicorn

    _load_dotenv_if_present()
    cfg = ApexConfig.from_env()
    uvicorn.run(
        "backend.apex_server:app",
        host=cfg.api_host,
        port=cfg.api_port,
        workers=1,
        log_level="info",
    )
