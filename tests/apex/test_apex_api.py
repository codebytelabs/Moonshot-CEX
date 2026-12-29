"""Offline TestClient tests for Moonshot-CEX v10 FastAPI server and cockpit UI."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from backend.apex_server import ConnectionManager, create_app
from src.apex.broker import PaperExchangeBroker
from src.apex.config import ApexConfig
from src.apex.models import MarketQuote
from src.apex.scheduler import COL_NAV_SNAPSHOTS, ApexScheduler

REPO_ROOT = Path(__file__).resolve().parents[2]
FRONTEND_INDEX = REPO_ROOT / "frontend" / "apex" / "index.html"
AUDIT_FILE = REPO_ROOT / "data" / "apex_v10_quant_audit.json"


def _make_quote(
    symbol: str,
    price: float,
    *,
    funding_rate_8h: float = 0.00012,
    oi_usd: float = 80_000_000.0,
    basis_bps: float = 8.0,
    ts: str = "2026-12-29T00:05:00+00:00",
) -> MarketQuote:
    return MarketQuote(
        symbol=symbol,
        spot_bid=price * 0.9998,
        spot_ask=price * 1.0002,
        perp_bid=price * (1.0 + (basis_bps - 2.0) / 10_000.0),
        perp_ask=price * (1.0 + (basis_bps + 2.0) / 10_000.0),
        mark_price=price,
        funding_rate_8h=funding_rate_8h,
        next_funding_ts="2026-12-29T08:00:00+00:00",
        open_interest_usd=oi_usd,
        basis_bps=basis_bps,
        ts=ts,
    )


class _StubDataClient:
    def __init__(self, quotes: dict[str, MarketQuote]) -> None:
        self._quotes = quotes

    async def fetch_live_quotes(self, symbols: list[str] | tuple[str, ...]) -> dict[str, MarketQuote]:
        return {s: self._quotes[s] for s in symbols if s in self._quotes}

    async def close(self) -> None:
        return None


class _StubWarehouse:
    def __init__(self) -> None:
        idx = pd.date_range("2026-03-01", periods=250, freq="D", tz="UTC")
        closes = np.linspace(60_000.0, 95_000.0, len(idx))
        self._btc = pd.DataFrame(
            {
                "open": closes * 0.99,
                "high": closes * 1.01,
                "low": closes * 0.98,
                "close": closes,
                "volume": np.full(len(idx), 1000.0),
            },
            index=idx,
        )
        self._eth = pd.DataFrame(
            {
                "open": np.linspace(2200.0, 3600.0, len(idx)),
                "high": np.linspace(2250.0, 3650.0, len(idx)),
                "low": np.linspace(2150.0, 3550.0, len(idx)),
                "close": np.linspace(2200.0, 3600.0, len(idx)),
                "volume": np.full(len(idx), 5000.0),
            },
            index=idx,
        )

    def read_klines(self, symbol: str, interval: str, market: str = "futures") -> pd.DataFrame:
        if symbol == "BTCUSDT":
            return self._btc.copy()
        if symbol == "ETHUSDT":
            return self._eth.copy()
        return pd.DataFrame()

    def read_funding(self, symbol: str) -> pd.DataFrame:
        return pd.DataFrame(
            {"funding_rate": [0.00012] * 12},
            index=pd.date_range("2026-12-25", periods=12, freq="8h", tz="UTC"),
        )

    def is_fresh(self, symbols: Any = None) -> bool:
        return True


def _build_seeded_scheduler() -> tuple[ApexScheduler, dict[str, MarketQuote]]:
    cfg = ApexConfig(execution_mode="paper", live_armed=False, starting_equity_usd=10_000.0)
    broker = PaperExchangeBroker(cfg)
    quotes = {
        "BTCUSDT": _make_quote("BTCUSDT", 95_000.0, funding_rate_8h=0.00014, basis_bps=10.0),
        "ETHUSDT": _make_quote("ETHUSDT", 3_600.0, funding_rate_8h=0.00011, basis_bps=7.0),
        "SOLUSDT": _make_quote("SOLUSDT", 210.0, funding_rate_8h=0.00004, oi_usd=15_000_000.0, basis_bps=-2.0),
        "BNBUSDT": _make_quote("BNBUSDT", 650.0, funding_rate_8h=0.00009, basis_bps=5.0),
        "XRPUSDT": _make_quote("XRPUSDT", 2.1, funding_rate_8h=0.00008, basis_bps=4.0),
    }
    # Execute a spot buy, carry pair, and funding epoch so endpoints return rich data.
    broker.execute_spot_order("BTCUSDT", "BUY", 2_000.0, quotes["BTCUSDT"])
    broker.open_carry_pair("ETHUSDT", 1_000.0, quotes["ETHUSDT"], entry_epoch_idx=1, avg_24h_apr=0.12, avg_72h_apr=0.11)
    broker.apply_funding_settlement({"ETHUSDT": 0.00015}, "2026-12-29T00:00:00+00:00", {"ETHUSDT": 3_600.0})

    sched = ApexScheduler(
        cfg=cfg,
        broker=broker,
        data_client=_StubDataClient(quotes),
        warehouse=_StubWarehouse(),
        db=None,
    )
    sched._last_quotes = quotes
    sched._btc_start_price = 90_000.0
    sched.started_at = "2026-12-25T00:00:00+00:00"
    sched._snapshot(quotes)
    sched.latest_trend_allocation = {
        "ts": "2026-12-29T00:05:00+00:00",
        "target_weights": {"BTCUSDT": 0.25, "ETHUSDT": 0.15},
        "hrp_weights": {"BTCUSDT": 0.60, "ETHUSDT": 0.40},
        "ex_ante_vol": 0.31,
        "vol_7d": 0.28,
        "vol_30d": 0.32,
        "vol_90d": 0.35,
        "dd_governor_state": "NOMINAL",
        "dd_multiplier": 1.0,
        "gross_exposure": 0.40,
        "idle_cash_pct": 0.60,
        "signal_breakdown": {
            "BTCUSDT": {
                "above_ema200": True,
                "close": 95_000.0,
                "ema200": 80_000.0,
                "ret_60d": 0.18,
                "ret_120d": 0.32,
                "score_60_120": 0.25,
                "rank": 1,
                "selected": True,
                "signal": 1.0,
            },
            "ETHUSDT": {
                "above_ema200": True,
                "close": 3_600.0,
                "ema200": 3_000.0,
                "ret_60d": 0.14,
                "ret_120d": 0.26,
                "score_60_120": 0.20,
                "rank": 2,
                "selected": True,
                "signal": 1.0,
            },
        },
    }
    return sched, quotes


def test_all_11_rest_endpoints_and_cockpit_root() -> None:
    sched, _ = _build_seeded_scheduler()
    app = create_app(scheduler=sched, audit_path=AUDIT_FILE, frontend_index=FRONTEND_INDEX)

    with TestClient(app) as client:
        # Root HTML
        r_root = client.get("/")
        assert r_root.status_code == 200
        assert "MOONSHOT-CEX v10 APEX" in r_root.text

        # 1. health
        r_health = client.get("/api/apex/health")
        assert r_health.status_code == 200
        h = r_health.json()
        assert h["ok"] is True
        assert h["version"] == "10.0.0"
        assert h["profile"] == "balanced"
        assert h["trend_mode"] == "dual_momentum_top2"
        assert h["execution_mode"] == "paper"
        assert h["live_armed"] is False
        assert h["halted"] is False
        assert "mongo_connected" in h
        assert h["uptime_sec"] >= 0

        # 2. state
        r_state = client.get("/api/apex/state")
        assert r_state.status_code == 200
        s = r_state.json()
        assert s["nav_usd"] > 0
        assert s["regime"]["btc_price"] == pytest.approx(95_000.0)
        assert s["regime"]["vol_30d"] == pytest.approx(0.32)
        assert "next_scheduled_utc" in s
        assert "sentinel_alerts" in s

        # 3. portfolio
        r_port = client.get("/api/apex/portfolio")
        assert r_port.status_code == 200
        p = r_port.json()
        assert p["nav_usd"] > 0
        assert len(p["spot_holdings"]) == 2
        assert len(p["carry_pairs"]) == 1
        assert p["allocation"]["trend_usd"] > 0
        assert p["allocation"]["carry_total_usd"] > 0

        # 4. sleeves
        r_sleeves = client.get("/api/apex/sleeves")
        assert r_sleeves.status_code == 200
        sl = r_sleeves.json()
        assert len(sl["trend_sleeve"]["matrix"]) == 5
        scanner = sl["carry_sleeve"]["scanner"]
        statuses = {row["symbol"]: row["status"] for row in scanner}
        assert statuses["ETHUSDT"] == "active"
        assert statuses["SOLUSDT"] == "gated"

        # 5. trades
        r_trades = client.get("/api/apex/trades?limit=10")
        assert r_trades.status_code == 200
        tr = r_trades.json()
        assert tr["fill_count"] == 3  # 1 trend buy + 2 carry entry legs
        assert tr["funding_count"] == 1

        # 6. nav-history (day 1 fallback when Mongo is absent)
        r_hist = client.get("/api/apex/nav-history?days=90")
        assert r_hist.status_code == 200
        nh = r_hist.json()
        assert isinstance(nh["points"], list)
        assert nh["count"] >= 1
        assert nh["points"][0]["nav_norm"] == pytest.approx(100.0)

        # 7. nav-tieout
        r_tie = client.get("/api/apex/nav-tieout")
        assert r_tie.status_code == 200
        tie = r_tie.json()
        assert tie["passed"] is True
        assert tie["break_count"] == 0
        assert isinstance(tie["checks"], list) and len(tie["checks"]) >= 6
        assert isinstance(tie["breaks"], list)
        assert abs(tie["diff_usd"]) < 0.05

        # 8. audit
        r_audit = client.get("/api/apex/audit")
        assert r_audit.status_code == 200
        aud = r_audit.json()
        assert aud["selected_profile"] == "T5_Balanced_Vol35"
        assert "adversarial_black_swan_stress" in aud

        # 9. promotion-gate
        r_gate = client.get("/api/apex/promotion-gate")
        assert r_gate.status_code == 200
        gate = r_gate.json()
        assert gate["ready_for_live"] is False
        assert isinstance(gate["checks"], dict)

        # 10. rebalance/dry-run
        r_dry = client.post("/api/apex/rebalance/dry-run")
        assert r_dry.status_code == 200
        dry = r_dry.json()
        assert "allocation" in dry
        assert "plan" in dry

        # 11. emergency-halt (no token configured -> open)
        r_halt = client.post("/api/apex/emergency-halt", json={"halted": True})
        assert r_halt.status_code == 200
        assert r_halt.json()["halted"] is True
        assert sched.halted is True


def test_emergency_halt_admin_token_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APEX_ADMIN_TOKEN", "top-secret-token")
    sched, _ = _build_seeded_scheduler()
    app = create_app(scheduler=sched, audit_path=AUDIT_FILE, frontend_index=FRONTEND_INDEX)

    with TestClient(app) as client:
        # Missing token -> 401
        r_missing = client.post("/api/apex/emergency-halt", json={"halted": True})
        assert r_missing.status_code == 401
        assert sched.halted is False

        # Wrong token -> 401
        r_wrong = client.post(
            "/api/apex/emergency-halt",
            json={"halted": True},
            headers={"X-Apex-Admin-Token": "wrong-token"},
        )
        assert r_wrong.status_code == 401
        assert sched.halted is False

        # Valid token -> 200 & persisted
        r_ok = client.post(
            "/api/apex/emergency-halt",
            json={"halted": True},
            headers={"X-Apex-Admin-Token": "top-secret-token"},
        )
        assert r_ok.status_code == 200
        assert r_ok.json()["halted"] is True
        assert sched.halted is True

        # Resume -> 200
        r_resume = client.post(
            "/api/apex/emergency-halt",
            json={"halted": False},
            headers={"X-Apex-Admin-Token": "top-secret-token"},
        )
        assert r_resume.status_code == 200
        assert r_resume.json()["halted"] is False
        assert sched.halted is False


def test_audit_missing_file_returns_404(tmp_path: Path) -> None:
    sched, _ = _build_seeded_scheduler()
    app = create_app(scheduler=sched, audit_path=tmp_path / "missing.json", frontend_index=FRONTEND_INDEX)
    with TestClient(app) as client:
        resp = client.get("/api/apex/audit")
        assert resp.status_code == 404
        assert resp.json()["ok"] is False


def test_nav_history_reads_mongo_collection_and_handles_empty() -> None:
    class _FakeCursor:
        def __init__(self, docs: list[dict[str, Any]]) -> None:
            self._docs = docs

        def sort(self, field: str, direction: int) -> "_FakeCursor":
            self._docs.sort(key=lambda d: d.get(field, ""), reverse=(direction < 0))
            return self

        async def to_list(self, length: int | None = None) -> list[dict[str, Any]]:
            return list(self._docs[:length] if length is not None else self._docs)

    class _FakeCol:
        def __init__(self, docs: list[dict[str, Any]]) -> None:
            self._docs = docs

        def find(self, query: dict[str, Any]) -> _FakeCursor:
            return _FakeCursor(list(self._docs))

    class _FakeDB:
        def __init__(self, docs: list[dict[str, Any]]) -> None:
            self._docs = docs

        def __bool__(self) -> bool:
            raise NotImplementedError("Database objects do not implement truth value testing")

        def __getitem__(self, name: str) -> _FakeCol:
            assert name == COL_NAV_SNAPSHOTS
            return _FakeCol(self._docs)

    sched, _ = _build_seeded_scheduler()
    fake_db = _FakeDB(
        [
            {"ts": "2026-12-27T00:00:00+00:00", "nav_usd": 10_000.0, "btc_benchmark_nav": 10_000.0, "drawdown_pct": 0.0},
            {"ts": "2026-12-28T00:00:00+00:00", "nav_usd": 10_500.0, "btc_benchmark_nav": 10_200.0, "drawdown_pct": 0.0},
        ]
    )
    app = create_app(scheduler=sched, db=fake_db, audit_path=AUDIT_FILE, frontend_index=FRONTEND_INDEX)
    with TestClient(app) as client:
        data = client.get("/api/apex/nav-history?days=30").json()
        assert data["count"] == 2
        assert data["points"][0]["nav_norm"] == pytest.approx(100.0)
        assert data["points"][1]["nav_norm"] == pytest.approx(105.0)
        assert data["points"][1]["btc_norm"] == pytest.approx(102.0)

    # Bootstrap day 1 with empty DB and no snapshot yet -> clean empty list
    sched_empty, _ = _build_seeded_scheduler()
    sched_empty._last_snapshot = None
    app_empty = create_app(scheduler=sched_empty, db=_FakeDB([]), audit_path=AUDIT_FILE, frontend_index=FRONTEND_INDEX)
    with TestClient(app_empty) as client:
        data = client.get("/api/apex/nav-history?days=30").json()
        assert data["count"] == 0
        assert data["points"] == []


def test_websocket_connection_manager_prunes_broken_clients() -> None:
    class _GoodWS:
        def __init__(self) -> None:
            self.messages: list[dict[str, Any]] = []

        async def accept(self) -> None:
            return None

        async def send_json(self, payload: dict[str, Any]) -> None:
            self.messages.append(payload)

        async def close(self) -> None:
            return None

    class _BrokenWS:
        async def accept(self) -> None:
            return None

        async def send_json(self, payload: dict[str, Any]) -> None:
            raise RuntimeError("socket closed unexpectedly")

        async def close(self) -> None:
            raise RuntimeError("already closed")

    async def _run() -> None:
        mgr = ConnectionManager()
        good = _GoodWS()
        bad = _BrokenWS()
        await mgr.connect(good)  # type: ignore[arg-type]
        await mgr.connect(bad)  # type: ignore[arg-type]
        assert mgr.active_count == 2

        sent = await mgr.broadcast({"type": "state_update", "data": {"ok": True}})
        assert sent == 1
        assert mgr.active_count == 1
        assert good.messages == [{"type": "state_update", "data": {"ok": True}}]

        await mgr.close_all()
        assert mgr.active_count == 0

    asyncio.run(_run())


def test_websocket_endpoint_initial_snapshot_and_ping() -> None:
    sched, _ = _build_seeded_scheduler()
    app = create_app(scheduler=sched, audit_path=AUDIT_FILE, frontend_index=FRONTEND_INDEX)
    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            initial = ws.receive_json()
            assert initial["type"] == "state_update"
            assert "nav_usd" in initial["data"]
            ws.send_text("ping")
            pong = ws.receive_json()
            assert pong["type"] == "pong"


def test_frontend_cockpit_sanity_checks() -> None:
    assert FRONTEND_INDEX.is_file()
    html = FRONTEND_INDEX.read_text(encoding="utf-8")

    # Dark institutional palette, no purple AI-slop gradients, no build step
    assert "#090b10" in html
    assert "#11151d" in html
    assert "#1c2330" in html
    assert "linear-gradient" not in html
    assert "MOONSHOT-CEX v10 APEX" in html
    assert "Chart.js" in html

    # All referenced /api/apex/* routes must exist in backend/apex_server.py
    api_paths = set(re.findall(r"/api/apex/[a-z0-9\-/]+", html))
    expected = {
        "/api/apex/state",
        "/api/apex/sleeves",
        "/api/apex/nav-history",
        "/api/apex/nav-tieout",
        "/api/apex/audit",
        "/api/apex/promotion-gate",
        "/api/apex/trades",
        "/api/apex/rebalance/dry-run",
        "/api/apex/emergency-halt",
    }
    assert expected.issubset(api_paths)

    # Confirm zero unknown /api/ paths
    all_api_paths = set(re.findall(r"/api/[a-z0-9\-/]+", html))
    assert all(p.startswith("/api/apex/") for p in all_api_paths)

    # Verify audit JSON key mapping aligns with UI references
    audit = json.loads(AUDIT_FILE.read_text(encoding="utf-8"))
    assert "T5_Balanced_Vol35" in audit["champion_profiles_and_stability"]
    assert "markov_5k_base" in audit["champion_profiles_and_stability"]["T5_Balanced_Vol35"]["markov_5k"]
    assert "champion_T5" in audit["adversarial_black_swan_stress"]
