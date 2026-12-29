"""Paper/live holdings ledger."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from yolo.models import utc_now


@dataclass
class Holding:
    coin_id: str
    symbol: str
    name: str
    qty: float
    avg_entry: float
    mark: float
    cost_usd: float
    market_usd: float
    weight_pct: float
    pnl_pct: float
    tier: str = "growth"
    category: str = "unknown"
    action: str = "Hold"
    action_reason: str = ""
    composite: float = 0.0
    opened_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class OrderIntent:
    side: str  # buy | sell
    coin_id: str
    symbol: str
    notional_usd: float
    action: str
    reason: str
    composite: float = 0.0
    venue: str = "spot"  # spot | alpha
    alpha_symbol: str = ""
    spot_executable: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class Ledger:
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
                CREATE TABLE IF NOT EXISTS holdings (
                    coin_id TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS cash (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    cash_usd REAL NOT NULL,
                    equity_usd REAL NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pm_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                """
            )
            row = c.execute("SELECT cash_usd FROM cash WHERE id=1").fetchone()
            if not row:
                c.execute(
                    "INSERT INTO cash(id, cash_usd, equity_usd, updated_at) VALUES (1, ?, ?, ?)",
                    (0.0, 0.0, utc_now()),
                )

    def bootstrap_cash(self, equity_usd: float) -> None:
        """Seed cash if ledger empty (first run)."""
        with self._conn() as c:
            holdings = c.execute("SELECT COUNT(*) AS n FROM holdings").fetchone()["n"]
            cash = c.execute("SELECT cash_usd, equity_usd FROM cash WHERE id=1").fetchone()
            if holdings == 0 and (cash["equity_usd"] or 0) == 0:
                c.execute(
                    "UPDATE cash SET cash_usd=?, equity_usd=?, updated_at=? WHERE id=1",
                    (equity_usd, equity_usd, utc_now()),
                )

    def get_cash(self) -> float:
        with self._conn() as c:
            return float(c.execute("SELECT cash_usd FROM cash WHERE id=1").fetchone()["cash_usd"])

    def set_cash_equity(self, cash: float, equity: float) -> None:
        with self._conn() as c:
            c.execute(
                "UPDATE cash SET cash_usd=?, equity_usd=?, updated_at=? WHERE id=1",
                (cash, equity, utc_now()),
            )

    def list_holdings(self) -> list[Holding]:
        with self._conn() as c:
            rows = c.execute("SELECT payload_json FROM holdings").fetchall()
        out: list[Holding] = []
        for r in rows:
            d = json.loads(r["payload_json"])
            out.append(Holding(**{k: d[k] for k in Holding.__dataclass_fields__ if k in d}))
        return out

    def upsert_holding(self, h: Holding) -> None:
        h.updated_at = utc_now()
        with self._conn() as c:
            c.execute(
                "INSERT INTO holdings(coin_id, payload_json, updated_at) VALUES (?,?,?) "
                "ON CONFLICT(coin_id) DO UPDATE SET payload_json=excluded.payload_json, updated_at=excluded.updated_at",
                (h.coin_id, json.dumps(h.to_dict()), h.updated_at),
            )

    def delete_holding(self, coin_id: str) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM holdings WHERE coin_id=?", (coin_id,))

    def save_orders(self, orders: list[OrderIntent], status: str = "planned") -> None:
        with self._conn() as c:
            for o in orders:
                c.execute(
                    "INSERT INTO orders(created_at, payload_json, status) VALUES (?,?,?)",
                    (utc_now(), json.dumps(o.to_dict()), status),
                )

    def save_snapshot(self, payload: dict[str, Any]) -> None:
        with self._conn() as c:
            c.execute(
                "INSERT INTO pm_snapshots(created_at, payload_json) VALUES (?,?)",
                (utc_now(), json.dumps(payload)),
            )

    def latest_snapshot(self) -> dict[str, Any] | None:
        with self._conn() as c:
            row = c.execute("SELECT payload_json FROM pm_snapshots ORDER BY id DESC LIMIT 1").fetchone()
            return json.loads(row["payload_json"]) if row else None

    def equity_history(self, limit: int = 200) -> list[dict[str, Any]]:
        """NAV points from PM snapshots (oldest → newest)."""
        with self._conn() as c:
            rows = c.execute(
                "SELECT created_at, payload_json FROM pm_snapshots ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        points: list[dict[str, Any]] = []
        for r in reversed(rows):
            try:
                p = json.loads(r["payload_json"])
            except Exception:
                continue
            eq = float(p.get("equity_usd") or 0)
            if eq <= 0:
                continue
            # ISO → unix
            ts = r["created_at"] or ""
            try:
                from datetime import datetime, timezone

                dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                t = int(dt.timestamp())
            except Exception:
                continue
            points.append(
                {
                    "t": t,
                    "v": round(eq, 2),
                    "cash_usd": round(float(p.get("cash_usd") or 0), 2),
                    "invested_usd": round(float(p.get("invested_usd") or 0), 2),
                    "holdings_n": len(p.get("holdings") or []),
                }
            )
        return points

    def recent_orders(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT created_at, status, payload_json FROM orders ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        out = []
        for r in rows:
            d = json.loads(r["payload_json"])
            d["created_at"] = r["created_at"]
            d["status"] = r["status"]
            out.append(d)
        return out
