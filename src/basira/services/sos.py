"""
services/sos.py — Emergency alerts with durable state and honest delivery reporting.

Every alert is a row in SQLite before anything is sent, and every status change is kept in
an append-only history, so a crash or power cut cannot lose an alert or its record.

    pending ──► sending ──► accepted     Telegram's Bot API said ok. It did NOT confirm a
       ▲           │                     person saw it; there is no such signal.
       │           ├──────► retrying ──► (back to sending after a delay)
       │           ├──────► failed       permanent error, or attempts exhausted
       │           └──────► unknown      attempts exhausted and at least one attempt timed
       │                                 out after the request left, so it may have arrived
    dry_run                              recorded only; nothing was sent
    cancelled                            withdrawn while pending or retrying, never mid-send

No status means "delivered". A send only happens through a transport, and the only real
transport is built by `build_transport`, which requires dry run off, credentials present and
a profile other than simulation.
"""

from __future__ import annotations

import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass

import requests

from ..config import Config

PENDING, SENDING, RETRYING = "pending", "sending", "retrying"
ACCEPTED, FAILED, UNKNOWN = "accepted", "failed", "unknown"
DRY_RUN, CANCELLED = "dry_run", "cancelled"
ACTIVE_STATES = (PENDING, SENDING, RETRYING)
TERMINAL_STATES = (ACCEPTED, FAILED, UNKNOWN, DRY_RUN, CANCELLED)
# Known NOT to have reached anyone: a phone retry that reuses the request id starts a new
# alert. UNKNOWN is deliberately absent: that message may well have arrived, so a retry of the
# same press must not send it again automatically. A fresh press (new request id, or the GPIO
# button) still starts a new alert: that is the user asking again, not an automatic resend.
RESTARTABLE_STATES = (FAILED, CANCELLED)
POSSIBLE_REPEAT = ("POSSIBLE REPEAT: an earlier attempt to send this alert may already have "
                   "arrived (no reply was received).")

SCHEMA_VERSION = 1
SCHEMA = """
CREATE TABLE IF NOT EXISTS sos_events (
    id              TEXT PRIMARY KEY,
    request_id      TEXT UNIQUE,
    created_at      REAL NOT NULL,
    source          TEXT NOT NULL,
    message         TEXT NOT NULL,
    latitude        REAL,
    longitude       REAL,
    status          TEXT NOT NULL,
    attempts        INTEGER NOT NULL DEFAULT 0,
    next_attempt_at REAL NOT NULL DEFAULT 0,
    maybe_sent      INTEGER NOT NULL DEFAULT 0,
    provider_ref    TEXT,
    last_error      TEXT
);
CREATE TABLE IF NOT EXISTS sos_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id    TEXT NOT NULL REFERENCES sos_events(id),
    at          REAL NOT NULL,
    from_status TEXT,
    to_status   TEXT NOT NULL,
    detail      TEXT
);
CREATE INDEX IF NOT EXISTS idx_sos_status ON sos_events(status, next_attempt_at);
"""


@dataclass(frozen=True)
class SendResult:
    """accepted: the provider took it. retryable: try again. maybe_sent: the request may
    have reached the provider even though no answer came back."""
    accepted: bool
    retryable: bool = False
    maybe_sent: bool = False
    error: str | None = None
    provider_ref: str | None = None
    retry_after: float | None = None


class TelegramTransport:
    name = "telegram"

    def __init__(self, token, chat_id, timeout=None):
        self._url = f"https://api.telegram.org/bot{token}/sendMessage"
        self._chat_id = chat_id
        self._timeout = timeout or Config.SOS_SEND_TIMEOUT

    def send(self, text):
        try:
            response = requests.post(self._url, json={"chat_id": self._chat_id, "text": text},
                                     timeout=(5.0, self._timeout))
        except requests.exceptions.ConnectTimeout:
            return SendResult(False, retryable=True, error="connection timed out")
        except requests.exceptions.Timeout:
            return SendResult(False, retryable=True, maybe_sent=True, error="no reply from Telegram")
        except requests.exceptions.RequestException as e:
            # Never log str(e): the exception text contains the URL, and the URL the bot token.
            return SendResult(False, retryable=True, error=type(e).__name__)

        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.status_code == 200 and body.get("ok"):
            return SendResult(True, provider_ref=str(body.get("result", {}).get("message_id", "")))
        if response.status_code == 429:
            retry_after = body.get("parameters", {}).get("retry_after")
            return SendResult(False, retryable=True, error="rate limited", retry_after=retry_after)
        if response.status_code >= 500:
            return SendResult(False, retryable=True, error=f"telegram HTTP {response.status_code}")
        # Bad token or chat id: repeating cannot help, and the user must be told.
        return SendResult(False, error=f"telegram HTTP {response.status_code}: "
                                       f"{body.get('description', 'rejected')}")


def build_transport():
    """The real transport, or None. Safe by default: None means dry run."""
    if Config.SOS_DRY_RUN or Config.PROFILE == "simulation":
        return None
    if not (Config.TELEGRAM_BOT_TOKEN and Config.TELEGRAM_CHAT_ID):
        return None
    return TelegramTransport(Config.TELEGRAM_BOT_TOKEN, Config.TELEGRAM_CHAT_ID)


