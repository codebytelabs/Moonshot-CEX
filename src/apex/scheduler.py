"""Deterministic UTC orchestration scheduler for Moonshot-CEX v10 (Apex Crypto)."""

from __future__ import annotations

import asyncio
import logging
import math
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping

import pandas as pd

from src.apex.allocator import compute_trend_allocation
from src.apex.bayesian_tracker import BayesianDecayTracker
from src.apex.carry_engine import HysteresisCarryEngine
from src.apex.config import ApexConfig
from src.apex.models import (
    DDGovernorState,
    MarketQuote,
    NavTieOutReport,
    PortfolioSnapshot,
    PromotionGateReport,
)
from src.apex.promotion_gate import evaluate_paper_to_live_gate
from src.apex.rebalancer import HysteresisRebalancer
from src.apex.reconciler import reconcile_nav
from src.apex.sentinel import RiskSentinel

logger = logging.getLogger(__name__)

COL_SCHEDULER_STATE = "apex_scheduler_state"
COL_RUNS = "apex_runs"
COL_NAV_SNAPSHOTS = "apex_nav_snapshots"
COL_FUNDING_EVENTS = "apex_funding_events"
COL_REBALANCES = "apex_rebalances"
COL_TIEOUTS = "apex_tieouts"
COL_SENTINEL_FLAGS = "apex_sentinel_flags"
COL_AUDIT_SNAPSHOTS = "apex_audit_snapshots"

_STATE_DOC_ID = "default"
_DEFAULT_POLL_INTERVAL_SEC = 30.0
_CARRY_HOURS_UTC: tuple[int, ...] = (0, 8, 16)
_CARRY_MINUTE_UTC = 2
_DAILY_HOUR_UTC = 0
_DAILY_MINUTE_UTC = 5
_WEEKLY_AUDIT_WEEKDAY = 6  # Sunday
_WEEKLY_AUDIT_HOUR_UTC = 1
_DEFAULT_MC_DD95_PCT = 0.20
_DEFAULT_BACKTEST_CORR = 0.0
_EPS = 1e-9


