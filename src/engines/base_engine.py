from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List

from src.portfolio.intent import StrategyIntent


@dataclass
class EngineState:
    enabled: bool = True
    kill_switch_reason: str = ""
    drawdown_pct: float = 0.0
    last_run_ts: float = 0.0
    metadata: Dict[str, Any] = field(default_factory=dict)


class BaseStrategyEngine(ABC):
    name: str = "base"

    def __init__(self) -> None:
        self.state = EngineState()

    def kill(self, reason: str) -> None:
        self.state.enabled = False
        self.state.kill_switch_reason = reason

    def revive(self) -> None:
        self.state.enabled = True
        self.state.kill_switch_reason = ""

    def can_run(self) -> bool:
        return self.state.enabled

    @abstractmethod
    def generate_intents(self, *args: Any, **kwargs: Any) -> List[StrategyIntent]:
        raise NotImplementedError

    def _filter_valid(self, intents: Iterable[StrategyIntent]) -> List[StrategyIntent]:
        valid: List[StrategyIntent] = []
        for intent in intents:
            ok, _ = intent.validate()
            if ok:
                valid.append(intent)
        return valid
