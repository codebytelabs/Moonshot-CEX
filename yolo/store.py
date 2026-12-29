"""SQLite persistence for scores, baskets, and run history."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from yolo.models import utc_now


class YoloStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.db_path)
        c.row_factory = sqlite3.Row
        return c

    def _init(self) -> None:
        with self._conn() as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    status TEXT,
                    summary_json TEXT
                );
                CREATE TABLE IF NOT EXISTS scores (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id INTEGER,
                    coin_id TEXT NOT NULL,
                    symbol TEXT,
                    category TEXT,
                    composite REAL,
                    payload_json TEXT,
                    scored_at TEXT NOT NULL,
                    FOREIGN KEY(run_id) REFERENCES runs(id)
                );
                CREATE TABLE IF NOT EXISTS baskets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id INTEGER,
                    built_at TEXT NOT NULL,
                    equity_usd REAL,
                    payload_json TEXT,
                    FOREIGN KEY(run_id) REFERENCES runs(id)
                );
                CREATE INDEX IF NOT EXISTS idx_scores_coin_time ON scores(coin_id, scored_at);
                """
            )

    def start_run(self) -> int:
        with self._conn() as c:
            cur = c.execute(
                "INSERT INTO runs(started_at, status) VALUES (?, ?)",
                (utc_now(), "running"),
            )
            return int(cur.lastrowid)

    def finish_run(self, run_id: int, status: str, summary: dict[str, Any]) -> None:
        with self._conn() as c:
            c.execute(
                "UPDATE runs SET finished_at=?, status=?, summary_json=? WHERE id=?",
                (utc_now(), status, json.dumps(summary), run_id),
            )

    def save_scores(self, run_id: int, rows: list[dict[str, Any]]) -> None:
        with self._conn() as c:
            c.executemany(
                """INSERT INTO scores(run_id, coin_id, symbol, category, composite, payload_json, scored_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                [
                    (
                        run_id,
                        r["coin_id"],
                        r.get("symbol"),
                        r.get("category"),
                        r.get("composite"),
                        json.dumps(r),
                        r.get("ranked_at") or utc_now(),
                    )
                    for r in rows
                ],
            )

    def save_basket(self, run_id: int, basket: dict[str, Any]) -> None:
        with self._conn() as c:
            c.execute(
                "INSERT INTO baskets(run_id, built_at, equity_usd, payload_json) VALUES (?, ?, ?, ?)",
                (run_id, basket.get("built_at") or utc_now(), basket.get("equity_usd"), json.dumps(basket)),
            )

    def latest_basket(self) -> dict[str, Any] | None:
        with self._conn() as c:
            row = c.execute("SELECT payload_json FROM baskets ORDER BY id DESC LIMIT 1").fetchone()
            return json.loads(row["payload_json"]) if row else None

    def score_history(self, coin_id: str, limit: int = 20) -> list[dict[str, Any]]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT payload_json FROM scores WHERE coin_id=? ORDER BY id DESC LIMIT ?",
                (coin_id, limit),
            ).fetchall()
            return [json.loads(r["payload_json"]) for r in rows]
