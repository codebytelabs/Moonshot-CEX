"""Tests for the swarm rate-limit gate (per-symbol cooldown + hourly cap + cost cap)."""
from __future__ import annotations

import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


def _reset_state(server):
    server._swarm_last_call_per_symbol.clear()
    server._swarm_call_timestamps.clear()
    server._swarm_call_costs.clear()


def test_per_symbol_cooldown_blocks_repeat_call(monkeypatch):
    from backend import server

    _reset_state(server)
    monkeypatch.setattr(server.cfg, "swarm_per_symbol_cooldown_sec", 1800)
    monkeypatch.setattr(server.cfg, "swarm_max_calls_per_hour", 100)
    monkeypatch.setattr(server.cfg, "swarm_daily_cost_cap_usd", 100.0)

    allowed, _ = server._swarm_should_call("PAXG/USDT:USDT")
    assert allowed, "first call must be allowed"

    server._swarm_record_call("PAXG/USDT:USDT", 0.0017)

    allowed, reason = server._swarm_should_call("PAXG/USDT:USDT")
    assert not allowed, f"second call within cooldown must be blocked, got allowed reason={reason}"
    assert "per_symbol_cooldown" in reason

    # different symbol still allowed
    allowed2, _ = server._swarm_should_call("ETH/USDT:USDT")
    assert allowed2, "different symbol must not be blocked by per-symbol cooldown"


def test_hourly_cap_blocks_after_n_calls(monkeypatch):
    from backend import server

    _reset_state(server)
    monkeypatch.setattr(server.cfg, "swarm_per_symbol_cooldown_sec", 0)  # disable per-symbol
    monkeypatch.setattr(server.cfg, "swarm_max_calls_per_hour", 3)
    monkeypatch.setattr(server.cfg, "swarm_daily_cost_cap_usd", 100.0)

    for i in range(3):
        server._swarm_record_call(f"SYM{i}", 0.001)

    allowed, reason = server._swarm_should_call("NEW/USDT:USDT")
    assert not allowed, "4th call must be blocked by hourly cap"
    assert "hourly_cap_hit" in reason


def test_daily_cost_cap_kill_switch(monkeypatch):
    from backend import server

    _reset_state(server)
    monkeypatch.setattr(server.cfg, "swarm_per_symbol_cooldown_sec", 0)
    monkeypatch.setattr(server.cfg, "swarm_max_calls_per_hour", 1000)
    monkeypatch.setattr(server.cfg, "swarm_daily_cost_cap_usd", 0.005)

    # Two calls totalling $0.0034 — under cap
    server._swarm_record_call("SYM_A", 0.0017)
    server._swarm_record_call("SYM_B", 0.0017)
    allowed, _ = server._swarm_should_call("NEXT/USDT")
    assert allowed, "calls under daily cap must be allowed"

    # Third call pushes total to $0.0051 — over cap
    server._swarm_record_call("SYM_C", 0.0017)
    allowed, reason = server._swarm_should_call("NEXT/USDT")
    assert not allowed, "call after cap exceeded must be blocked"
    assert "daily_cost_cap_hit" in reason


def test_snapshot_reports_metrics(monkeypatch):
    from backend import server

    _reset_state(server)
    server._swarm_record_call("AAA", 0.001)
    server._swarm_record_call("BBB", 0.002)

    snap = server._swarm_rate_limit_snapshot()
    assert snap["calls_last_hour"] == 2
    assert abs(snap["cost_last_24h_usd"] - 0.003) < 1e-6
    assert snap["symbols_in_cooldown"] == 2
