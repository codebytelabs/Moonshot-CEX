"""
SessionSearch — SQLite FTS5 full-text search over conversation session history.
Creates/migrates the DB on first use. Thread-safe via connection-per-call.
"""
from __future__ import annotations

import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any


class SessionSearch:
    def __init__(self, db_path: str = "data/sessions.db") -> None:
        self._path = Path(db_path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY,
                    title TEXT,
                    created_at REAL,
                    updated_at REAL,
                    metadata TEXT DEFAULT '{}'
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    ts REAL NOT NULL,
                    FOREIGN KEY (session_id) REFERENCES sessions(id)
                )
            """)
            # FTS5 virtual table for full-text search
            conn.execute("""
                CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts
                USING fts5(content, role, session_id UNINDEXED, message_id UNINDEXED)
            """)
            conn.commit()

    def new_session(self, title: str = "", metadata: dict | None = None) -> str:
        session_id = str(uuid.uuid4())[:12]
        now = time.time()
        import json
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO sessions (id, title, created_at, updated_at, metadata) VALUES (?,?,?,?,?)",
                (session_id, title, now, now, json.dumps(metadata or {})),
            )
            conn.commit()
        return session_id

    def add_message(self, session_id: str, role: str, content: str) -> str:
        msg_id = str(uuid.uuid4())[:12]
        now = time.time()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO messages (id, session_id, role, content, ts) VALUES (?,?,?,?,?)",
                (msg_id, session_id, role, content, now),
            )
            conn.execute(
                "INSERT INTO messages_fts (content, role, session_id, message_id) VALUES (?,?,?,?)",
                (content, role, session_id, msg_id),
            )
            conn.execute(
                "UPDATE sessions SET updated_at=? WHERE id=?",
                (now, session_id),
            )
            conn.commit()
        return msg_id

    def search(self, query: str, k: int = 5) -> list[dict[str, Any]]:
        """FTS5 search. Returns top-k matching message excerpts."""
        if not query.strip():
            return []
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT m.id, m.session_id, m.role, m.content, m.ts,
                       snippet(messages_fts, 0, '[', ']', '...', 12) AS excerpt
                FROM messages_fts f
                JOIN messages m ON m.id = f.message_id
                WHERE messages_fts MATCH ?
                ORDER BY rank
                LIMIT ?
                """,
                (query, k),
            ).fetchall()
        return [
            {
                "message_id": r["id"],
                "session_id": r["session_id"],
                "role": r["role"],
                "content": r["content"][:300],
                "excerpt": r["excerpt"],
                "ts": r["ts"],
            }
            for r in rows
        ]

    def get_session_messages(self, session_id: str) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, role, content, ts FROM messages WHERE session_id=? ORDER BY ts",
                (session_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def list_sessions(self, limit: int = 20) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, title, created_at, updated_at FROM sessions ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]
