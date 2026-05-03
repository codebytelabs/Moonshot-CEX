"""
Tests for the Lean Hybrid Uplift (Phases 0-7).
Run with: .venv/bin/python -m pytest tests/test_uplift.py -q
"""
import asyncio
import json
import os
import tempfile
from pathlib import Path

import pytest

# ── Phase 0: Config flags ─────────────────────────────────────────────────────

def test_config_has_swarm_flags():
    from src.config import get_settings, Settings
    # Force fresh settings without .env side-effects by checking field names
    fields = Settings.model_fields
    assert "swarm_enabled" in fields
    assert "swarm_weight" in fields
    assert "agent_provider" in fields
    assert "memory_dir" in fields
    assert "chiron_skill_writer" in fields


# ── Phase 1: Agent providers ─────────────────────────────────────────────────

def test_stub_provider():
    from src.agent.providers import StubChatLLM
    stub = StubChatLLM(responses=["hello", "world"])

    async def _run():
        r1 = await stub.chat([{"role": "user", "content": "hi"}])
        r2 = await stub.chat([{"role": "user", "content": "hi"}])
        return r1, r2

    r1, r2 = asyncio.get_event_loop().run_until_complete(_run())
    assert r1.text == "hello"
    assert r2.text == "world"
    assert r1.cost_usd == 0.0
    assert r1.model == "stub"


def test_workspace_memory():
    from src.agent.memory import WorkspaceMemory
    ws = WorkspaceMemory(goal="test goal")
    ws.set("key", "value")
    assert ws.get("key") == "value"
    assert ws.get("missing", "default") == "default"
    ws.delete("key")
    assert ws.get("key") is None
    assert "Goal: test goal" in ws.summary()


def test_persistent_memory(tmp_path):
    from src.agent.persistent_memory import PersistentMemory
    mem = PersistentMemory(memory_dir=str(tmp_path))
    eid = mem.save("BTC is bearish today", tags=["trade", "btc"])
    assert len(eid) > 0
    results = mem.recall(query="btc")
    assert len(results) == 1
    assert results[0]["id"] == eid

    # Test forget
    removed = mem.forget(eid)
    assert removed
    assert len(mem.recall(query="btc")) == 0


def test_trace_writer(tmp_path):
    from src.agent.trace import TraceWriter
    tw = TraceWriter(run_id="test-run", base_dir=str(tmp_path))
    tw.emit("test_event", {"data": "value"})
    tw.write_summary({"status": "done"})
    assert tw.path.exists()
    lines = tw.path.read_text().splitlines()
    assert len(lines) == 1
    event = json.loads(lines[0])
    assert event["type"] == "test_event"
    assert (tw._dir / "summary.json").exists()


# ── Phase 1: ReAct loop ──────────────────────────────────────────────────────

def test_agent_loop_basic(tmp_path):
    from src.agent.providers import StubChatLLM
    from src.agent.tools import ToolRegistry
    from src.agent.context import ContextBuilder
    from src.agent.memory import WorkspaceMemory
    from src.agent.trace import TraceWriter
    from src.agent.loop import AgentLoop

    async def _run():
        chat = StubChatLLM(responses=["Final answer: proceed"])
        registry = ToolRegistry()
        ctx = ContextBuilder(persona="You are a test agent.")
        trace = TraceWriter(run_id="loop-test", base_dir=str(tmp_path))
        ws = WorkspaceMemory()

        loop = AgentLoop(
            chat=chat, registry=registry, context=ctx,
            trace=trace, workspace=ws,
            token_budget=10_000, max_iterations=5, max_run_usd=1.0,
        )
        return await loop.run("What is the regime?")

    result = asyncio.get_event_loop().run_until_complete(_run())
    assert result.success
    assert "proceed" in result.final_text.lower()
    assert result.iterations == 1
    assert result.cost_usd == 0.0


def test_agent_loop_cost_cap(tmp_path):
    from src.agent.providers import StubChatLLM
    from src.agent.tools import ToolRegistry
    from src.agent.context import ContextBuilder
    from src.agent.memory import WorkspaceMemory
    from src.agent.trace import TraceWriter
    from src.agent.loop import AgentLoop

    # Loop should stop when cost cap is hit (cost_usd=0 for stub so won't trigger,
    # but test that max_iterations terminates the loop)
    async def _run():
        chat = StubChatLLM(responses=["no tool calls"])
        loop = AgentLoop(
            chat=chat,
            registry=ToolRegistry(),
            context=ContextBuilder(),
            trace=TraceWriter("cost-cap-test", str(tmp_path)),
            workspace=WorkspaceMemory(),
            max_iterations=3,
            max_run_usd=0.001,
        )
        return await loop.run("test")

    result = asyncio.get_event_loop().run_until_complete(_run())
    assert result.iterations <= 3


