"""
conversations/store.py — Local SQLite store for conversations, action items and facts.

The data model follows Omi's (backend/models/conversation.py, memories): a
conversation has a transcript and, once processed, a title / overview /
category; action items and facts are extracted from it. Everything stays on
the device (Config.CONVERSATIONS_DB_PATH).
"""

import os
import sqlite3
import threading
import time
from datetime import datetime

from ..config import Config

PENDING, PROCESSED, DISCARDED = "pending", "processed", "discarded"


class ConversationStore:
    def __init__(self, path=None):
        self.path  = path or Config.CONVERSATIONS_DB_PATH
        self._lock = threading.Lock()
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.executescript(
            "CREATE TABLE IF NOT EXISTS conversations ("
            " id         INTEGER PRIMARY KEY AUTOINCREMENT,"
            " started    REAL NOT NULL,"
            " finished   REAL NOT NULL,"
            " transcript TEXT NOT NULL,"
            " status     TEXT NOT NULL DEFAULT 'pending',"
            " title      TEXT DEFAULT '',"
            " overview   TEXT DEFAULT '',"
            " category   TEXT DEFAULT '');"
            "CREATE TABLE IF NOT EXISTS action_items ("
            " id              INTEGER PRIMARY KEY AUTOINCREMENT,"
            " conversation_id INTEGER,"
            " ts              REAL NOT NULL,"
            " text            TEXT NOT NULL,"
            " done            INTEGER NOT NULL DEFAULT 0);"
            "CREATE TABLE IF NOT EXISTS facts ("
            " id              INTEGER PRIMARY KEY AUTOINCREMENT,"
            " conversation_id INTEGER,"
            " ts              REAL NOT NULL,"
            " text            TEXT NOT NULL);"
            "CREATE INDEX IF NOT EXISTS idx_conversations_started ON conversations(started);"
        )
        self._db.commit()

    # ── Conversations ─────────────────────────────────

    def create(self, started, finished, transcript):
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO conversations (started, finished, transcript) VALUES (?, ?, ?)",
                (started, finished, transcript))
            self._db.commit()
            return cur.lastrowid

    def get(self, conversation_id):
        """(id, started, finished, transcript, status, title, overview, category) or None."""
        with self._lock:
            return self._db.execute(
                "SELECT id, started, finished, transcript, status, title, overview, category "
                "FROM conversations WHERE id = ?", (conversation_id,)).fetchone()

    def pending_ids(self):
        with self._lock:
            return [r[0] for r in self._db.execute(
                "SELECT id FROM conversations WHERE status = ? ORDER BY started", (PENDING,))]

    def mark_discarded(self, conversation_id):
        with self._lock:
            self._db.execute("UPDATE conversations SET status = ? WHERE id = ?",
                             (DISCARDED, conversation_id))
            self._db.commit()

    def save_structure(self, conversation_id, title, overview, category, action_items, facts):
        now = time.time()
        with self._lock:
            self._db.execute(
                "UPDATE conversations SET status = ?, title = ?, overview = ?, category = ? WHERE id = ?",
                (PROCESSED, title, overview, category, conversation_id))
            self._db.executemany(
                "INSERT INTO action_items (conversation_id, ts, text) VALUES (?, ?, ?)",
                [(conversation_id, now, t) for t in action_items])
            self._db.executemany(
                "INSERT INTO facts (conversation_id, ts, text) VALUES (?, ?, ?)",
                [(conversation_id, now, t) for t in facts])
            self._db.commit()

    def summaries(self, start=None, end=None, query=None, limit=10):
        """Processed conversations as (started, title, overview), newest first.

        Optional time window and keyword filter (any word of `query`).
        """
        where, args = ["status = ?"], [PROCESSED]
        if start is not None:
            where.append("started >= ?")
            args.append(start)
        if end is not None:
            where.append("started < ?")
            args.append(end)
        words = _keywords(query)
        if words:
            where.append("(" + " OR ".join(
                "lower(title || ' ' || overview || ' ' || transcript) LIKE ?" for _ in words) + ")")
            args += [f"%{w}%" for w in words]
        with self._lock:
            return self._db.execute(
                f"SELECT started, title, overview FROM conversations WHERE {' AND '.join(where)} "
                f"ORDER BY started DESC LIMIT ?", (*args, limit)).fetchall()

    # ── Action items ──────────────────────────────────

    def open_action_items(self, limit=20):
        """(id, text) of tasks not done yet, oldest first."""
        with self._lock:
            return self._db.execute(
                "SELECT id, text FROM action_items WHERE done = 0 ORDER BY ts LIMIT ?",
                (limit,)).fetchall()

    def complete_action_item(self, description):
        """Mark the open task that best matches `description` done; returns its text or None."""
        wanted = set(_keywords(description))
        best, best_score = None, 0
        for item_id, text in self.open_action_items(limit=200):
            score = len(wanted & set(_keywords(text)))
            if score > best_score:
                best, best_score = (item_id, text), score
        if not best:
            return None
        with self._lock:
            self._db.execute("UPDATE action_items SET done = 1 WHERE id = ?", (best[0],))
            self._db.commit()
        return best[1]

    # ── Facts ─────────────────────────────────────────

    def facts(self, limit=40):
        """Most recent facts, oldest first."""
        with self._lock:
            rows = self._db.execute("SELECT text FROM facts ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
        return [r[0] for r in reversed(rows)]

    def close(self):
        with self._lock:
            self._db.close()

    @staticmethod
    def format_summaries(rows):
        return "\n".join(f"[{datetime.fromtimestamp(ts).strftime('%a %H:%M')}] {title}: {overview}"
                         for ts, title, overview in rows)


_STOPWORDS = {"the", "and", "with", "for", "you", "that", "this", "from", "have", "what", "did",
              "was", "were", "about", "who", "when", "where", "how", "does", "ايه", "اللي", "مين"}


def _keywords(text):
    words = (text or "").lower().replace("?", " ").replace("؟", " ").split()
    return [w for w in words if len(w) > 2 and w not in _STOPWORDS][:8]
