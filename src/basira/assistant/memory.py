"""
assistant/memory.py — Timestamped memory of what the glasses saw, read and answered.
Omi-style loop: capture → remember → retrieve. Stored locally in SQLite.
"""

import os
import sqlite3
import threading
import time
from datetime import datetime

from ..config import Config

# kind values: "scene" (background capture), "described", "read", "question", "answer"


def sample_rows(rows, limit):
    """Evenly thin a long list (e.g. a full day of memories) down to `limit` rows."""
    if len(rows) <= limit:
        return rows
    step = len(rows) / limit
    return [rows[int(i * step)] for i in range(limit)]


class Memory:
    def __init__(self, path=None):
        self.path  = path or Config.MEMORY_DB_PATH
        self._lock = threading.Lock()
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS memories ("
            " id      INTEGER PRIMARY KEY AUTOINCREMENT,"
            " ts      REAL NOT NULL,"
            " kind    TEXT NOT NULL,"
            " text    TEXT NOT NULL,"
            " objects TEXT DEFAULT '')"
        )
        self._db.execute("CREATE INDEX IF NOT EXISTS idx_memories_ts ON memories(ts)")
        # Added for optional Omi cloud sync (omi/sync.py); migrate older databases
        cols = {row[1] for row in self._db.execute("PRAGMA table_info(memories)")}
        if "synced" not in cols:
            self._db.execute("ALTER TABLE memories ADD COLUMN synced INTEGER DEFAULT 0")
        self._db.commit()

    def add(self, kind, text, objects=None, ts=None):
        text = (text or "").strip()
        if not text:
            return
        with self._lock:
            self._db.execute(
                "INSERT INTO memories (ts, kind, text, objects) VALUES (?, ?, ?, ?)",
                (ts or time.time(), kind, text, ", ".join(objects or [])),
            )
            self._db.commit()

    def recent(self, limit=None):
        """Most recent memories, returned oldest first."""
        limit = limit or Config.MEMORY_ASK_LIMIT
        with self._lock:
            rows = self._db.execute(
                "SELECT ts, kind, text, objects FROM memories ORDER BY ts DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return list(reversed(rows))

    def since(self, ts):
        with self._lock:
            return self._db.execute(
                "SELECT ts, kind, text, objects FROM memories WHERE ts >= ? ORDER BY ts",
                (ts,),
            ).fetchall()

    def between(self, start, end):
        with self._lock:
            return self._db.execute(
                "SELECT ts, kind, text, objects FROM memories WHERE ts >= ? AND ts < ? ORDER BY ts",
                (start, end),
            ).fetchall()

    def today(self):
        midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        return self.since(midnight.timestamp())

    def search(self, query, limit=20):
        """Memories whose text contains any word of `query`, newest first."""
        words = [w for w in query.lower().split() if len(w) > 2][:6] or [query.lower()]
        where = " OR ".join("lower(text) LIKE ?" for _ in words)
        with self._lock:
            return self._db.execute(
                f"SELECT ts, kind, text, objects FROM memories WHERE {where} "
                f"ORDER BY ts DESC LIMIT ?",
                (*[f"%{w}%" for w in words], limit),
            ).fetchall()

    def unsynced(self, kinds, limit=200):
        """Rows not yet pushed to Omi, oldest first: (id, ts, kind, text, objects)."""
        marks = ",".join("?" * len(kinds))
        with self._lock:
            return self._db.execute(
                f"SELECT id, ts, kind, text, objects FROM memories "
                f"WHERE synced = 0 AND kind IN ({marks}) ORDER BY ts LIMIT ?",
                (*kinds, limit),
            ).fetchall()

    def mark_synced(self, ids):
        with self._lock:
            self._db.executemany("UPDATE memories SET synced = 1 WHERE id = ?",
                                 [(i,) for i in ids])
            self._db.commit()

    def clear(self):
        with self._lock:
            self._db.execute("DELETE FROM memories")
            self._db.commit()

    def close(self):
        with self._lock:
            self._db.close()

    @staticmethod
    def format(rows):
        """Render memories as a compact log for the LLM prompt."""
        lines = []
        for ts, kind, text, objects in rows:
            stamp = datetime.fromtimestamp(ts).strftime("%H:%M")
            extra = f" [objects: {objects}]" if objects else ""
            lines.append(f"[{stamp}] ({kind}) {text}{extra}")
        return "\n".join(lines)