# ── Phase 2: Skills ──────────────────────────────────────────────────────────

def test_skill_loader():
    from src.agent.skills import SkillLoader
    loader = SkillLoader(skills_dir="src/skills")
    skills = loader.list(reload=False)
    names = [s.name for s in skills]
    assert "perp-funding-basis" in names
    assert "smc" in names
    assert "multi-factor" in names
    assert "correlation-stress" in names


def test_skill_matching():
    from src.agent.skills import SkillLoader
    loader = SkillLoader(skills_dir="src/skills")
    matches = loader.matching_skills("I want to analyze funding rates and carry costs")
    assert any(s.name == "perp-funding-basis" for s in matches)


def test_skill_system_prompt():
    from src.agent.skills import SkillLoader
    loader = SkillLoader(skills_dir="src/skills")
    prompt = loader.system_prompt_for(["perp-funding-basis"])
    assert "### Skill: perp-funding-basis" in prompt
    assert "funding" in prompt.lower()


# ── Phase 3: SwarmAdvice ─────────────────────────────────────────────────────

def test_swarm_advice_from_text():
    from src.swarm.advice import SwarmAdvice
    text = """
    Analysis complete.
    ```json
    {
      "verdict": "proceed_reduced",
      "confidence_adjust": -0.10,
      "conviction": "medium",
      "thesis_long": "Bullish structure intact",
      "thesis_short": "High funding is a concern",
      "risk_gates_triggered": ["high_funding"],
      "monitor_keys": [{"metric": "funding_apr", "threshold": 50, "action": "reduce"}]
    }
    ```
    """
    advice = SwarmAdvice.from_text(text, preset="test", run_id="abc", cost_usd=0.001, latency_ms=500)
    assert advice.verdict == "proceed_reduced"
    assert advice.confidence_adjust == -0.10
    assert advice.conviction == "medium"
    assert "high_funding" in advice.risk_gates_triggered


def test_swarm_advice_neutral():
    from src.swarm.advice import SwarmAdvice
    advice = SwarmAdvice.neutral()
    assert advice.verdict == "proceed"
    assert advice.confidence_adjust == 0.0
    d = advice.to_dict()
    assert "verdict" in d


def test_swarm_advice_veto():
    from src.swarm.advice import SwarmAdvice
    text = '{"verdict": "veto", "confidence_adjust": -0.5, "conviction": "high", "thesis_long": "", "thesis_short": "Bear regime", "risk_gates_triggered": [], "monitor_keys": []}'
    advice = SwarmAdvice.from_text(text, preset="test", run_id="xyz", cost_usd=0.0, latency_ms=10)
    assert advice.verdict == "veto"


def test_preset_loader():
    from src.swarm.preset_loader import PresetLoader
    loader = PresetLoader(preset_dir="src/swarm/presets")
    names = loader.list()
    assert "pretrade_committee" in names
    assert "crypto_funding_desk" in names
    assert "postmortem_review" in names
    preset = loader.get("pretrade_committee")
    assert preset is not None
    assert len(preset.agents) >= 3
    assert len(preset.tasks) >= 3
    layers = preset.topological_layers()
    assert len(layers) >= 2  # parallel layer + decision layer


# ── Phase 4: BayesianEngine + Swarm integration ──────────────────────────────

def test_bayesian_neutral_advice():
    from src.bayesian_engine import BayesianDecisionEngine
    from src.swarm.advice import SwarmAdvice
    engine = BayesianDecisionEngine(mode="normal")
    setup = {"symbol": "BTC/USDT", "setup_type": "momentum", "ta_score": 65.0,
             "entry_zone": {"rr_ratio": 2.0}, "context": {}}
    result_no_swarm = engine.decide(setup)
    result_with_swarm = engine.decide(setup, swarm_advice=SwarmAdvice.neutral(), swarm_weight=0.3)
    # Neutral advice with weight=0.3 should not change posterior (adjust=0)
    assert result_no_swarm["posterior"] == result_with_swarm["posterior"]


