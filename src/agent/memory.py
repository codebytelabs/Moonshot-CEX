"""
WorkspaceMemory — per-run scratchpad that survives context compaction.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class WorkspaceMemory:
    """Holds immutable goal + mutable key/value scratchpad for one agent run."""

    goal: str = ""
    _store: dict[str, Any] = field(default_factory=dict)

    def set(self, key: str, value: Any) -> None:
        self._store[key] = value

    def get(self, key: str, default: Any = None) -> Any:
        return self._store.get(key, default)

    def delete(self, key: str) -> None:
        self._store.pop(key, None)

    def all(self) -> dict[str, Any]:
        return dict(self._store)

    def summary(self) -> str:
        lines = [f"Goal: {self.goal}"]
        for k, v in self._store.items():
            lines.append(f"  {k}: {v}")
        return "\n".join(lines)
