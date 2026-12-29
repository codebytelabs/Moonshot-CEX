"""SQLite store for MoonshotDEX paper/live book."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from dex.models import Holding, utc_now


class DexStore:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._init()

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.path)
        c.row_factory = sqlite3.Row
        return c

    def _init(self) -> None:
        with self._conn() as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta (
                  k TEXT PRIMARY KEY,
                  v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS holdings (
                  coin_id TEXT PRIMARY KEY,
                  payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS desk (
                  ts TEXT NOT NULL,
                  payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS fills (
                  ts TEXT NOT NULL,
                  payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS nav (
                  ts TEXT NOT NULL,
                  equity REAL NOT NULL,
                  cash REAL NOT NULL
                );
                """
            )

    def get_meta(self, k: str, default: str = "") -> str:
        with self._conn() as c:
            row = c.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
            return row["v"] if row else default

    def set_meta(self, k: str, v: str) -> None:
        with self._conn() as c:
            c.execute(
                "INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                (k, v),
            )

    def cash(self) -> float:
        return float(self.get_meta("cash_usd", "0") or 0)

    def set_cash(self, usd: float) -> None:
        self.set_meta("cash_usd", f"{usd:.6f}")

    def load_holdings(self) -> list[Holding]:
        with self._conn() as c:
            rows = c.execute("SELECT payload FROM holdings").fetchall()
        out: list[Holding] = []
        for r in rows:
            d = json.loads(r["payload"])
            out.append(Holding(**{k: d[k] for k in Holding.__dataclass_fields__ if k in d}))
        return out

    def save_holdings(self, holdings: list[Holding]) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM holdings")
            for h in holdings:
                c.execute(
                    "INSERT INTO holdings(coin_id, payload) VALUES(?,?)",
                    (h.coin_id, json.dumps(h.to_dict())),
                )

    def save_desk(self, rows: list[dict[str, Any]]) -> None:
        with self._conn() as c:
            c.execute("INSERT INTO desk(ts, payload) VALUES(?,?)", (utc_now(), json.dumps(rows)))

    def latest_desk(self, n: int = 25) -> list[dict[str, Any]]:
        with self._conn() as c:
            row = c.execute("SELECT payload FROM desk ORDER BY ts DESC LIMIT 1").fetchone()
        if not row:
            return []
        data = json.loads(row["payload"])
        return data[:n]

    def add_fill(self, fill: dict[str, Any]) -> None:
        with self._conn() as c:
            c.execute("INSERT INTO fills(ts, payload) VALUES(?,?)", (utc_now(), json.dumps(fill)))

    def recent_fills(self, n: int = 40) -> list[dict[str, Any]]:
        with self._conn() as c:
            rows = c.execute("SELECT payload FROM fills ORDER BY ts DESC LIMIT ?", (n,)).fetchall()
        return [json.loads(r["payload"]) for r in rows]

    def record_nav(self, equity: float, cash: float) -> None:
        with self._conn() as c:
            c.execute(
                "INSERT INTO nav(ts, equity, cash) VALUES(?,?,?)",
                (utc_now(), equity, cash),
            )

    def nav_history(self, n: int = 200) -> list[dict[str, Any]]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT ts, equity, cash FROM nav ORDER BY ts DESC LIMIT ?", (n,)
            ).fetchall()
        return [{"ts": r["ts"], "equity": r["equity"], "cash": r["cash"]} for r in reversed(rows)]

    def peak_equity(self) -> float:
        with self._conn() as c:
            row = c.execute("SELECT MAX(equity) AS m FROM nav").fetchone()
        return float(row["m"] or 0)