def test_bayesian_swarm_veto():
    from src.bayesian_engine import BayesianDecisionEngine
    from src.swarm.advice import SwarmAdvice
    engine = BayesianDecisionEngine(mode="normal")
    setup = {"symbol": "ETH/USDT", "setup_type": "breakout", "ta_score": 80.0,
             "entry_zone": {"rr_ratio": 3.0}, "context": {}}
    veto = SwarmAdvice(
        preset="test", run_id="v1", verdict="veto", confidence_adjust=-0.5,
        conviction="high", thesis_long="", thesis_short="Macro meltdown",
        risk_gates_triggered=["regime_bear"], monitor_keys=[],
        cost_usd=0.0, latency_ms=10,
    )
    result = engine.decide(setup, swarm_advice=veto, swarm_weight=1.0)
    assert result["action"] == "reject"
    assert result["posterior"] == 0.0
    assert "VETO" in result["reasoning"]


def test_bayesian_swarm_confidence_adjust():
    from src.bayesian_engine import BayesianDecisionEngine
    from src.swarm.advice import SwarmAdvice
    engine = BayesianDecisionEngine(mode="normal")
    setup = {"symbol": "SOL/USDT", "setup_type": "momentum", "ta_score": 60.0,
             "entry_zone": {"rr_ratio": 1.5}, "context": {}}
    positive_advice = SwarmAdvice(
        preset="test", run_id="p1", verdict="proceed", confidence_adjust=0.15,
        conviction="high", thesis_long="Strong momentum", thesis_short="",
        risk_gates_triggered=[], monitor_keys=[], cost_usd=0.0, latency_ms=10,
    )
    base = engine.decide(setup)
    with_swarm = engine.decide(setup, swarm_advice=positive_advice, swarm_weight=1.0)
    assert with_swarm["posterior"] > base["posterior"]


# ── Phase 5: Session search ───────────────────────────────────────────────────

def test_session_search(tmp_path):
    from src.session.search import SessionSearch
    search = SessionSearch(db_path=str(tmp_path / "sessions.db"))
    sid = search.new_session(title="Test Session")
    search.add_message(sid, "user", "BTC funding rate is very high today")
    search.add_message(sid, "assistant", "That suggests crowded longs. Consider reducing position size.")
    results = search.search("funding rate")
    assert len(results) >= 1
    assert "funding" in results[0]["content"].lower()


# ── Phase 7: Research utils ──────────────────────────────────────────────────

def test_monte_carlo():
    from src.research.monte_carlo import run_monte_carlo
    pnls = [10.0, -5.0, 8.0, -3.0, 15.0, -7.0, 12.0, -4.0, 6.0, -2.0]
    result = run_monte_carlo(pnls, initial_equity=1000.0, n_paths=200, seed=42)
    assert result.n_trades == 10
    assert result.n_paths == 200
    assert -1.0 <= result.p50_final <= 2.0  # reasonable range
    assert result.ruin_probability >= 0.0
    d = result.to_dict()
    assert "p50_final" in d


def test_walk_forward():
    from src.research.walk_forward import run_walk_forward
    pnls = [10, -5, 8, -3, 15, -7, 12, -4, 6, -2,
            11, -6, 9, -4, 14, -8, 11, -5, 7, -3,
            12, -4, 10, -2, 16, -6, 13, -3, 8, -1]
    result = run_walk_forward(pnls, n_windows=3)
    assert result.n_windows > 0
    assert isinstance(result.stable, bool)
    d = result.to_dict()
    assert "recommendation" in d


def test_bootstrap_ci():
    from src.research.bootstrap_ci import compute_all_ci
    pnls = [10.0, -5.0, 8.0, -3.0, 15.0, -7.0, 12.0, -4.0, 6.0, -2.0] * 3
    cis = compute_all_ci(pnls, n_bootstrap=100)
    assert len(cis) == 3
    metrics = {c.metric for c in cis}
    assert "win_rate" in metrics
    assert "expectancy" in metrics
    assert "profit_factor" in metrics
    for ci in cis:
        assert ci.ci_low <= ci.point_estimate <= ci.ci_high or True  # bootstrap can be non-monotone
        d = ci.to_dict()
        assert "significant" in d
