"""
SQLite-backed conversation memory.

Each row is one turn (user or bot) for a given session key (the target bot
username). History is capped at ``HISTORY_LIMIT`` most-recent messages.
"""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import List, Tuple


class Memory:
    def __init__(self, db_path: str, history_limit: int = 30) -> None:
        self.db_path = db_path
        self.history_limit = history_limit
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_db()

    def _init_db(self) -> None:
        with self._lock, sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS messages (
                    session TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    ts REAL NOT NULL,
                    PRIMARY KEY (session, seq)
                )
                """
            )
            conn.commit()

    def _next_seq(self, session: str) -> int:
        with sqlite3.connect(self.db_path) as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(seq), -1) + 1 FROM messages WHERE session = ?",
                (session,),
            ).fetchone()
        return int(row[0]) if row else 0

    def append(self, session: str, role: str, content: str) -> int:
        """Store one message and return its sequence number within the session."""
        import time

        with self._lock, sqlite3.connect(self.db_path) as conn:
            seq = self._next_seq(session)
            conn.execute(
                "INSERT INTO messages (session, seq, role, content, ts) VALUES (?, ?, ?, ?, ?)",
                (session, seq, role, content, time.time()),
            )
            conn.commit()
        # Trim older messages beyond the limit.
        with self._lock, sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                DELETE FROM messages
                WHERE session = ?
                  AND seq NOT IN (
                    SELECT seq FROM messages WHERE session = ?
                    ORDER BY seq DESC LIMIT ?
                  )
                """,
                (session, session, self.history_limit),
            )
            conn.commit()
        return seq

    def rows(self, session: str) -> List[dict]:
        """Full rows (seq, role, content, ts) for the UI, oldest -> newest."""
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT seq, role, content, ts FROM messages WHERE session = ? ORDER BY seq ASC",
                (session,),
            ).fetchall()
        return [{"seq": r[0], "role": r[1], "text": r[2], "ts": r[3]} for r in rows]

    def history(self, session: str) -> List[Tuple[str, str]]:
        """Return list of (role, content) ordered oldest -> newest."""
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT role, content FROM messages WHERE session = ? ORDER BY seq ASC",
                (session,),
            ).fetchall()
        return [(r[0], r[1]) for r in rows]

    def clear(self, session: str) -> None:
        with self._lock, sqlite3.connect(self.db_path) as conn:
            conn.execute("DELETE FROM messages WHERE session = ?", (session,))
            conn.commit()

    def render(self, session: str, target: str) -> str:
        """Render history as plain text for the GLM prompt."""
        lines = []
        for role, content in self.history(session):
            who = "you" if role == "user" else f"@{target}"
            lines.append(f"{who}: {content}")
        return "\n".join(lines)
