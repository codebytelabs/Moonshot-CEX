"""Offline unit & integration tests for RiskSentinel and ApexScheduler."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping

import numpy as np
import pandas as pd

from src.apex.bayesian_tracker import BayesianDecayTracker
from src.apex.broker import PaperExchangeBroker
from src.apex.carry_engine import HysteresisCarryEngine
from src.apex.config import ApexConfig
from src.apex.models import CarrySlot, DDGovernorState, MarketQuote, PortfolioSnapshot
from src.apex.scheduler import (
    ApexScheduler,
    COL_AUDIT_SNAPSHOTS,
    COL_FUNDING_EVENTS,
    COL_NAV_SNAPSHOTS,
    COL_REBALANCES,
    COL_RUNS,
    COL_SCHEDULER_STATE,
    COL_SENTINEL_FLAGS,
    COL_TIEOUTS,
)
from src.apex.sentinel import RiskSentinel


class _FakeCollection:
    def __init__(self) -> None:
        self.docs: list[dict[str, Any]] = []

    async def find_one(self, query: dict[str, Any]) -> dict[str, Any] | None:
        for doc in self.docs:
            if all(doc.get(k) == v for k, v in query.items()):
                return dict(doc)
        return None

    async def insert_one(self, doc: dict[str, Any]) -> None:
        self.docs.append(dict(doc))

    async def replace_one(
        self, query: dict[str, Any], doc: dict[str, Any], upsert: bool = False
    ) -> None:
        for idx, existing in enumerate(self.docs):
            if all(existing.get(k) == v for k, v in query.items()):
                self.docs[idx] = dict(doc)
                return
        if upsert:
            self.docs.append(dict(doc))

    async def update_one(
        self, query: dict[str, Any], update: dict[str, Any], upsert: bool = False
    ) -> None:
        payload = update.get("$set", update)
        for existing in self.docs:
            if all(existing.get(k) == v for k, v in query.items()):
                existing.update(payload)
                return
        if upsert:
            merged = {**query, **payload}
            self.docs.append(merged)

    def find(self, query: dict[str, Any] | None = None) -> "_FakeCursor":
        q = query or {}
        matched = [dict(d) for d in self.docs if all(d.get(k) == v for k, v in q.items())]
        return _FakeCursor(matched)


class _FakeCursor:
    def __init__(self, docs: list[dict[str, Any]]) -> None:
        self._docs = docs

    async def to_list(self, length: int | None = None) -> list[dict[str, Any]]:
        if length is None:
            return list(self._docs)
        return list(self._docs[:length])


class _FakeDB:
    def __init__(self) -> None:
        self._cols: dict[str, _FakeCollection] = {}

    def __getitem__(self, name: str) -> _FakeCollection:
        if name not in self._cols:
            self._cols[name] = _FakeCollection()
        return self._cols[name]

    def __getattr__(self, name: str) -> _FakeCollection:
        if name.startswith("_"):
            raise AttributeError(name)
        return self[name]


class _FakeWarehouse:
    def __init__(
        self,
        klines: dict[str, pd.DataFrame],
        funding: dict[str, pd.DataFrame],
        fresh: bool = True,
    ) -> None:
        self.klines = klines
        self.funding = funding
        self.fresh = fresh
        self.refresh_calls = 0

    def is_fresh(self, max_age_hours: float = 26.0, symbols: Any = None, **_: Any) -> bool:
        return self.fresh

    async def refresh(self, client: Any, symbols: Any = None, **_: Any) -> dict[str, Any]:
        self.refresh_calls += 1
        self.fresh = True
        return {"ok": len(symbols or []), "symbols": len(symbols or [])}

    def read_klines(self, symbol: str, interval: str = "1d", market: str = "futures") -> pd.DataFrame:
        return self.klines.get(symbol, pd.DataFrame())

    def read_funding(self, symbol: str) -> pd.DataFrame:
        return self.funding.get(symbol, pd.DataFrame())


class _FakeDataClient:
    def __init__(self, quotes_provider: Any) -> None:
        self._provider = quotes_provider
        self.fetch_calls = 0

    async def fetch_live_quotes(self, symbols: list[str]) -> dict[str, MarketQuote]:
        self.fetch_calls += 1
        raw = self._provider() if callable(self._provider) else self._provider
        return {s: raw[s] for s in symbols if s in raw}


def _make_quote(
    symbol: str,
    price: float,
    *,
    funding_rate_8h: float = 0.0002,
    basis_bps: float = 8.0,
    spread_bps: float = 4.0,
    oi_usd: float = 50_000_000.0,
    ts: str = "2026-12-29T14:00:00+00:00",
) -> MarketQuote:
    half = price * (spread_bps / 20_000.0)
    perp_mid = price * (1.0 + basis_bps / 10_000.0)
    perp_half = perp_mid * (spread_bps / 20_000.0)
    return MarketQuote(
        symbol=symbol,
        spot_bid=price - half,
        spot_ask=price + half,
        perp_bid=perp_mid - perp_half,
        perp_ask=perp_mid + perp_half,
        mark_price=perp_mid,
        funding_rate_8h=funding_rate_8h,
        next_funding_ts="2026-12-29T16:00:00+00:00",
        open_interest_usd=oi_usd,
        basis_bps=basis_bps,
        ts=ts,
    )


def _make_uptrend_klines(n_days: int = 220, start_price: float = 100.0, drift: float = 0.004) -> pd.DataFrame:
    idx = pd.date_range("2026-05-01", periods=n_days, freq="1D", tz="UTC")
    rng = np.random.default_rng(42)
    rets = drift + rng.normal(0.0, 0.015, size=n_days)
    close = start_price * np.exp(np.cumsum(rets))
    return pd.DataFrame(
        {
            "open": close * 0.995,
            "high": close * 1.01,
            "low": close * 0.99,
            "close": close,
            "volume": 1_000.0,
            "quote_volume": 100_000.0,
        },
        index=idx,
    )


def _make_funding_df(rate: float = 0.0002, periods: int = 24) -> pd.DataFrame:
    idx = pd.date_range("2026-12-20", periods=periods, freq="8h", tz="UTC")
    return pd.DataFrame({"funding_rate": [rate] * periods}, index=idx)


def _build_fixture(
    *,
    funding_rate_8h: float = 0.0002,
    prices: dict[str, float] | None = None,
    cfg: ApexConfig | None = None,
) -> tuple[ApexConfig, _FakeDB, PaperExchangeBroker, _FakeWarehouse, _FakeDataClient, dict[str, MarketQuote]]:
    use_cfg = cfg or ApexConfig(
        core_majors=("BTCUSDT", "ETHUSDT"),
        carry_universe=("SOLUSDT", "AVAXUSDT"),
        starting_equity_usd=10_000.0,
    )
    base_prices = prices or {
        "BTCUSDT": 100_000.0,
        "ETHUSDT": 3_500.0,
        "SOLUSDT": 200.0,
        "AVAXUSDT": 40.0,
    }
    quotes = {
        sym: _make_quote(sym, px, funding_rate_8h=funding_rate_8h)
        for sym, px in base_prices.items()
    }
    klines = {
        "BTCUSDT": _make_uptrend_klines(drift=0.0045, start_price=40_000.0),
        "ETHUSDT": _make_uptrend_klines(drift=0.0035, start_price=1_800.0),
    }
    funding = {
        "SOLUSDT": _make_funding_df(funding_rate_8h),
        "AVAXUSDT": _make_funding_df(funding_rate_8h),
    }
    db = _FakeDB()
    broker = PaperExchangeBroker(use_cfg)
    warehouse = _FakeWarehouse(klines, funding, fresh=True)
    client = _FakeDataClient(lambda: quotes)
    return use_cfg, db, broker, warehouse, client, quotes


def _snapshot_stub(nav: float = 10_000.0, dd: float = 0.0) -> PortfolioSnapshot:
    return PortfolioSnapshot(
        ts="2026-12-29T14:00:00+00:00",
        nav_usd=nav,
        cash_usd=nav,
        spot_mv_usd=0.0,
        perp_margin_usd=0.0,
        perp_upnl_usd=0.0,
        accrued_funding_usd=0.0,
        cumulative_fees_usd=0.0,
        high_water_mark_usd=10_000.0,
        drawdown_pct=dd,
        dd_governor_state=DDGovernorState.NOMINAL,
        dd_multiplier=1.0,
    )


def test_sentinel_flash_crash_neg_funding_margin_and_dedup() -> None:
    cfg = ApexConfig(carry_emergency_rate_8h=-0.0002)
    sentinel = RiskSentinel(carry_engine=HysteresisCarryEngine(cfg))
    now = datetime(2026, 12, 29, 14, 15, tzinfo=timezone.utc)

    # Carry slot entered at $100 with 10 qty ($1,000 perp margin)
    slot = CarrySlot(
        symbol="SOLUSDT",
        notional_usd=1_000.0,
        spot_qty=10.0,
        perp_qty=10.0,
        entry_ts=now.isoformat(),
        entry_epoch_idx=0,
        entry_basis_bps=0.0,
        avg_24h_apr=0.15,
        avg_72h_apr=0.15,
        perp_margin_usd=1_000.0,
    )
    # Perp jumps to $140 -> short uPnL = -$400 -> 40% margin loss (>35% threshold)
    quotes = {
        "BTCUSDT": _make_quote("BTCUSDT", 90_000.0, funding_rate_8h=0.0001),
        "SOLUSDT": _make_quote("SOLUSDT", 140.0, funding_rate_8h=-0.00025),
    }

    flags = sentinel.evaluate(
        snapshot=_snapshot_stub(nav=9_000.0, dd=-0.10),
        quotes=quotes,
        btc_24h_return=-0.125,
        current_dd=-0.10,
        carry_slots={"SOLUSDT": slot},
        cfg=cfg,
        now_utc=now,
    )
    flag_types = {f["flag_type"] for f in flags}
    assert flag_types == {"FLASH_CRASH_HALT", "EMERGENCY_NEG_FUNDING", "REBALANCE_MARGIN"}

    # Deduplication within the same UTC hour
    repeat = sentinel.evaluate(
        snapshot=_snapshot_stub(nav=9_000.0, dd=-0.10),
        quotes=quotes,
        btc_24h_return=-0.13,
        current_dd=-0.10,
        carry_slots={"SOLUSDT": slot},
        cfg=cfg,
        now_utc=now + timedelta(minutes=15),
    )
    assert repeat == []

    # Next UTC hour emits fresh alert
    next_hour = sentinel.evaluate(
        snapshot=_snapshot_stub(nav=9_000.0, dd=-0.10),
        quotes=quotes,
        btc_24h_return=-0.13,
        current_dd=-0.10,
        carry_slots={"SOLUSDT": slot},
        cfg=cfg,
        now_utc=now + timedelta(hours=1),
    )
    assert {f["flag_type"] for f in next_hour} == {
        "FLASH_CRASH_HALT",
        "EMERGENCY_NEG_FUNDING",
        "REBALANCE_MARGIN",
    }

    # Max portfolio DD ceiling (-20%) also triggers FLASH_CRASH_HALT without BTC crash
    dd_flags = RiskSentinel().evaluate(
        snapshot=_snapshot_stub(nav=7_900.0, dd=-0.21),
        quotes={"BTCUSDT": _make_quote("BTCUSDT", 100_000.0)},
        btc_24h_return=0.0,
        current_dd=-0.21,
        carry_slots={},
        cfg=cfg,
        now_utc=now,
    )
    assert len(dd_flags) == 1
    assert dd_flags[0]["flag_type"] == "FLASH_CRASH_HALT"


def test_bootstrap_on_tuesday_does_not_suppress_wednesday_daily_rebalance() -> None:
    async def _run() -> None:
        cfg, db, broker, wh, client, _ = _build_fixture()
        sched = ApexScheduler(cfg, broker, client, wh, db=db)

        tue = datetime(2026, 12, 29, 14, 0, tzinfo=timezone.utc)  # Tuesday
        res_boot = await sched.tick(tue)
        assert res_boot["bootstrap_ran"] is True
        assert res_boot["daily_ran"] is False
        assert res_boot["tieout_passed"] is True
        assert sched.last_daily_trend_date is None

        # Simulate process restart on Tuesday afternoon
        broker2 = PaperExchangeBroker(cfg)
        sched2 = ApexScheduler(cfg, broker2, client, wh, db=db)
        await sched2._hydrate_from_db()
        assert sched2.last_daily_trend_date is None

        # Midday Tuesday tick must NOT re-bootstrap or prematurely trigger daily rebalance
        res_tue_15 = await sched2.tick(datetime(2026, 12, 29, 14, 15, tzinfo=timezone.utc))
        assert res_tue_15["bootstrap_ran"] is False
        assert res_tue_15["daily_ran"] is False

        # Wednesday 00:05 UTC MUST run daily_scheduled
        wed = datetime(2026, 12, 30, 0, 5, tzinfo=timezone.utc)
        res_wed = await sched2.tick(wed)
        assert res_wed["daily_ran"] is True
        assert res_wed["carry_ran"] is True
        assert res_wed["tieout_passed"] is True
        assert sched2.last_daily_trend_date == "2026-12-30"

        # Restart again on Wednesday 00:20 UTC -> daily must NOT duplicate
        broker3 = PaperExchangeBroker(cfg)
        sched3 = ApexScheduler(cfg, broker3, client, wh, db=db)
        res_wed_20 = await sched3.tick(datetime(2026, 12, 30, 0, 20, tzinfo=timezone.utc))
        assert res_wed_20["daily_ran"] is False
        assert res_wed_20["carry_ran"] is False
        assert sched3.last_daily_trend_date == "2026-12-30"

        # Verify only 1 bootstrap run and 1 daily_scheduled run exist
        runs = await db[COL_RUNS].find({}).to_list()
        triggers = [r["trigger"] for r in runs]
        assert triggers.count("bootstrap") == 1
        assert triggers.count("daily_scheduled") == 1

    asyncio.run(_run())


def test_manual_run_in_db_does_not_suppress_daily_scheduled() -> None:
    async def _run() -> None:
        cfg, db, broker, wh, client, _ = _build_fixture()
        await db[COL_RUNS].insert_one(
            {"run_id": "manual:1", "ts": "2026-12-30T00:01:00+00:00", "trigger": "manual", "kind": "trend"}
        )
        # Even if scheduler_state had a stale last_daily_trend_date, _hydrate_from_db checks apex_runs
        await db[COL_SCHEDULER_STATE].replace_one(
            {"_id": "default"},
            {"_id": "default", "last_daily_trend_date": "2026-12-30", "peak_equity": 10_000.0},
            upsert=True,
        )
        sched = ApexScheduler(cfg, broker, client, wh, db=db)
        await sched._hydrate_from_db()
        assert sched.last_daily_trend_date is None

        res = await sched.tick(datetime(2026, 12, 30, 0, 5, tzinfo=timezone.utc))
        assert res["daily_ran"] is True

    asyncio.run(_run())


def test_simulated_48h_sequence_with_zero_tieout_breaks() -> None:
    async def _run() -> None:
        cfg, db, broker, wh, client, quotes = _build_fixture(funding_rate_8h=0.00025)
        ws_events: list[dict[str, Any]] = []
        bayesian = BayesianDecayTracker()
        sched = ApexScheduler(
            cfg,
            broker,
            client,
            wh,
            db=db,
            bayesian=bayesian,
            broadcast_fn=ws_events.append,
        )

        # 48-hour sequence starting Tuesday 2026-12-29 14:00 UTC across 15m, 8h, and 00:05 daily slots
        start = datetime(2026, 12, 29, 14, 0, tzinfo=timezone.utc)
        timestamps = [
            start,  # bootstrap
            start + timedelta(minutes=15),
            datetime(2026, 12, 29, 16, 2, tzinfo=timezone.utc),  # 8h carry
            datetime(2026, 12, 30, 0, 2, tzinfo=timezone.utc),   # 8h carry
            datetime(2026, 12, 30, 0, 5, tzinfo=timezone.utc),   # daily 00:05
            datetime(2026, 12, 30, 8, 2, tzinfo=timezone.utc),   # 8h carry
            datetime(2026, 12, 30, 16, 2, tzinfo=timezone.utc),  # 8h carry
            datetime(2026, 12, 31, 0, 2, tzinfo=timezone.utc),   # 8h carry
            datetime(2026, 12, 31, 0, 5, tzinfo=timezone.utc),   # daily 00:05
            datetime(2026, 12, 31, 8, 2, tzinfo=timezone.utc),   # 8h carry
        ]

        carry_runs = 0
        daily_runs = 0
        for idx, ts in enumerate(timestamps):
            # Mildly move spot & mark prices across the 48h window
            drift = 1.0 + 0.002 * idx
            quotes["BTCUSDT"] = _make_quote("BTCUSDT", 100_000.0 * drift, ts=ts.isoformat())
            quotes["ETHUSDT"] = _make_quote("ETHUSDT", 3_500.0 * drift, ts=ts.isoformat())
            quotes["SOLUSDT"] = _make_quote("SOLUSDT", 200.0 * drift, funding_rate_8h=0.00025, ts=ts.isoformat())
            quotes["AVAXUSDT"] = _make_quote("AVAXUSDT", 40.0 * drift, funding_rate_8h=0.00025, ts=ts.isoformat())
            res = await sched.tick(ts)
            if res["carry_ran"]:
                carry_runs += 1
            if res["daily_ran"]:
                daily_runs += 1

        assert carry_runs == 6
        assert daily_runs == 2
        assert len(ws_events) == len(timestamps)
        # 00:02 and 00:05 on both days share the 00:00 15m slot -> 8 unique 15m NAV snapshots
        assert len(await db[COL_NAV_SNAPSHOTS].find({}).to_list()) == 8
        assert len(await db[COL_REBALANCES].find({}).to_list()) == 3  # 1 bootstrap + 2 daily
        assert len(await db[COL_FUNDING_EVENTS].find({}).to_list()) >= 6
        assert len(await db[COL_TIEOUTS].find({}).to_list()) >= 3

        tieout = await sched.run_tieout()
        assert tieout.passed is True
        assert tieout.break_count == 0

        # Verify Sunday 01:00 UTC weekly audit triggers promotion gate & audit snapshot
        sun = datetime(2027, 1, 3, 1, 0, tzinfo=timezone.utc)
        assert sun.weekday() == 6
        res_sun = await sched.tick(sun)
        assert res_sun["weekly_ran"] is True
        assert res_sun["tieout_passed"] is True
        assert len(await db[COL_AUDIT_SNAPSHOTS].find({}).to_list()) == 1

        gate = await sched.get_promotion_gate(now_utc=sun)
        assert gate.ready_for_live is False  # < 30 days & human_approved False
        assert gate.tieout_breaks == 0

        # Verify Ticket 09 helper methods
        summary = sched.get_state_summary(now_utc=sun)
        for key in (
            "equity_usd",
            "pnl_usd",
            "drawdown_pct",
            "dd_governor_state",
            "next_scheduled_utc",
            "latest_trend_allocation",
            "carry_scanner_summary",
            "sentinel_alerts",
            "latest_tieout",
            "latest_promotion_gate",
        ):
            assert key in summary

        dry = await sched.dry_run_rebalance()
        assert dry["plan"]["dry_run"] is True

    asyncio.run(_run())


def test_sentinel_auto_closes_emergency_neg_funding_and_persists_halt() -> None:
    async def _run() -> None:
        cfg, db, broker, wh, client, quotes = _build_fixture(funding_rate_8h=0.00025)
        sched = ApexScheduler(cfg, broker, client, wh, db=db)

        t0 = datetime(2026, 12, 29, 14, 0, tzinfo=timezone.utc)
        await sched.tick(t0)
        assert "SOLUSDT" in broker.carry_slots

        # Next 15m tick: SOLUSDT flips deeply negative funding (-0.0003 < -0.0002)
        t1 = t0 + timedelta(minutes=15)
        quotes["SOLUSDT"] = _make_quote("SOLUSDT", 200.0, funding_rate_8h=-0.0003, ts=t1.isoformat())
        res = await sched.tick(t1)
        assert "SOLUSDT" not in broker.carry_slots
        assert "emergency_close:SOLUSDT" in res["actions"]
        flags = await db[COL_SENTINEL_FLAGS].find({}).to_list()
        assert any(f["flag_type"] == "EMERGENCY_NEG_FUNDING" and f["symbol"] == "SOLUSDT" for f in flags)

        # Operator halt persists across restarts
        await sched.set_halted(True)
        sched2 = ApexScheduler(cfg, PaperExchangeBroker(cfg), client, wh, db=db)
        await sched2._hydrate_from_db()
        assert sched2.halted is True

    asyncio.run(_run())


def test_scheduler_start_and_stop_lifecycle() -> None:
    async def _run() -> None:
        cfg, db, broker, wh, client, _ = _build_fixture()
        sched = ApexScheduler(cfg, broker, client, wh, db=db, poll_interval_sec=60.0)
        task = sched.start()
        assert not task.done()
        await asyncio.sleep(0.05)
        await sched.stop()
        assert task.done()

    asyncio.run(_run())