def _ensure_utc(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.now(timezone.utc)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _parse_iso_utc(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    return _ensure_utc(dt)


def _col(db: Any, name: str) -> Any:
    if db is None:
        return None
    try:
        return db[name]
    except (TypeError, KeyError):
        return getattr(db, name, None)


async def _db_find_one(db: Any, name: str, query: dict[str, Any]) -> dict[str, Any] | None:
    col = _col(db, name)
    if col is None:
        return None
    doc = await col.find_one(query)
    return dict(doc) if doc else None


async def _db_find_all(db: Any, name: str, query: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    col = _col(db, name)
    if col is None:
        return []
    cursor = col.find(query or {})
    if hasattr(cursor, "to_list") and callable(cursor.to_list):
        docs = await cursor.to_list(length=None)
    elif hasattr(cursor, "__aiter__"):
        docs = [doc async for doc in cursor]
    else:
        docs = list(cursor)
    return [dict(d) for d in docs]


async def _db_insert_one(db: Any, name: str, doc: dict[str, Any]) -> None:
    col = _col(db, name)
    if col is None:
        return
    await col.insert_one(dict(doc))


async def _db_replace_one(db: Any, name: str, query: dict[str, Any], doc: dict[str, Any]) -> None:
    col = _col(db, name)
    if col is None:
        return
    await col.replace_one(query, dict(doc), upsert=True)


def _next_15m_utc(now: datetime) -> datetime:
    base = now.replace(second=0, microsecond=0)
    add_min = 15 - (base.minute % 15)
    return base + timedelta(minutes=add_min)


def _next_carry_utc(now: datetime) -> datetime:
    for h in _CARRY_HOURS_UTC:
        candidate = now.replace(hour=h, minute=_CARRY_MINUTE_UTC, second=0, microsecond=0)
        if candidate > now:
            return candidate
    nxt = (now + timedelta(days=1)).replace(
        hour=_CARRY_HOURS_UTC[0], minute=_CARRY_MINUTE_UTC, second=0, microsecond=0
    )
    return nxt


def _next_daily_utc(now: datetime) -> datetime:
    candidate = now.replace(hour=_DAILY_HOUR_UTC, minute=_DAILY_MINUTE_UTC, second=0, microsecond=0)
    if candidate > now:
        return candidate
    return candidate + timedelta(days=1)


def _next_weekly_audit_utc(now: datetime) -> datetime:
    days_ahead = (_WEEKLY_AUDIT_WEEKDAY - now.weekday()) % 7
    candidate = (now + timedelta(days=days_ahead)).replace(
        hour=_WEEKLY_AUDIT_HOUR_UTC, minute=0, second=0, microsecond=0
    )
    if candidate <= now:
        candidate += timedelta(days=7)
    return candidate


def _quote_mark(quote: MarketQuote) -> float:
    if quote.mark_price > 0 and math.isfinite(quote.mark_price):
        return float(quote.mark_price)
    return 0.5 * (float(quote.spot_bid) + float(quote.spot_ask))


class ApexScheduler:
    """Event-driven deterministic UTC scheduler with MongoDB watermark hydration."""

    def __init__(
        self,
        cfg: ApexConfig,
        broker: Any,
        data_client: Any,
        warehouse: Any,
        db: Any = None,
        carry_engine: HysteresisCarryEngine | None = None,
        sentinel: RiskSentinel | None = None,
        bayesian: BayesianDecayTracker | None = None,
        broadcast_fn: Callable[[dict[str, Any]], Any] | None = None,
        *,
        poll_interval_sec: float = _DEFAULT_POLL_INTERVAL_SEC,
    ) -> None:
        self.cfg = cfg
        self.broker = broker
        self.data_client = data_client
        self.warehouse = warehouse
        self.db = db
        self.carry_engine = carry_engine or HysteresisCarryEngine(cfg)
        self.sentinel = sentinel or RiskSentinel(carry_engine=self.carry_engine)
        self.bayesian = bayesian
        self.broadcast_fn = broadcast_fn
        self.poll_interval_sec = float(poll_interval_sec)

        self.rebalancer = HysteresisRebalancer(
            hysteresis_band=cfg.hysteresis_band,
            min_order_usd=cfg.min_order_usd,
        )

        # Persisted watermarks & risk state
        self.last_daily_trend_date: str | None = None
        self.last_carry_epoch: str | None = None
        self.last_weekly_audit_sunday: str | None = None
        self.last_15m_slot: str | None = None
        self.carry_epoch_idx: int = 0
        self.peak_equity: float = float(cfg.starting_equity_usd)
        self.max_drawdown_pct: float = 0.0
        self.halted: bool = False
        self.cached_hrp: dict[str, float] | None = None
        self.cached_hrp_month: str | None = None
        self.started_at: str | None = None

        # Telemetry & audit state
        self.failed_unwinds: int = 0
        self.critical_errors: int = 0
        self.backtest_corr: float = _DEFAULT_BACKTEST_CORR
        self.human_approved: bool = False
        self.mc_dd95_pct: float = _DEFAULT_MC_DD95_PCT

        self.latest_trend_allocation: dict[str, Any] | None = None
        self.latest_tieout: NavTieOutReport | None = None
        self.latest_promotion_gate: PromotionGateReport | None = None
        self._last_snapshot: PortfolioSnapshot | None = None
        self._last_quotes: dict[str, MarketQuote] = {}
        self._btc_start_price: float | None = None
        self._btc_history: list[tuple[datetime, float]] = []
        self._run_count: int = 0
        self._hydrated: bool = False

        # Background task lifecycle
        self._running: bool = False
        self._task: asyncio.Task[None] | None = None
        self._stop_event: asyncio.Event | None = None

    def _universe_symbols(self) -> list[str]:
        seen: dict[str, None] = {}
        for sym in (*self.cfg.core_majors, *self.cfg.carry_universe):
            seen[sym] = None
        return list(seen.keys())

    async def _hydrate_from_db(self) -> None:
        """Restore broker ledger, watermarks, halt state, and HRP cache from MongoDB."""
        if self.db is not None:
            if hasattr(self.broker, "load_state"):
                await self.broker.load_state(self.db)

            if self.bayesian is not None and hasattr(self.bayesian, "load_priors"):
                await self.bayesian.load_priors(self.db)

            state_doc = await _db_find_one(self.db, COL_SCHEDULER_STATE, {"_id": _STATE_DOC_ID})
            if state_doc:
                self.halted = bool(state_doc.get("halted", False))
                self.peak_equity = max(
                    self.peak_equity,
                    float(state_doc.get("peak_equity", self.cfg.starting_equity_usd)),
                )
                self.max_drawdown_pct = float(state_doc.get("max_drawdown_pct", 0.0))
                self.last_carry_epoch = state_doc.get("last_carry_epoch")
                self.last_weekly_audit_sunday = state_doc.get("last_weekly_audit_sunday")
                self.last_15m_slot = state_doc.get("last_15m_slot")
                self.carry_epoch_idx = int(state_doc.get("carry_epoch_idx", 0))
                self.cached_hrp = state_doc.get("cached_hrp")
                self.cached_hrp_month = state_doc.get("cached_hrp_month")
                self.started_at = state_doc.get("started_at")
                self.latest_trend_allocation = state_doc.get("latest_trend_allocation")
                raw_tieout = state_doc.get("latest_tieout")
                if isinstance(raw_tieout, dict):
                    self.latest_tieout = NavTieOutReport(
                        ts=str(raw_tieout.get("ts", "")),
                        reported_nav_usd=float(raw_tieout.get("reported_nav_usd", 0.0)),
                        computed_nav_usd=float(raw_tieout.get("computed_nav_usd", 0.0)),
                        cash_usd=float(raw_tieout.get("cash_usd", 0.0)),
                        spot_mv_usd=float(raw_tieout.get("spot_mv_usd", 0.0)),
                        perp_margin_usd=float(raw_tieout.get("perp_margin_usd", 0.0)),
                        perp_upnl_usd=float(raw_tieout.get("perp_upnl_usd", 0.0)),
                        accrued_funding_usd=float(raw_tieout.get("accrued_funding_usd", 0.0)),
                        cumulative_fees_usd=float(raw_tieout.get("cumulative_fees_usd", 0.0)),
                        diff_usd=float(raw_tieout.get("diff_usd", 0.0)),
                        tolerance_usd=float(raw_tieout.get("tolerance_usd", self.cfg.nav_tieout_tolerance_usd)),
                        passed=bool(raw_tieout.get("passed", False)),
                        break_count=int(raw_tieout.get("break_count", 0)),
                        notes=list(raw_tieout.get("notes") or []),
                    )
                self.failed_unwinds = int(state_doc.get("failed_unwinds", 0))
                self.critical_errors = int(state_doc.get("critical_errors", 0))
                self.backtest_corr = float(state_doc.get("backtest_corr", _DEFAULT_BACKTEST_CORR))
                self.human_approved = bool(state_doc.get("human_approved", False))
                if state_doc.get("btc_start_price") is not None:
                    self._btc_start_price = float(state_doc["btc_start_price"])

            # Strictly anchor last_daily_trend_date ONLY to trigger == "daily_scheduled".
            # Bootstrap and manual runs MUST NEVER suppress the next 00:05 UTC cycle.
            runs = await _db_find_all(self.db, COL_RUNS)
            self._run_count = len(runs)

            daily_dates: list[str] = []
            carry_epochs: list[str] = []
            weekly_sundays: list[str] = []
            for run in runs:
                trigger = str(run.get("trigger", ""))
                run_dt = _parse_iso_utc(run.get("ts"))
                if trigger == "daily_scheduled":
                    d = run.get("date_utc") or (run_dt.strftime("%Y-%m-%d") if run_dt else None)
                    if d:
                        daily_dates.append(str(d))
                elif trigger == "carry_scheduled":
                    ep = run.get("epoch_key") or (run_dt.strftime("%Y-%m-%dT%H") if run_dt else None)
                    if ep:
                        carry_epochs.append(str(ep))
                elif trigger == "weekly_audit":
                    sd = run.get("sunday_utc") or (run_dt.strftime("%Y-%m-%d") if run_dt else None)
                    if sd:
                        weekly_sundays.append(str(sd))

            self.last_daily_trend_date = max(daily_dates) if daily_dates else None
            if carry_epochs:
                self.last_carry_epoch = max(
                    [ep for ep in (*carry_epochs, self.last_carry_epoch) if ep]
                )
            if weekly_sundays:
                self.last_weekly_audit_sunday = max(
                    [sd for sd in (*weekly_sundays, self.last_weekly_audit_sunday) if sd]
                )

        broker_hwm = float(getattr(self.broker, "high_water_mark_usd", 0.0))
        self.peak_equity = max(self.peak_equity, broker_hwm, float(self.cfg.starting_equity_usd))
        if hasattr(self.broker, "high_water_mark_usd"):
            self.broker.high_water_mark_usd = max(broker_hwm, self.peak_equity)
        self._hydrated = True

    async def _persist_scheduler_state(self, now_iso: str) -> None:
        if self.db is None:
            return
        doc: dict[str, Any] = {
            "_id": _STATE_DOC_ID,
            "halted": self.halted,
            "peak_equity": self.peak_equity,
            "max_drawdown_pct": self.max_drawdown_pct,
            "last_daily_trend_date": self.last_daily_trend_date,
            "last_carry_epoch": self.last_carry_epoch,
            "last_weekly_audit_sunday": self.last_weekly_audit_sunday,
            "last_15m_slot": self.last_15m_slot,
            "carry_epoch_idx": self.carry_epoch_idx,
            "cached_hrp": self.cached_hrp,
            "cached_hrp_month": self.cached_hrp_month,
            "started_at": self.started_at,
            "latest_trend_allocation": self.latest_trend_allocation,
            "latest_tieout": self.latest_tieout.to_dict() if self.latest_tieout else None,
            "latest_promotion_gate": (
                self.latest_promotion_gate.to_dict() if self.latest_promotion_gate else None
            ),
            "btc_start_price": self._btc_start_price,
            "failed_unwinds": self.failed_unwinds,
            "critical_errors": self.critical_errors,
            "backtest_corr": self.backtest_corr,
            "human_approved": self.human_approved,
            "updated_at": now_iso,
        }
        await _db_replace_one(self.db, COL_SCHEDULER_STATE, {"_id": _STATE_DOC_ID}, doc)

    async def _persist_all(self, now_iso: str) -> None:
        if self.db is None:
            return
        if hasattr(self.broker, "persist_state"):
            await self.broker.persist_state(self.db)
        await self._persist_scheduler_state(now_iso)

    async def _broadcast(self, event_type: str, payload: dict[str, Any]) -> None:
        if self.broadcast_fn is None:
            return
        msg = {"type": event_type, "data": payload}
        res = self.broadcast_fn(msg)
        if asyncio.iscoroutine(res):
            await res

    async def _fetch_quotes(self) -> dict[str, MarketQuote]:
        symbols = self._universe_symbols()
        quotes = await self.data_client.fetch_live_quotes(symbols)
        self._last_quotes = dict(quotes)
        return self._last_quotes

    def _load_core_ohlcv(self) -> dict[str, pd.DataFrame]:
        out: dict[str, pd.DataFrame] = {}
        for sym in self.cfg.core_majors:
            df = self.warehouse.read_klines(sym, "1d", market="futures")
            if df is not None and not df.empty:
                out[sym] = df
        return out

    def _load_funding_history(self) -> dict[str, list[float]]:
        hist: dict[str, list[float]] = {}
        for sym in self.cfg.carry_universe:
            df = self.warehouse.read_funding(sym)
            if df is not None and not df.empty and "funding_rate" in df.columns:
                hist[sym] = [float(x) for x in df["funding_rate"].tolist()]
        return hist

    def _update_btc_24h_return(self, now: datetime, quotes: Mapping[str, MarketQuote]) -> tuple[float, float | None]:
        btc_q = quotes.get("BTCUSDT")
        if btc_q is None:
            return 0.0, None
        btc_price = _quote_mark(btc_q)
        if self._btc_start_price is None:
            self._btc_start_price = btc_price
        self._btc_history.append((now, btc_price))
        cutoff = now - timedelta(hours=26)
        self._btc_history = [(t, p) for t, p in self._btc_history if t >= cutoff]

        target_ts = now - timedelta(hours=24)
        prior_24h = [p for t, p in self._btc_history if t <= target_ts]
        if prior_24h and prior_24h[-1] > 0:
            return (btc_price / prior_24h[-1]) - 1.0, btc_price

        btc_df = self.warehouse.read_klines("BTCUSDT", "1d", market="futures")
        if btc_df is not None and not btc_df.empty and "close" in btc_df.columns:
            ref = float(btc_df["close"].iloc[-1])
            if ref > 0:
                return (btc_price / ref) - 1.0, btc_price
        return 0.0, btc_price

    def _snapshot(self, quotes: Mapping[str, MarketQuote]) -> PortfolioSnapshot:
        dd_state = DDGovernorState.NOMINAL
        dd_mult = 1.0
        if self.latest_trend_allocation:
            raw_state = self.latest_trend_allocation.get("dd_governor_state", "NOMINAL")
            try:
                dd_state = DDGovernorState(raw_state)
            except ValueError:
                dd_state = DDGovernorState.NOMINAL
            dd_mult = float(self.latest_trend_allocation.get("dd_multiplier", 1.0))

        snap = self.broker.get_portfolio_snapshot(
            quotes, dd_governor_state=dd_state, dd_multiplier=dd_mult
        )
        self.peak_equity = max(self.peak_equity, float(snap.nav_usd))
        dd = (
            (float(snap.nav_usd) - self.peak_equity) / self.peak_equity
            if self.peak_equity > _EPS
            else 0.0
        )
        if dd < self.max_drawdown_pct:
            self.max_drawdown_pct = dd
        self._last_snapshot = snap
        return snap

    def _current_trend_weights(self, quotes: Mapping[str, MarketQuote]) -> dict[str, float]:
        if hasattr(self.broker, "get_trend_spot_weights"):
            return dict(self.broker.get_trend_spot_weights(quotes))
        snap = self._snapshot(quotes)
        if snap.nav_usd <= _EPS:
            return {}
        return {
            sym: (qty * _quote_mark(quotes[sym])) / snap.nav_usd
            for sym, qty in snap.spot_positions.items()
            if sym in quotes and qty > _EPS
        }

    async def _run_trend_step(
        self,
        quotes: Mapping[str, MarketQuote],
        *,
        trigger: str,
        now: datetime,
    ) -> dict[str, Any]:
        snap = self._snapshot(quotes)
        current_dd = (
            (float(snap.nav_usd) - self.peak_equity) / self.peak_equity
            if self.peak_equity > _EPS
            else 0.0
        )
        ohlcv = self._load_core_ohlcv()
        alloc = compute_trend_allocation(
            ohlcv_by_symbol=ohlcv,
            cfg=self.cfg,
            current_dd=current_dd,
            cached_hrp=self.cached_hrp,
            cached_hrp_month=self.cached_hrp_month,
        )
        hrp_month = str(alloc.signal_breakdown.get("_hrp_month", ""))
        if alloc.hrp_weights and hrp_month:
            self.cached_hrp = dict(alloc.hrp_weights)
            self.cached_hrp_month = hrp_month
        self.latest_trend_allocation = alloc.to_dict()

        cur_weights = self._current_trend_weights(quotes)
        intents = self.rebalancer.plan(
            current_weights=cur_weights,
            target_weights=alloc.target_weights,
            equity_usd=float(snap.nav_usd),
        )
        if self.halted:
            intents = [i for i in intents if i.side.upper() == "SELL"]

        run_id = f"trend:{trigger}:{now.strftime('%Y-%m-%dT%H:%M:%S')}"
        exec_res = self.rebalancer.execute(
            broker=self.broker,
            intents=intents,
            quotes=quotes,
            dry_run=False,
            run_id=run_id,
        )
        doc = {
            "run_id": run_id,
            "ts": now.isoformat(),
            "trigger": trigger,
            "allocation": self.latest_trend_allocation,
            "current_weights": cur_weights,
            "execution": exec_res,
        }
        await _db_insert_one(self.db, COL_REBALANCES, doc)
        return doc

    def _compute_carry_budget(self, snap: PortfolioSnapshot) -> float:
        committed = sum(
            float(slot.notional_usd) + float(slot.perp_margin_usd or slot.notional_usd)
            for slot in getattr(self.broker, "carry_slots", {}).values()
        )
        free_cash = max(0.0, float(getattr(self.broker, "cash_usd", snap.cash_usd)))
        return free_cash + committed

    async def _execute_carry_step(
        self,
        quotes: Mapping[str, MarketQuote],
        *,
        epoch_ts: str,
        settle_funding: bool,
        now: datetime,
    ) -> dict[str, Any]:
        settled_events: list[dict[str, Any]] = []
        if settle_funding and hasattr(self.broker, "apply_funding_settlement"):
            funding_rates = {s: float(q.funding_rate_8h) for s, q in quotes.items()}
            mark_prices = {s: _quote_mark(q) for s, q in quotes.items()}
            settled_events = self.broker.apply_funding_settlement(
                funding_rates_8h=funding_rates,
                epoch_ts=epoch_ts,
                mark_prices=mark_prices,
            )
            for ev in settled_events:
                doc = {**ev, "ts": now.isoformat()}
                await _db_insert_one(self.db, COL_FUNDING_EVENTS, doc)
            self.carry_epoch_idx += 1

        snap = self._snapshot(quotes)
        idle_budget = self._compute_carry_budget(snap)
        funding_history = self._load_funding_history()
        decision = self.carry_engine.evaluate(
            ts=epoch_ts,
            epoch_idx=self.carry_epoch_idx,
            quotes=quotes,
            funding_history=funding_history,
            active_slots=getattr(self.broker, "carry_slots", {}),
            idle_budget_usd=idle_budget,
            total_equity_usd=float(snap.nav_usd),
        )

        slot_budget_usd = (
            decision.idle_budget_usd / self.carry_engine.max_slots
            if self.carry_engine.max_slots > 0
            else 0.0
        )
        closed_symbols: list[str] = []
        opened_symbols: list[str] = []
        swapped_pairs: list[tuple[str, str]] = []

        # 1. Exits always execute first (risk-reducing even when halted).
        for sym, reason in decision.exits:
            q = quotes.get(sym)
            if q is None or sym not in self.broker.carry_slots:
                continue
            try:
                slot = self.broker.carry_slots[sym]
                self.broker.close_carry_pair(sym, q, reason=reason)
                closed_symbols.append(sym)
                if self.bayesian is not None:
                    self.bayesian.record_outcome(
                        "carry", "default", slot.accrued_funding_usd >= 0.0, ts=now.isoformat()
                    )
            except Exception as exc:
                self.failed_unwinds += 1
                logger.exception("Failed closing carry pair %s (%s): %s", sym, reason, exc)

        # 2. Entries & swaps only when not halted.
        if not self.halted:
            for old_sym, new_sym in decision.swaps:
                old_q = quotes.get(old_sym)
                new_q = quotes.get(new_sym)
                if old_q is None or new_q is None:
                    continue
                if old_sym not in self.broker.carry_slots or new_sym in self.broker.carry_slots:
                    continue
                try:
                    self.broker.close_carry_pair(old_sym, old_q, reason="carry_swap")
                    closed_symbols.append(old_sym)
                except Exception as exc:
                    self.failed_unwinds += 1
                    logger.exception("Failed closing carry swap leg %s: %s", old_sym, exc)
                    continue
                try:
                    budget = min(slot_budget_usd, max(0.0, float(self.broker.cash_usd)))
                    if budget >= self.cfg.min_order_usd:
                        target_slot = decision.active_slots.get(new_sym)
                        self.broker.open_carry_pair(
                            new_sym,
                            budget,
                            new_q,
                            entry_epoch_idx=self.carry_epoch_idx,
                            avg_24h_apr=target_slot.avg_24h_apr if target_slot else 0.0,
                            avg_72h_apr=target_slot.avg_72h_apr if target_slot else 0.0,
                        )
                        opened_symbols.append(new_sym)
                        swapped_pairs.append((old_sym, new_sym))
                except Exception as exc:
                    logger.exception("Failed opening carry swap leg %s: %s", new_sym, exc)

            for sym in decision.entries:
                if sym in self.broker.carry_slots:
                    continue
                q = quotes.get(sym)
                if q is None:
                    continue
                budget = min(slot_budget_usd, max(0.0, float(self.broker.cash_usd)))
                if budget < self.cfg.min_order_usd:
                    continue
                try:
                    target_slot = decision.active_slots.get(sym)
                    self.broker.open_carry_pair(
                        sym,
                        budget,
                        q,
                        entry_epoch_idx=self.carry_epoch_idx,
                        avg_24h_apr=target_slot.avg_24h_apr if target_slot else 0.0,
                        avg_72h_apr=target_slot.avg_72h_apr if target_slot else 0.0,
                    )
                    opened_symbols.append(sym)
                except Exception as exc:
                    logger.exception("Failed opening carry pair %s: %s", sym, exc)

        if self.bayesian is not None and self.db is not None:
            await self.bayesian.save_all_priors(self.db)

        return {
            "epoch_ts": epoch_ts,
            "epoch_idx": self.carry_epoch_idx,
            "settled_events": len(settled_events),
            "closed": closed_symbols,
            "opened": opened_symbols,
            "swapped": swapped_pairs,
            "slot_budget_usd": slot_budget_usd,
        }

    async def _record_run(
        self,
        *,
        trigger: str,
        kind: str,
        now: datetime,
        details: dict[str, Any],
        extra: dict[str, Any] | None = None,
    ) -> None:
        self._run_count += 1
        doc: dict[str, Any] = {
            "run_id": f"{kind}:{trigger}:{now.strftime('%Y-%m-%dT%H:%M:%S')}:{self._run_count}",
            "ts": now.isoformat(),
            "trigger": trigger,
            "kind": kind,
            "status": "ok",
            "details": details,
        }
        if extra:
            doc.update(extra)
        await _db_insert_one(self.db, COL_RUNS, doc)

    async def _record_nav_snapshot(
        self,
        snap: PortfolioSnapshot,
        slot_15m: str,
        btc_price: float | None,
        now: datetime,
    ) -> dict[str, Any]:
        btc_bench_nav = None
        if btc_price is not None and self._btc_start_price and self._btc_start_price > 0:
            btc_bench_nav = float(self.cfg.starting_equity_usd) * (btc_price / self._btc_start_price)
        doc = {
            "ts": now.isoformat(),
            "slot": slot_15m,
            "nav_usd": float(snap.nav_usd),
            "cash_usd": float(snap.cash_usd),
            "spot_mv_usd": float(snap.spot_mv_usd),
            "perp_margin_usd": float(snap.perp_margin_usd),
            "perp_upnl_usd": float(snap.perp_upnl_usd),
            "accrued_funding_usd": float(snap.accrued_funding_usd),
            "cumulative_fees_usd": float(snap.cumulative_fees_usd),
            "high_water_mark_usd": float(self.peak_equity),
            "drawdown_pct": float(snap.drawdown_pct),
            "dd_governor_state": snap.dd_governor_state.value,
            "dd_multiplier": float(snap.dd_multiplier),
            "btc_price": btc_price,
            "btc_benchmark_nav": btc_bench_nav,
            "mode": snap.mode,
        }
        await _db_insert_one(self.db, COL_NAV_SNAPSHOTS, doc)
        return doc

    async def _refresh_warehouse_if_needed(self, *, force: bool = False) -> None:
        if self.warehouse is None:
            return
        try:
            needs = force or not self.warehouse.is_fresh(symbols=self.cfg.core_majors)
            if needs and hasattr(self.warehouse, "refresh"):
                await self.warehouse.refresh(
                    self.data_client,
                    symbols=self._universe_symbols(),
                    incremental=True,
                )
        except Exception as exc:
            logger.warning("Warehouse refresh skipped/failed: %s", exc)

    async def tick(self, now_utc: datetime | None = None) -> dict[str, Any]:
        """Execute all deterministic UTC slots due at ``now_utc``."""
        now = _ensure_utc(now_utc)
        now_iso = now.isoformat()
        if not self._hydrated:
            await self._hydrate_from_db()

        today_str = now.strftime("%Y-%m-%d")
        slot_15m = f"{now.strftime('%Y-%m-%dT%H')}:{(now.minute // 15) * 15:02d}"
        carry_epoch_key = now.strftime("%Y-%m-%dT%H")
        is_carry_window = now.hour in _CARRY_HOURS_UTC and now.minute >= _CARRY_MINUTE_UTC
        is_daily_window = now.hour == _DAILY_HOUR_UTC and now.minute >= _DAILY_MINUTE_UTC
        is_weekly_window = (
            now.weekday() == _WEEKLY_AUDIT_WEEKDAY and now.hour == _WEEKLY_AUDIT_HOUR_UTC
        )

        result: dict[str, Any] = {
            "ts": now_iso,
            "bootstrap_ran": False,
            "sentinel_ran": False,
            "carry_ran": False,
            "daily_ran": False,
            "weekly_ran": False,
            "halted": self.halted,
            "sentinel_flags": [],
            "actions": [],
            "tieout_passed": None,
            "nav_usd": 0.0,
        }

        quotes = await self._fetch_quotes()

        # 0. Bootstrap on first ever startup (0 prior runs).
        # Explicitly DOES NOT set last_daily_trend_date so next 00:05 UTC runs normally!
        if self._run_count == 0:
            self.started_at = self.started_at or now_iso
            await self._refresh_warehouse_if_needed(force=False)
            trend_doc = await self._run_trend_step(quotes, trigger="bootstrap", now=now)
            carry_doc = await self._execute_carry_step(
                quotes, epoch_ts=now_iso, settle_funding=False, now=now
            )
            tieout = await self.run_tieout(quotes=quotes)
            await self._record_run(
                trigger="bootstrap",
                kind="bootstrap",
                now=now,
                details={
                    "trend_run_id": trend_doc["run_id"],
                    "carry": carry_doc,
                    "tieout_passed": tieout.passed,
                    "break_count": tieout.break_count,
                },
            )
            result["bootstrap_ran"] = True
            result["tieout_passed"] = tieout.passed
            result["actions"].append("bootstrap")

        # 1. 15-minute RiskSentinel + NAV snapshot
        btc_24h_ret, btc_price = self._update_btc_24h_return(now, quotes)
        snap = self._snapshot(quotes)
        current_dd = (
            (float(snap.nav_usd) - self.peak_equity) / self.peak_equity
            if self.peak_equity > _EPS
            else 0.0
        )

        if self.last_15m_slot != slot_15m:
            flags = self.sentinel.evaluate(
                snapshot=snap,
                quotes=quotes,
                btc_24h_return=btc_24h_ret,
                current_dd=current_dd,
                carry_slots=getattr(self.broker, "carry_slots", {}),
                cfg=self.cfg,
                now_utc=now,
            )
            for flag in flags:
                await _db_insert_one(self.db, COL_SENTINEL_FLAGS, flag)
                if flag["flag_type"] == "FLASH_CRASH_HALT":
                    self.halted = True
                    result["actions"].append("flash_crash_halt")
                elif flag["flag_type"] == "EMERGENCY_NEG_FUNDING":
                    sym = flag["symbol"]
                    q = quotes.get(sym)
                    if q is not None and sym in getattr(self.broker, "carry_slots", {}):
                        try:
                            self.broker.close_carry_pair(
                                sym, q, reason="emergency_negative_funding"
                            )
                            result["actions"].append(f"emergency_close:{sym}")
                        except Exception as exc:
                            self.failed_unwinds += 1
                            logger.exception("Emergency close failed for %s: %s", sym, exc)
                elif flag["flag_type"] == "REBALANCE_MARGIN":
                    result["actions"].append(f"rebalance_margin:{flag['symbol']}")

            snap = self._snapshot(quotes)
            await self._record_nav_snapshot(snap, slot_15m, btc_price, now)
            self.last_15m_slot = slot_15m
            result["sentinel_ran"] = True
            result["sentinel_flags"] = flags
            result["halted"] = self.halted

        # 2. 8H Funding Boundary (00:02, 08:02, 16:02 UTC)
        if is_carry_window and self.last_carry_epoch != carry_epoch_key:
            epoch_ts = now.replace(minute=0, second=0, microsecond=0).isoformat()
            carry_res = await self._execute_carry_step(
                quotes, epoch_ts=epoch_ts, settle_funding=True, now=now
            )
            self.last_carry_epoch = carry_epoch_key
            await self._record_run(
                trigger="carry_scheduled",
                kind="carry",
                now=now,
                details=carry_res,
                extra={"epoch_key": carry_epoch_key},
            )
            result["carry_ran"] = True
            result["actions"].append(f"carry:{carry_epoch_key}")

        # 3. Daily 00:05 UTC Trend HRP rebalance + carry idle-cash sweep + tie-out
        if is_daily_window and self.last_daily_trend_date != today_str:
            await self._refresh_warehouse_if_needed(force=True)
            trend_doc = await self._run_trend_step(quotes, trigger="daily_scheduled", now=now)
            carry_sweep = await self._execute_carry_step(
                quotes, epoch_ts=now_iso, settle_funding=False, now=now
            )
            tieout = await self.run_tieout(quotes=quotes)
            self.last_daily_trend_date = today_str
            await self._record_run(
                trigger="daily_scheduled",
                kind="trend",
                now=now,
                details={
                    "trend_run_id": trend_doc["run_id"],
                    "carry_sweep": carry_sweep,
                    "tieout_passed": tieout.passed,
                    "break_count": tieout.break_count,
                },
                extra={"date_utc": today_str},
            )
            result["daily_ran"] = True
            result["tieout_passed"] = tieout.passed
            result["actions"].append(f"daily:{today_str}")

        # 4. Weekly Sunday 01:00 UTC full tie-out + Promotion Gate audit
        if is_weekly_window and self.last_weekly_audit_sunday != today_str:
            tieout = await self.run_tieout(quotes=quotes)
            gate = await self.get_promotion_gate(now_utc=now)
            audit_doc = {
                "ts": now_iso,
                "sunday_utc": today_str,
                "tieout": tieout.to_dict(),
                "promotion_gate": gate.to_dict(),
                "bayesian_summary": self.bayesian.summary() if self.bayesian else [],
            }
            await _db_insert_one(self.db, COL_AUDIT_SNAPSHOTS, audit_doc)
            self.last_weekly_audit_sunday = today_str
            await self._record_run(
                trigger="weekly_audit",
                kind="audit",
                now=now,
                details={
                    "tieout_passed": tieout.passed,
                    "ready_for_live": gate.ready_for_live,
                },
                extra={"sunday_utc": today_str},
            )
            result["weekly_ran"] = True
            result["tieout_passed"] = tieout.passed
            result["actions"].append(f"weekly_audit:{today_str}")

        snap = self._snapshot(quotes)
        result["nav_usd"] = float(snap.nav_usd)
        result["halted"] = self.halted

        await self._persist_all(now_iso)
        await self._broadcast("state_update", self.get_state_summary(now_utc=now))
        return result

    async def set_halted(self, halted: bool) -> None:
        """Persist operator emergency halt switch to MongoDB."""
        if not self._hydrated:
            await self._hydrate_from_db()
        self.halted = bool(halted)
        await self._persist_scheduler_state(_ensure_utc(None).isoformat())
        await self._broadcast("halt_update", {"halted": self.halted})

    async def dry_run_rebalance(self) -> dict[str, Any]:
        """Compute Sleeve 1 rebalance intents without executing any orders."""
        if not self._hydrated:
            await self._hydrate_from_db()
        quotes = self._last_quotes or await self._fetch_quotes()
        snap = self._snapshot(quotes)
        current_dd = (
            (float(snap.nav_usd) - self.peak_equity) / self.peak_equity
            if self.peak_equity > _EPS
            else 0.0
        )
        ohlcv = self._load_core_ohlcv()
        alloc = compute_trend_allocation(
            ohlcv_by_symbol=ohlcv,
            cfg=self.cfg,
            current_dd=current_dd,
            cached_hrp=self.cached_hrp,
            cached_hrp_month=self.cached_hrp_month,
        )
        cur_weights = self._current_trend_weights(quotes)
        intents = self.rebalancer.plan(
            current_weights=cur_weights,
            target_weights=alloc.target_weights,
            equity_usd=float(snap.nav_usd),
        )
        plan = self.rebalancer.execute(
            broker=self.broker,
            intents=intents,
            quotes=quotes,
            dry_run=True,
        )
        return {
            "allocation": alloc.to_dict(),
            "current_weights": cur_weights,
            "equity_usd": float(snap.nav_usd),
            "plan": plan,
        }

    async def run_tieout(
        self, quotes: Mapping[str, MarketQuote] | None = None, *, persist: bool = True
    ) -> NavTieOutReport:
        """Execute ground-truth NAV tie-out and persist report to ``apex_tieouts``."""
        if not self._hydrated:
            await self._hydrate_from_db()
        use_quotes = quotes if quotes is not None else (self._last_quotes or await self._fetch_quotes())
        snap = self._snapshot(use_quotes)
        mark_prices = {sym: _quote_mark(q) for sym, q in use_quotes.items()}
        report = reconcile_nav(
            snapshot=snap,
            fills=list(getattr(self.broker, "fills", [])),
            funding_events=list(getattr(self.broker, "funding_events", [])),
            starting_equity_usd=float(getattr(self.broker, "starting_equity_usd", self.cfg.starting_equity_usd)),
            tolerance_usd=float(self.cfg.nav_tieout_tolerance_usd),
            mark_prices=mark_prices,
        )
        self.latest_tieout = report
        if persist:
            await _db_insert_one(self.db, COL_TIEOUTS, report.to_dict())
        return report

    async def get_promotion_gate(
        self, now_utc: datetime | None = None
    ) -> PromotionGateReport:
        """Evaluate automated 30-day paper-to-live promotion gate."""
        if not self._hydrated:
            await self._hydrate_from_db()
        now = _ensure_utc(now_utc)
        start_dt = _parse_iso_utc(self.started_at) or now
        paper_days = max(0.0, (now - start_dt).total_seconds() / 86_400.0)
        settled_epochs = getattr(self.broker, "_settled_epochs", None)
        funding_epochs = len(settled_epochs) if settled_epochs is not None else self.carry_epoch_idx
        tieout_breaks = self.latest_tieout.break_count if self.latest_tieout is not None else 0

        report = evaluate_paper_to_live_gate(
            runtime_days=paper_days,
            carry_epochs=funding_epochs,
            tieout_breaks=tieout_breaks,
            failed_unwinds=self.failed_unwinds,
            critical_errors=self.critical_errors,
            realized_max_dd_pct=abs(self.max_drawdown_pct),
            mc_dd95_pct=self.mc_dd95_pct,
            backtest_corr=self.backtest_corr,
            human_approved=self.human_approved,
            ts=now.isoformat(),
        )
        self.latest_promotion_gate = report
        return report

    def get_state_summary(self, now_utc: datetime | None = None) -> dict[str, Any]:
        """Return JSON-compatible state summary for Ticket 09 FastAPI / WebSocket server."""
        now = _ensure_utc(now_utc)
        snap = self._last_snapshot
        start_eq = float(self.cfg.starting_equity_usd)
        nav = float(snap.nav_usd) if snap else start_eq
        pnl_usd = nav - start_eq
        pnl_pct = (pnl_usd / start_eq) if start_eq > _EPS else 0.0
        dd_pct = (
            (nav - self.peak_equity) / self.peak_equity if self.peak_equity > _EPS else 0.0
        )

        btc_bench_nav = start_eq
        btc_q = self._last_quotes.get("BTCUSDT")
        if btc_q and self._btc_start_price and self._btc_start_price > 0:
            btc_bench_nav = start_eq * (_quote_mark(btc_q) / self._btc_start_price)

        scanner = sorted(
            (
                {
                    "symbol": sym,
                    "funding_rate_8h": float(q.funding_rate_8h),
                    "annualized_apr": float(q.funding_rate_8h) * 1095.0,
                    "basis_bps": float(q.basis_bps),
                    "open_interest_usd": float(q.open_interest_usd),
                    "mark_price": _quote_mark(q),
                }
                for sym, q in self._last_quotes.items()
            ),
            key=lambda row: -row["funding_rate_8h"],
        )

        return {
            "ts": now.isoformat(),
            "profile": self.cfg.profile,
            "mode": self.cfg.execution_mode,
            "halted": self.halted,
            "equity_usd": nav,
            "nav_usd": nav,
            "starting_equity_usd": start_eq,
            "pnl_usd": pnl_usd,
            "pnl_pct": pnl_pct,
            "peak_equity_usd": self.peak_equity,
            "drawdown_pct": dd_pct,
            "max_drawdown_pct": self.max_drawdown_pct,
            "dd_governor_state": (
                snap.dd_governor_state.value if snap else DDGovernorState.NOMINAL.value
            ),
            "dd_multiplier": float(snap.dd_multiplier) if snap else 1.0,
            "cash_usd": float(snap.cash_usd) if snap else start_eq,
            "spot_mv_usd": float(snap.spot_mv_usd) if snap else 0.0,
            "perp_margin_usd": float(snap.perp_margin_usd) if snap else 0.0,
            "perp_upnl_usd": float(snap.perp_upnl_usd) if snap else 0.0,
            "accrued_funding_usd": float(snap.accrued_funding_usd) if snap else 0.0,
            "cumulative_fees_usd": float(snap.cumulative_fees_usd) if snap else 0.0,
            "btc_benchmark_nav": btc_bench_nav,
            "active_carry_slots": {
                sym: slot.to_dict()
                for sym, slot in getattr(self.broker, "carry_slots", {}).items()
            },
            "carry_scanner_summary": scanner,
            "latest_trend_allocation": self.latest_trend_allocation,
            "sentinel_alerts": list(self.sentinel.alerts[-25:]),
            "latest_tieout": self.latest_tieout.to_dict() if self.latest_tieout else None,
            "latest_promotion_gate": (
                self.latest_promotion_gate.to_dict() if self.latest_promotion_gate else None
            ),
            "bayesian_summary": self.bayesian.summary() if self.bayesian else [],
            "watermarks": {
                "last_daily_trend_date": self.last_daily_trend_date,
                "last_carry_epoch": self.last_carry_epoch,
                "last_weekly_audit_sunday": self.last_weekly_audit_sunday,
                "last_15m_slot": self.last_15m_slot,
                "carry_epoch_idx": self.carry_epoch_idx,
            },
            "next_scheduled_utc": {
                "next_15m_utc": _next_15m_utc(now).isoformat(),
                "next_carry_utc": _next_carry_utc(now).isoformat(),
                "next_daily_utc": _next_daily_utc(now).isoformat(),
                "next_weekly_audit_utc": _next_weekly_audit_utc(now).isoformat(),
            },
        }

    async def _loop(self) -> None:
        assert self._stop_event is not None
        while self._running:
            try:
                await self.tick()
            except Exception as exc:
                self.critical_errors += 1
                logger.exception("ApexScheduler tick error: %s", exc)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.poll_interval_sec)
            except asyncio.TimeoutError:
                continue

    def start(self) -> asyncio.Task[None]:
        """Start the single background asyncio clock loop."""
        if self._task is not None and not self._task.done():
            return self._task
        self._running = True
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._loop(), name="apex_scheduler_loop")
        return self._task

    async def stop(self) -> None:
        """Stop the background clock loop cleanly."""
        self._running = False
        if self._stop_event is not None:
            self._stop_event.set()
        if self._task is not None:
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            finally:
                self._task = None


__all__ = [
    "ApexScheduler",
    "COL_AUDIT_SNAPSHOTS",
    "COL_FUNDING_EVENTS",
    "COL_NAV_SNAPSHOTS",
    "COL_REBALANCES",
    "COL_RUNS",
    "COL_SCHEDULER_STATE",
    "COL_SENTINEL_FLAGS",
    "COL_TIEOUTS",
]
