"""SQLite message archive and Phase 3 Dead-Drop mailbox store for CardputerZero."""

from __future__ import annotations

from pathlib import Path
import sqlite3
import threading
import time
from typing import List, Tuple


class DeadDropStore:
    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(str(db_path), timeout=5.0, check_same_thread=False)
        self.conn.execute("PRAGMA journal_mode=WAL;")
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                room TEXT NOT NULL,
                direction TEXT NOT NULL,
                src_id INTEGER NOT NULL,
                dst_id INTEGER NOT NULL,
                kind TEXT NOT NULL,
                body TEXT NOT NULL
            )
            """
        )
        self.conn.commit()

    def record(self, room: str, direction: str, src_id: int, dst_id: int, kind: str, body: str) -> None:
        with self._lock:
            self.conn.execute(
                "INSERT INTO messages (ts, room, direction, src_id, dst_id, kind, body) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (time.time(), room, direction, src_id, dst_id, kind, body),
            )
            self.conn.commit()

    def recent(self, room: str, limit: int = 20) -> List[Tuple[float, str, int, int, str, str]]:
        with self._lock:
            cur = self.conn.execute(
                "SELECT ts, direction, src_id, dst_id, kind, body FROM messages WHERE room = ? ORDER BY id DESC LIMIT ?",
                (room, limit),
            )
            rows = cur.fetchall()
        rows.reverse()
        return rows

    def close(self) -> None:
        with self._lock:
            self.conn.close()