class SosStore:
    """SQLite access. One connection guarded by a lock: alerts are rare, simplicity wins."""

    def __init__(self, path):
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=FULL")    # an accepted SOS must survive power loss
        self._db.execute("PRAGMA foreign_keys=ON")
        self._migrate()

    def _migrate(self):
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise RuntimeError(f"Database schema {version} is newer than this code ({SCHEMA_VERSION})")
        if version < 1:
            self._db.executescript(SCHEMA)
            self._db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    def close(self):
        with self._lock:
            self._db.close()

    def insert(self, event_id, request_id, source, message, latitude, longitude, status, supersedes=None):
        """Create an alert. `supersedes` is a finished alert that owned `request_id`: the id moves
        to the new alert (so retries of this press stay idempotent) and the old one records it."""
        now = time.time()
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                if supersedes:
                    old = self._db.execute("SELECT status FROM sos_events WHERE id=?", (supersedes,)).fetchone()
                    self._db.execute("UPDATE sos_events SET request_id=NULL WHERE id=?", (supersedes,))
                    self._db.execute(
                        "INSERT INTO sos_history (event_id, at, from_status, to_status, detail) "
                        "VALUES (?,?,?,?,?)",
                        (supersedes, now, old["status"], old["status"],
                         f"request id {request_id} reused for new alert {event_id}"))
                self._db.execute(
                    "INSERT INTO sos_events (id, request_id, created_at, source, message, latitude, "
                    "longitude, status) VALUES (?,?,?,?,?,?,?,?)",
                    (event_id, request_id, now, source, message, latitude, longitude, status))
                self._db.execute(
                    "INSERT INTO sos_history (event_id, at, from_status, to_status, detail) "
                    "VALUES (?,?,NULL,?,?)", (event_id, now, status, f"created by {source}"))
                self._db.execute("COMMIT")
            except Exception:
                self._db.execute("ROLLBACK")
                raise

    def transition(self, event_id, to_status, detail=None, from_states=None, **fields):
        """Change status and record it, atomically. Terminal states cannot be left, and with
        `from_states` the change happens only from one of those states."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                row = self._db.execute("SELECT status FROM sos_events WHERE id=?", (event_id,)).fetchone()
                if (row is None or row["status"] in TERMINAL_STATES
                        or (from_states is not None and row["status"] not in from_states)):
                    self._db.execute("ROLLBACK")
                    return False
                assignments = ", ".join(f"{k}=?" for k in ("status", *fields))
                self._db.execute(f"UPDATE sos_events SET {assignments} WHERE id=?",
                                 (to_status, *fields.values(), event_id))
                self._db.execute(
                    "INSERT INTO sos_history (event_id, at, from_status, to_status, detail) "
                    "VALUES (?,?,?,?,?)", (event_id, time.time(), row["status"], to_status, detail))
                self._db.execute("COMMIT")
                return True
            except Exception:
                self._db.execute("ROLLBACK")
                raise

    def note(self, event_id, detail):
        """Append a history line without changing the status (for facts learned too late)."""
        with self._lock:
            row = self._db.execute("SELECT status FROM sos_events WHERE id=?", (event_id,)).fetchone()
            if row is None:
                return False
            self._db.execute(
                "INSERT INTO sos_history (event_id, at, from_status, to_status, detail) VALUES (?,?,?,?,?)",
                (event_id, time.time(), row["status"], row["status"], detail))
            return True

    def _query(self, sql, args=()):
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, args).fetchall()]

    def get(self, event_id):
        rows = self._query("SELECT * FROM sos_events WHERE id=?", (event_id,))
        if not rows:
            return None
        rows[0]["history"] = self._query(
            "SELECT at, from_status, to_status, detail FROM sos_history WHERE event_id=? ORDER BY id",
            (event_id,))
        return rows[0]

    def by_request_id(self, request_id):
        rows = self._query("SELECT id FROM sos_events WHERE request_id=?", (request_id,))
        return self.get(rows[0]["id"]) if rows else None

    def latest_since(self, since):
        """Newest alert a repeat press should join: one still being sent, or one recently
        sent. Cancelled, failed and unknown alerts never count, so pressing again after a
        failure always starts a fresh attempt."""
        marks = ",".join("?" * len(ACTIVE_STATES))
        rows = self._query(
            f"SELECT id FROM sos_events WHERE status IN ({marks}) "
            "OR (status IN (?,?) AND created_at>=?) ORDER BY created_at DESC LIMIT 1",
            (*ACTIVE_STATES, ACCEPTED, DRY_RUN, since))
        return self.get(rows[0]["id"]) if rows else None

    def list(self, limit=50):
        return self._query("SELECT * FROM sos_events ORDER BY created_at DESC LIMIT ?", (limit,))

    def due(self, now):
        return self._query(
            "SELECT * FROM sos_events WHERE status IN (?,?) AND next_attempt_at<=? ORDER BY created_at",
            (PENDING, RETRYING, now))

    def interrupted(self):
        return self._query("SELECT * FROM sos_events WHERE status=?", (SENDING,))


class SosService:
    def __init__(self, store=None, transport=None, on_change=None):
        self.store = store or SosStore(Config.SOS_DB_PATH)
        self.transport = transport if transport is not None else build_transport()
        self._on_change = on_change or (lambda event: None)
        self._create_lock = threading.Lock()
        self._wake = threading.Event()
        self._running = False
        self._thread = None

    @property
    def dry_run(self):
        return self.transport is None

    def start(self):
        self._recover_interrupted()
        self._running = True
        self._thread = threading.Thread(target=self._run, daemon=True, name="sos")
        self._thread.start()
        print(f"[SOS] Service started ({'DRY RUN, nothing is sent' if self.dry_run else 'live'})")

    def stop(self):
        self._running = False
        self._wake.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=Config.SOS_SEND_TIMEOUT + 6.0)
        self.store.close()

    def _recover_interrupted(self):
        """The process died during a send, so that message may or may not have left."""
        for row in self.store.interrupted():
            self.store.transition(row["id"], RETRYING, "recovered after restart",
                                  maybe_sent=1, next_attempt_at=0)

    def trigger(self, source, message="", latitude=None, longitude=None, request_id=None):
        """Record an alert and queue it. Returns (event, created). A repeat press joins the
        current alert instead of creating a second one."""
        with self._create_lock:
            superseded = None
            if request_id:
                existing = self.store.by_request_id(request_id)
                if existing and existing["status"] not in RESTARTABLE_STATES:
                    return existing, False
                if existing:
                    # The phone kept this id after a lost reply, and that alert has since
                    # failed or ended. Returning it would mean this press sends nothing.
                    superseded = existing["id"]
            recent = self.store.latest_since(time.time() - Config.SOS_COOLDOWN)
            if recent:
                return recent, False
            event_id = uuid.uuid4().hex
            status = DRY_RUN if self.dry_run else PENDING
            self.store.insert(event_id, request_id, source, message or "SOS from Basira",
                              latitude, longitude, status, supersedes=superseded)
        self._wake.set()
        event = self.store.get(event_id)
        self._on_change(event)
        return event, True

    def cancel(self, event_id):
        """Withdraw an alert that is waiting to be sent. Refused while a send is in flight
        (SENDING): the message may already be with Telegram, and "cancelled" would then be a
        false report. The caller can cancel again once the attempt has settled."""
        cancelled = self.store.transition(event_id, CANCELLED, "cancelled by user",
                                          from_states=(PENDING, RETRYING))
        return self.store.get(event_id) if cancelled else None

    def _format(self, event):
        when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(event["created_at"]))
        lines = [f"SOS from Basira user: {event['message']}", f"Time: {when}", f"Source: {event['source']}"]
        if event["latitude"] is not None and event["longitude"] is not None:
            lines.append(f"Location: https://maps.google.com/?q={event['latitude']},{event['longitude']}")
        else:
            lines.append("Location: not available")
        return "\n".join(lines)

    def _run(self):
        while self._running:
            self._wake.clear()
            try:
                for event in self.store.due(time.time()):
                    if not self._running:
                        return
                    self._attempt(event)
            except Exception as e:
                print(f"[SOS] Worker error: {type(e).__name__}: {e}")
            self._wake.wait(timeout=1.0)

    def _attempt(self, event):
        event_id = event["id"]
        attempt = event["attempts"] + 1
        if not self.store.transition(event_id, SENDING, f"attempt {attempt}", attempts=attempt):
            return
        try:
            text = self._format(event)
            if event["maybe_sent"]:
                # Telegram has no idempotency key, so a resend after a timeout can duplicate the
                # message. For an SOS a duplicate is far less harmful than a missing alert, so it
                # IS retried, but labelled, so the recipient knows it is the same emergency.
                text = f"{POSSIBLE_REPEAT}\nAttempt {attempt} of alert {event_id[:8]}\n{text}"
            result = self.transport.send(text)
        except Exception as e:
            result = SendResult(False, retryable=True, maybe_sent=True, error=type(e).__name__)

        maybe_sent = bool(event["maybe_sent"] or result.maybe_sent)
        if result.accepted:
            if not self.store.transition(event_id, ACCEPTED, "provider accepted; recipient read not confirmed",
                                         provider_ref=result.provider_ref, last_error=None):
                # The alert ended while this send was in flight. Its status stays, but the
                # fact that Telegram took the message must never be lost.
                self.store.note(event_id, f"provider accepted message {result.provider_ref} "
                                          "after the alert had already ended")
        elif result.retryable and attempt < Config.SOS_MAX_ATTEMPTS:
            delay = result.retry_after or Config.SOS_RETRY_BASE * 2 ** (attempt - 1)
            self.store.transition(event_id, RETRYING, result.error, last_error=result.error,
                                  maybe_sent=int(maybe_sent), next_attempt_at=time.time() + delay)
        else:
            final = UNKNOWN if maybe_sent else FAILED
            self.store.transition(event_id, final, result.error, last_error=result.error,
                                  maybe_sent=int(maybe_sent))
        self._on_change(self.store.get(event_id))
