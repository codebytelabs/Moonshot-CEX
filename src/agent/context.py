"""
ContextBuilder — assembles the system prompt for an agent run.
Injects persistent memory recall + active skills hints.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .persistent_memory import PersistentMemory

MOONSHOT_PERSONA = """You are a Moonshot-CEX trading intelligence agent.
You have access to live market data, position info, and domain skills.
Your role is ADVISORY ONLY — final trade decisions are made by the Bayesian engine and risk manager.
Always output a structured JSON block at the end of your reasoning with keys:
  verdict (proceed|proceed_reduced|veto|wait),
  confidence_adjust (float in [-0.5, +0.5]),
  conviction (high|medium|low),
  thesis_long (str), thesis_short (str),
  risk_gates_triggered (list[str]),
  monitor_keys (list[{metric, threshold, action}])
"""


class ContextBuilder:
    def __init__(
        self,
        persona: str = MOONSHOT_PERSONA,
        memory: "PersistentMemory | None" = None,
    ) -> None:
        self._persona = persona
        self._memory = memory

    def build(
        self,
        skill_hints: str = "",
        memory_tags: list[str] | None = None,
        memory_query: str = "",
        extra: str = "",
    ) -> str:
        parts = [self._persona]

        if self._memory and (memory_query or memory_tags):
            recalls = self._memory.recall(query=memory_query, tags=memory_tags, limit=5)
            if recalls:
                parts.append("\n## Relevant Memory")
                for r in recalls:
                    parts.append(f"- [{r['id']}] {r['text'][:300]}")

        if skill_hints:
            parts.append(f"\n## Active Skills\n{skill_hints}")

        if extra:
            parts.append(f"\n## Context\n{extra}")

        return "\n".join(parts)
