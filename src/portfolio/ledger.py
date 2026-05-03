from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Optional

from .position import PortfolioPosition


@dataclass
class PortfolioLedger:
    path: Path = Path("data/portfolio_positions.jsonl")

    def __post_init__(self) -> None:
        self.path = Path(self.path)

    def append(self, position: PortfolioPosition) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(position.to_dict(), sort_keys=True) + "\n")

    def load_all(self) -> List[PortfolioPosition]:
        if not self.path.exists():
            return []
        positions: List[PortfolioPosition] = []
        with self.path.open("r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if line:
                    positions.append(PortfolioPosition.from_dict(json.loads(line)))
        return positions

    def latest_by_id(self) -> List[PortfolioPosition]:
        latest = {}
        for position in self.load_all():
            latest[position.id] = position
        return list(latest.values())

    def replace_snapshot(self, positions: Iterable[PortfolioPosition]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("w", encoding="utf-8") as handle:
            for position in positions:
                handle.write(json.dumps(position.to_dict(), sort_keys=True) + "\n")

    def get(self, position_id: str) -> Optional[PortfolioPosition]:
        for position in reversed(self.load_all()):
            if position.id == position_id:
                return position
        return None
