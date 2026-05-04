import asyncio
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.swarm.engine import SwarmEngine
from src.swarm.preset_loader import AgentSpec, SwarmPreset, TaskSpec


class _SlowLoop:
    def __init__(self, **kwargs):
        del kwargs

    async def run(self, **kwargs):
        del kwargs
        await asyncio.sleep(0.7)
        return type("Result", (), {"final_text": '{"verdict":"proceed"}', "cost_usd": 0.0})()


def _build_preset() -> SwarmPreset:
    return SwarmPreset(
        name="timeout_test",
        title="Timeout Test",
        description="single task timeout",
        agents=[
            AgentSpec(
                id="a1",
                role="tester",
                system_prompt="You are a tester.",
                tools=[],
                skills=[],
                max_iterations=1,
            )
        ],
        tasks=[
            TaskSpec(
                id="t1",
                agent_id="a1",
                prompt_template="hello",
                depends_on=[],
                input_from={},
                timeout_ms=10,
            )
        ],
        advice_schema_version=1,
    )


def test_task_timeout_returns_skip_stub(monkeypatch):
    import src.swarm.engine as engine_mod

    monkeypatch.setattr(engine_mod, "AgentLoop", _SlowLoop)

    engine = SwarmEngine(
        chat=object(),
        registry=object(),
        skill_loader=None,
        base_trace_dir=tempfile.mkdtemp(),
    )
    preset = _build_preset()

    advice = asyncio.run(engine.run(preset=preset, inputs={}, budget_usd=0.10, timeout_seconds=1))

    assert advice.verdict == "wait"
    assert "timeout" in advice.thesis_long.lower()


class _RaisingLoop:
    """AgentLoop stub that raises an exception (e.g. HTTP 402 Payment Required)."""
    def __init__(self, **kwargs):
        del kwargs

    async def run(self, **kwargs):
        del kwargs
        raise RuntimeError("HTTP 402 Payment Required")


def test_api_failure_returns_proceed_fail_open(monkeypatch):
    """When the LLM API itself fails (402, 5xx, network error), the swarm
    must fail-OPEN (verdict=proceed) so the underlying Bayesian gate decides
    — not block every trade because OpenRouter is down."""
    import src.swarm.engine as engine_mod

    monkeypatch.setattr(engine_mod, "AgentLoop", _RaisingLoop)

    engine = SwarmEngine(
        chat=object(),
        registry=object(),
        skill_loader=None,
        base_trace_dir=tempfile.mkdtemp(),
    )
    preset = _build_preset()

    advice = asyncio.run(engine.run(preset=preset, inputs={}, budget_usd=0.10, timeout_seconds=5))

    assert advice.verdict == "proceed", \
        f"swarm must fail-open on API errors, got verdict={advice.verdict}"
    assert "swarm_api_unavailable" in advice.risk_gates_triggered
    assert advice.confidence_adjust == 0.0  # neutral, no boost or penalty
