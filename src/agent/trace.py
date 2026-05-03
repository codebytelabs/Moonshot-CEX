"""
TraceWriter — append-only JSONL trace for a single agent run.
Writes to data/agent_runs/{run_id}/trace.jsonl
"""
from __future__ import annotations

import json
import time
from pathlib import Path


class TraceWriter:
    def __init__(self, run_id: str, base_dir: str = "data/agent_runs") -> None:
        self.run_id = run_id
        self._dir = Path(base_dir) / run_id
        self._dir.mkdir(parents=True, exist_ok=True)
        self._file = self._dir / "trace.jsonl"
        self._events: list[dict] = []

    def emit(self, event_type: str, data: dict) -> None:
        entry = {"ts": time.time(), "type": event_type, **data}
        self._events.append(entry)
        with self._file.open("a") as f:
            f.write(json.dumps(entry) + "\n")

    def write_summary(self, summary: dict) -> None:
        summary_file = self._dir / "summary.json"
        summary_file.write_text(json.dumps(summary, indent=2))

    def events(self) -> list[dict]:
        return list(self._events)

    @property
    def path(self) -> Path:
        return self._file
