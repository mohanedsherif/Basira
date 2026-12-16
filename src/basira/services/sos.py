"""
services/sos.py — Emergency alerts with durable state and honest delivery reporting.

Every alert is a row in SQLite before anything is sent, and every status change is kept in
an append-only history, so a crash or power cut cannot lose an alert or its record.

    pending ──► sending ──► accepted     Telegram's Bot API took the message for at least one
       ▲           │                     contact. It did NOT confirm a person saw it.
       │           ├──────► retrying ──► (back to sending after a delay)
       │           ├──────► failed       permanent error, or retries exhausted
       │           └──────► unknown      retries exhausted and at least one attempt timed
       │                                 out after the request left, so it may have arrived
    dry_run                              recorded only; nothing was sent
    cancelled                            withdrawn before ANY contact's provider accepted it

No status means "delivered". The only confirmation that a person saw an alert is an
ACKNOWLEDGEMENT: the contact replies to the bot with the alert's reply code, which the Pi reads
with getUpdates. Only then is a delivery marked `acknowledged`.

Recipients (schema 2): each alert has one DELIVERY per recipient, with its own state:
  * the contacts saved from the app (sos_contacts) that are enabled when the alert is created;
  * with no saved contact, the chat configured in .env (BASIRA_TELEGRAM_CHAT_ID), as before.
The alert's status is derived from its deliveries: `accepted` when at least one recipient's
provider accepted and none is still being retried; while some still are, the alert stays
`retrying` and the accepted recipients are counted. A recipient that already accepted is never
sent the alert again.

Follow-up messages (a better location, a false alarm, a contact test) are queued in
sos_followups and sent by the same worker, to recipients that accepted the alert only.

A send only happens through a transport, and the only real transport is built by
`build_transport`, which requires dry run off, credentials present and a profile other than
simulation.
"""

from __future__ import annotations

import math
import re
import secrets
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
ACKNOWLEDGED = "acknowledged"          # deliveries only: the contact replied with the code
ACTIVE_STATES = (PENDING, SENDING, RETRYING)
TERMINAL_STATES = (ACCEPTED, FAILED, UNKNOWN, DRY_RUN, CANCELLED)
OPEN_DELIVERY = (PENDING, SENDING, RETRYING)
ACCEPTED_DELIVERY = (ACCEPTED, ACKNOWLEDGED)
# Known NOT to have reached anyone: a phone retry that reuses the request id starts a new
# alert. UNKNOWN is deliberately absent: that message may well have arrived, so a retry of the
# same press must not send it again automatically. A fresh press (new request id, or the GPIO
# button) still starts a new alert: that is the user asking again, not an automatic resend.
RESTARTABLE_STATES = (FAILED, CANCELLED)
POSSIBLE_REPEAT = ("POSSIBLE REPEAT: an earlier attempt to send this alert may already have "
                   "arrived (no reply was received).")

# No retry is ever scheduled further ahead than this. A stored time beyond now + this means the
# clock jumped backwards (the Pi has no battery-backed clock; NTP corrects it after boot), and
# the row is treated as due instead of waiting for the wrong clock to catch up.
MAX_SCHEDULE_DELAY = 900.0

LOCATION_STATUSES = ("available", "permission_denied", "no_fix", "unavailable", "not_requested")
LOCATION_SOURCES = ("last_known", "fresh")
CHAT_ID = re.compile(r"-?\d{5,15}")

# PRAGMA user_version stays 1 on purpose. Releases 74fb463 and dac0ed0 refuse to open a database
# whose user_version is above 1, and they open it while the app starts (app.py builds SosService
# before anything else can catch the error): a user_version of 2 would make a rollback to either
# release fail to start at all. The schema-2 additions are all additive (new nullable columns, new
# tables), which those releases ignore, so the version-2 level is recorded by the presence of
# the sos_contacts table instead. An unreleased build of this code wrote user_version 2; such a
# database is accepted and set back to 1.
SCHEMA_VERSION = 1
SCHEMA_LEVEL = 2
MAX_KNOWN_USER_VERSION = 2
SCHEMA_V1 = """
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
SCHEMA_V2 = """
ALTER TABLE sos_events ADD COLUMN accuracy_m REAL;
ALTER TABLE sos_events ADD COLUMN location_at REAL;
ALTER TABLE sos_events ADD COLUMN location_source TEXT;
ALTER TABLE sos_events ADD COLUMN location_status TEXT;
CREATE TABLE IF NOT EXISTS sos_contacts (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    channel     TEXT NOT NULL DEFAULT 'telegram',
    address     TEXT NOT NULL,
    enabled     INTEGER NOT NULL DEFAULT 1,
    verified_at REAL,
    created_at  REAL NOT NULL,
    UNIQUE (channel, address)
);
CREATE TABLE IF NOT EXISTS sos_deliveries (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id        TEXT NOT NULL REFERENCES sos_events(id),
    contact_id      TEXT,
    name            TEXT NOT NULL,
    address         TEXT,                  -- NULL: the chat configured in .env
    status          TEXT NOT NULL,
    attempts        INTEGER NOT NULL DEFAULT 0,
    maybe_sent      INTEGER NOT NULL DEFAULT 0,
    provider_ref    TEXT,
    last_error      TEXT,
    accepted_at     REAL,
    ack_code        TEXT,
    acknowledged_at REAL
);
CREATE INDEX IF NOT EXISTS idx_sos_deliveries ON sos_deliveries(event_id);
CREATE TABLE IF NOT EXISTS sos_followups (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id        TEXT,
    delivery_id     INTEGER,
    address         TEXT,
    kind            TEXT NOT NULL,         -- location_update, false_alarm, contact_test
    text            TEXT NOT NULL,
    status          TEXT NOT NULL,
    attempts        INTEGER NOT NULL DEFAULT 0,
    next_attempt_at REAL NOT NULL DEFAULT 0,
    provider_ref    TEXT,
    last_error      TEXT,
    created_at      REAL NOT NULL
);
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
        self._base = f"https://api.telegram.org/bot{token}"
        self._chat_id = chat_id
        self._timeout = timeout or Config.SOS_SEND_TIMEOUT

    def send(self, text, chat_id=None):
        """`chat_id` None: the chat configured in .env."""
        try:
            response = requests.post(f"{self._base}/sendMessage",
                                     json={"chat_id": chat_id or self._chat_id, "text": text},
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

    def get_updates(self, offset):
        """Replies sent to the bot since `offset`: ([(update_id, chat_id, text)], error or None).
        Used only to read acknowledgement codes."""
        try:
            response = requests.get(f"{self._base}/getUpdates",
                                    params={"offset": offset, "timeout": 0, "allowed_updates": '["message"]'},
                                    timeout=(5.0, self._timeout))
            body = response.json()
        except (requests.exceptions.RequestException, ValueError) as e:
            return [], type(e).__name__
        if response.status_code != 200 or not body.get("ok"):
            return [], f"telegram HTTP {response.status_code}"
        return parse_updates(body), None


def parse_updates(body):
    """[(update_id, chat_id as text, message text)] from a getUpdates answer."""
    out = []
    for update in body.get("result") or []:
        message = update.get("message") or {}
        chat = message.get("chat") or {}
        if "update_id" in update and "id" in chat:
            out.append((int(update["update_id"]), str(chat["id"]), str(message.get("text") or "")))
    return out


ACK_REPLY = re.compile(r"\bACK\s*(\d{4,6})\b", re.IGNORECASE)


def build_transport():
    """The real transport, or None. Safe by default: None means dry run."""
    if Config.SOS_DRY_RUN or Config.PROFILE == "simulation":
        return None
    if not (Config.TELEGRAM_BOT_TOKEN and Config.TELEGRAM_CHAT_ID):
        return None
    return TelegramTransport(Config.TELEGRAM_BOT_TOKEN, Config.TELEGRAM_CHAT_ID)


def masked(address):
    """A chat id in logs and history: personal data, so only the last 4 digits."""
    if not address:
        return "configured chat"
    return f"…{str(address)[-4:]}"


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

    def _has_level_2(self):
        return self._db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sos_contacts'").fetchone() is not None

    def _migrate(self):
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        if version > MAX_KNOWN_USER_VERSION:
            raise RuntimeError(f"Database schema {version} is newer than this code ({SCHEMA_VERSION})")
        if version < 1:
            self._db.executescript(SCHEMA_V1)
            self._db.execute("PRAGMA user_version=1")
        if not self._has_level_2():
            # Additive only: every version-1 alert and its history stay as they were. One
            # transaction, so a failure leaves the database exactly at level 1.
            self._db.execute("BEGIN IMMEDIATE")
            try:
                for statement in filter(None, (s.strip() for s in SCHEMA_V2.split(";"))):
                    self._db.execute(statement)
                self._db.execute("COMMIT")
            except Exception:
                self._db.execute("ROLLBACK")
                raise
        if version != SCHEMA_VERSION:
            self._db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    def close(self):
        with self._lock:
            self._db.close()

    def _history(self, event_id, now, from_status, to_status, detail):
        self._db.execute(
            "INSERT INTO sos_history (event_id, at, from_status, to_status, detail) VALUES (?,?,?,?,?)",
            (event_id, now, from_status, to_status, detail))

    def insert(self, event_id, request_id, source, message, latitude, longitude, status, supersedes=None,
               location=None, recipients=()):
        """Create an alert and its deliveries in one transaction. `supersedes` is a finished alert
        that owned `request_id`: the id moves to the new alert (so retries of this press stay
        idempotent) and the old one records it. `recipients`: [(contact_id, name, address)]."""
        now = time.time()
        location = location or {}
        delivery_status = DRY_RUN if status == DRY_RUN else PENDING
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                if supersedes:
                    old = self._db.execute("SELECT status FROM sos_events WHERE id=?", (supersedes,)).fetchone()
                    self._db.execute("UPDATE sos_events SET request_id=NULL WHERE id=?", (supersedes,))
                    self._history(supersedes, now, old["status"], old["status"],
                                  f"request id {request_id} reused for new alert {event_id}")
                self._db.execute(
                    "INSERT INTO sos_events (id, request_id, created_at, source, message, latitude, "
                    "longitude, status, accuracy_m, location_at, location_source, location_status) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (event_id, request_id, now, source, message, latitude, longitude, status,
                     location.get("accuracy_m"), location.get("location_at"), location.get("source"),
                     location.get("status") or ("available" if latitude is not None else "not_requested")))
                for contact_id, name, address in recipients:
                    self._db.execute(
                        "INSERT INTO sos_deliveries (event_id, contact_id, name, address, status, ack_code) "
                        "VALUES (?,?,?,?,?,?)",
                        (event_id, contact_id, name, address, delivery_status,
                         f"{secrets.randbelow(9000) + 1000}"))
                self._history(event_id, now, None, status,
                              f"created by {source}" + (f", {len(recipients)} recipient(s)" if recipients else ""))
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
                self._history(event_id, time.time(), row["status"], to_status, detail)
                self._db.execute("COMMIT")
                return True
            except Exception:
                self._db.execute("ROLLBACK")
                raise

    def cancel_if_unsent(self, event_id, detail):
        """Cancel an alert that is waiting (pending/retrying) and that NO recipient's provider has
        accepted yet. Returns (cancelled, reason)."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                row = self._db.execute("SELECT status FROM sos_events WHERE id=?", (event_id,)).fetchone()
                if row is None:
                    self._db.execute("ROLLBACK")
                    return False, "no such alert"
                if row["status"] not in (PENDING, RETRYING):
                    self._db.execute("ROLLBACK")
                    return False, ("a send is in progress; try again in a moment" if row["status"] == SENDING
                                   else f"the alert has already ended ({row['status']})")
                accepted = self._db.execute(
                    "SELECT COUNT(*) FROM sos_deliveries WHERE event_id=? AND status IN (?,?)",
                    (event_id, *ACCEPTED_DELIVERY)).fetchone()[0]
                if accepted:
                    self._db.execute("ROLLBACK")
                    return False, (f"{accepted} contact(s) already received it from Telegram; "
                                   "send a false-alarm message instead")
                now = time.time()
                self._db.execute("UPDATE sos_events SET status=? WHERE id=?", (CANCELLED, event_id))
                self._db.execute("UPDATE sos_deliveries SET status=? WHERE event_id=? AND status IN (?,?,?)",
                                 (CANCELLED, event_id, *OPEN_DELIVERY))
                self._history(event_id, now, row["status"], CANCELLED, detail)
                self._db.execute("COMMIT")
                return True, None
            except Exception:
                self._db.execute("ROLLBACK")
                raise

    def note(self, event_id, detail):
        """Append a history line without changing the status (for facts learned too late)."""
        with self._lock:
            row = self._db.execute("SELECT status FROM sos_events WHERE id=?", (event_id,)).fetchone()
            if row is None:
                return False
            self._history(event_id, time.time(), row["status"], row["status"], detail)
            return True

    def _query(self, sql, args=()):
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, args).fetchall()]

    def _execute(self, sql, args=()):
        with self._lock:
            return self._db.execute(sql, args)

    def get(self, event_id):
        rows = self._query("SELECT * FROM sos_events WHERE id=?", (event_id,))
        if not rows:
            return None
        event = rows[0]
        event["history"] = self._query(
            "SELECT at, from_status, to_status, detail FROM sos_history WHERE event_id=? ORDER BY id",
            (event_id,))
        event["deliveries"] = [public_delivery(d) for d in self.deliveries(event_id)]
        event.update(delivery_counts(event["deliveries"]))
        return event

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
        events = self._query("SELECT * FROM sos_events ORDER BY created_at DESC LIMIT ?", (limit,))
        for event in events:
            event.update(delivery_counts(self.deliveries(event["id"])))
        return events

    def due(self, now):
        return self._query(
            "SELECT * FROM sos_events WHERE status IN (?,?) AND (next_attempt_at<=? OR next_attempt_at>?) "
            "ORDER BY created_at", (PENDING, RETRYING, now, now + MAX_SCHEDULE_DELAY))

    def interrupted(self):
        return self._query("SELECT * FROM sos_events WHERE status=?", (SENDING,))

    # ── deliveries ──
    def deliveries(self, event_id):
        return self._query("SELECT * FROM sos_deliveries WHERE event_id=? ORDER BY id", (event_id,))

    def add_delivery(self, event_id, name, address, status=PENDING, contact_id=None):
        self._execute("INSERT INTO sos_deliveries (event_id, contact_id, name, address, status, ack_code) "
                      "VALUES (?,?,?,?,?,?)",
                      (event_id, contact_id, name, address, status, f"{secrets.randbelow(9000) + 1000}"))

    def update_delivery(self, delivery_id, **fields):
        assignments = ", ".join(f"{k}=?" for k in fields)
        self._execute(f"UPDATE sos_deliveries SET {assignments} WHERE id=?", (*fields.values(), delivery_id))

    def mark_open_deliveries_maybe_sent(self, event_id):
        self._execute("UPDATE sos_deliveries SET maybe_sent=1, status=? WHERE event_id=? AND status IN (?,?,?)",
                      (RETRYING, event_id, *OPEN_DELIVERY))

    def awaiting_ack(self, since):
        return self._query(
            "SELECT d.*, e.created_at AS event_created FROM sos_deliveries d JOIN sos_events e ON e.id=d.event_id "
            "WHERE d.status=? AND d.accepted_at>=? AND d.ack_code IS NOT NULL", (ACCEPTED, since))

    # ── location ──
    def set_location(self, event_id, latitude, longitude, accuracy_m, location_at, source, status):
        with self._lock:
            self._db.execute(
                "UPDATE sos_events SET latitude=?, longitude=?, accuracy_m=?, location_at=?, location_source=?, "
                "location_status=? WHERE id=?",
                (latitude, longitude, accuracy_m, location_at, source, status, event_id))
            row = self._db.execute("SELECT status FROM sos_events WHERE id=?", (event_id,)).fetchone()
            self._history(event_id, time.time(), row["status"], row["status"],
                          f"location updated ({source}, ±{accuracy_m if accuracy_m is not None else '?'} m)"
                          if status == "available" else f"location {status.replace('_', ' ')}")

    # ── contacts ──
    def contacts(self, enabled_only=False):
        sql = "SELECT * FROM sos_contacts" + (" WHERE enabled=1" if enabled_only else "") + " ORDER BY created_at"
        return self._query(sql)

    def add_contact(self, name, address, channel="telegram"):
        contact_id = uuid.uuid4().hex[:12]
        self._execute("INSERT INTO sos_contacts (id, name, channel, address, created_at) VALUES (?,?,?,?,?)",
                      (contact_id, name, channel, address, time.time()))
        return self.contact(contact_id)

    def contact(self, contact_id):
        rows = self._query("SELECT * FROM sos_contacts WHERE id=?", (contact_id,))
        return rows[0] if rows else None

    def update_contact(self, contact_id, **fields):
        assignments = ", ".join(f"{k}=?" for k in fields)
        self._execute(f"UPDATE sos_contacts SET {assignments} WHERE id=?", (*fields.values(), contact_id))
        return self.contact(contact_id)

    def delete_contact(self, contact_id):
        # Past deliveries keep the name and address they were sent to: the history stays true.
        return self._execute("DELETE FROM sos_contacts WHERE id=?", (contact_id,)).rowcount > 0

    # ── follow-ups ──
    def add_followup(self, kind, text, status, event_id=None, delivery_id=None, address=None):
        self._execute("INSERT INTO sos_followups (event_id, delivery_id, address, kind, text, status, created_at) "
                      "VALUES (?,?,?,?,?,?,?)", (event_id, delivery_id, address, kind, text, status, time.time()))

    def due_followups(self, now):
        return self._query("SELECT * FROM sos_followups WHERE status IN (?,?) "
                           "AND (next_attempt_at<=? OR next_attempt_at>?) ORDER BY id",
                           (PENDING, RETRYING, now, now + MAX_SCHEDULE_DELAY))

    def followups(self, event_id=None, kind=None):
        sql, args = "SELECT * FROM sos_followups WHERE 1=1", []
        if event_id is not None:
            sql, args = sql + " AND event_id=?", args + [event_id]
        if kind is not None:
            sql, args = sql + " AND kind=?", args + [kind]
        return self._query(sql + " ORDER BY id", args)

    def update_followup(self, followup_id, **fields):
        assignments = ", ".join(f"{k}=?" for k in fields)
        self._execute(f"UPDATE sos_followups SET {assignments} WHERE id=?", (*fields.values(), followup_id))


def public_delivery(d):
    """A delivery for the app: the chat id is personal data, so only its last 4 digits."""
    return {"id": d["id"], "contact_id": d["contact_id"], "name": d["name"], "address": masked(d["address"]),
            "status": d["status"], "attempts": d["attempts"], "maybe_sent": d["maybe_sent"],
            "accepted_at": d["accepted_at"], "acknowledged_at": d["acknowledged_at"], "last_error": d["last_error"]}


def public_contact(c):
    return {"id": c["id"], "name": c["name"], "channel": c["channel"], "address": masked(c["address"]),
            "enabled": bool(c["enabled"]), "verified": c["verified_at"] is not None,
            "verified_at": c["verified_at"], "created_at": c["created_at"]}


def delivery_counts(deliveries):
    return {"recipients": len(deliveries),
            "accepted_count": sum(1 for d in deliveries if d["status"] in ACCEPTED_DELIVERY),
            "acknowledged_count": sum(1 for d in deliveries if d["status"] == ACKNOWLEDGED)}


def validate_location(body):
    """Location fields from the phone, checked. Returns a dict for the store, or raises ValueError."""
    if body.get("location_status") is None and body.get("latitude") is None and body.get("longitude") is None:
        status = "not_requested"            # an older app that never asks for a position
    else:
        status = str(body.get("location_status") or "available")
    if status not in LOCATION_STATUSES:
        raise ValueError(f"location_status must be one of {', '.join(LOCATION_STATUSES)}")
    if status != "available":
        return {"latitude": None, "longitude": None, "accuracy_m": None, "location_at": None,
                "source": None, "status": status}

    def number(name, low, high, required=True):
        value = body.get(name)
        if value is None and not required:
            return None
        try:
            value = float(value)
        except (TypeError, ValueError):
            raise ValueError(f"{name} must be a number")
        if not math.isfinite(value) or not low <= value <= high:
            raise ValueError(f"{name} must be between {low} and {high}")
        return value

    source = body.get("location_source") or "fresh"
    if source not in LOCATION_SOURCES:
        raise ValueError(f"location_source must be one of {', '.join(LOCATION_SOURCES)}")
    return {"latitude": number("latitude", -90, 90), "longitude": number("longitude", -180, 180),
            "accuracy_m": number("accuracy_m", 0, 100_000, required=False),
            "location_at": number("location_at", 0, 10_000_000_000, required=False),
            "source": source, "status": "available"}


def validate_contact(body):
    name = str(body.get("name") or "").strip()
    address = str(body.get("address") or "").strip()
    channel = str(body.get("channel") or "telegram")
    if channel != "telegram":
        raise ValueError("only telegram contacts are supported")
    if not 1 <= len(name) <= 60:
        raise ValueError("name must be 1 to 60 characters")
    if not CHAT_ID.fullmatch(address):
        raise ValueError("address must be a numeric Telegram chat id (5 to 15 digits)")
    return name, address, channel


class SosService:
    def __init__(self, store=None, transport=None, on_change=None):
        self.store = store or SosStore(Config.SOS_DB_PATH)
        self.transport = transport if transport is not None else build_transport()
        self._on_change = on_change or (lambda event: None)
        self._create_lock = threading.Lock()
        self._wake = threading.Event()
        self._running = False
        self._thread = None
        self._updates_offset = 0
        self._last_ack_poll = float("-inf")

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
        """The process died during a send, so that message may or may not have left. Every
        recipient not yet accepted is flagged, so its resend is labelled as a possible repeat."""
        for row in self.store.interrupted():
            self.store.mark_open_deliveries_maybe_sent(row["id"])
            self.store.transition(row["id"], RETRYING, "recovered after restart",
                                  maybe_sent=1, next_attempt_at=0)

    def _recipients(self):
        contacts = self.store.contacts(enabled_only=True)
        if contacts:
            return [(c["id"], c["name"], c["address"]) for c in contacts]
        # No contact saved from the app: the chat in .env, as before contacts existed.
        return [(None, "configured contact", None)]

    def trigger(self, source, message="", latitude=None, longitude=None, request_id=None, location=None):
        """Record an alert and queue it. Returns (event, created). A repeat press joins the
        current alert instead of creating a second one. `location`: validate_location() output;
        a missing location never delays or blocks the alert."""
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
            if location and location.get("status") == "available":
                latitude, longitude = location["latitude"], location["longitude"]
            self.store.insert(event_id, request_id, source, message or "SOS from Basira",
                              latitude, longitude, status, supersedes=superseded,
                              location=location, recipients=self._recipients())
        self._wake.set()
        event = self.store.get(event_id)
        self._on_change(event)
        return event, True

    def cancel(self, event_id):
        """Withdraw an alert that is waiting to be sent and that no recipient's provider has
        accepted. Refused while a send is in flight (SENDING): the message may already be with
        Telegram, and "cancelled" would then be a false report. See cancel_refusal()."""
        cancelled, _ = self.store.cancel_if_unsent(event_id, "cancelled by user")
        return self.store.get(event_id) if cancelled else None

    def cancel_with_reason(self, event_id):
        cancelled, reason = self.store.cancel_if_unsent(event_id, "cancelled by user")
        event = self.store.get(event_id)
        if cancelled:
            self._on_change(event)
        return (event if cancelled else None), reason

    def false_alarm(self, event_id):
        """After acceptance an alert cannot be withdrawn; this tells every recipient that
        accepted it, or may have received it (UNKNOWN), that it was a false alarm. Returns the
        number of messages queued."""
        event = self.store.get(event_id)
        if event is None:
            return None
        # Once per recipient: a second tap in the app must not send each contact a second notice.
        already = {f["delivery_id"] for f in self.store.followups(event_id=event_id, kind="false_alarm")}
        accepted = [d for d in self.store.deliveries(event_id)
                    if d["status"] in ACCEPTED_DELIVERY + (UNKNOWN, DRY_RUN) and d["id"] not in already]
        text = (f"FALSE ALARM: please ignore the Basira emergency alert {event_id[:8]} sent at "
                f"{time.strftime('%H:%M', time.localtime(event['created_at']))}. The user is safe.")
        for d in accepted:
            self.store.add_followup("false_alarm", text, DRY_RUN if self.dry_run else PENDING,
                                    event_id=event_id, delivery_id=d["id"], address=d["address"])
        if accepted:
            self.store.note(event_id, f"false alarm message queued for {len(accepted)} recipient(s)")
        self._wake.set()
        return len(accepted)

    def update_location(self, event_id, location):
        """A better position after the alert (the phone's fresh fix). Recipients that already
        accepted the alert get a follow-up; the others get it inside the alert itself."""
        event = self.store.get(event_id)
        if event is None:
            return None
        self.store.set_location(event_id, location["latitude"], location["longitude"], location["accuracy_m"],
                                location["location_at"], location["source"], location["status"])
        if location["status"] == "available":
            text = f"Updated location for Basira alert {event_id[:8]}:\n{self._location_line(self.store.get(event_id))}"
            for d in self.store.deliveries(event_id):
                if d["status"] in ACCEPTED_DELIVERY:
                    self.store.add_followup("location_update", text, DRY_RUN if self.dry_run else PENDING,
                                            event_id=event_id, delivery_id=d["id"], address=d["address"])
        self._wake.set()
        return self.store.get(event_id)

    def test_contact(self, contact_id):
        """Queue a test message to one contact. Verification is a human step afterwards: the
        contact says they received it, and the user marks the contact verified in the app."""
        contact = self.store.contact(contact_id)
        if contact is None:
            return None
        text = ("Basira test message: you are listed as an emergency contact. Nothing is wrong. "
                "Please tell the Basira user that you received this message.")
        self.store.add_followup("contact_test", text, DRY_RUN if self.dry_run else PENDING,
                                address=contact["address"])
        self._wake.set()
        return {"queued": True, "dry_run": self.dry_run}

    @staticmethod
    def _location_line(event):
        status = event.get("location_status") or ("available" if event.get("latitude") is not None else None)
        if event.get("latitude") is None or event.get("longitude") is None or status not in (None, "available"):
            reason = {"permission_denied": " (location permission denied on the phone)",
                      "no_fix": " (no GPS fix)", "unavailable": " (no position from the phone)"}.get(status, "")
            return f"Location: not available{reason}"
        parts = []
        if event.get("accuracy_m") is not None:
            parts.append(f"±{event['accuracy_m']:.0f} m")
        if event.get("location_at"):
            age = max(0, event["created_at"] - event["location_at"])
            parts.append(f"{age:.0f} s old at alert time" if age < 3600 else "more than an hour old at alert time")
        detail = f" ({', '.join(parts)})" if parts else ""
        return f"Location{detail}: https://maps.google.com/?q={event['latitude']},{event['longitude']}"

    def _format(self, event, ack_code=None):
        when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(event["created_at"]))
        lines = [f"SOS from Basira user: {event['message']}", f"Time: {when}", f"Source: {event['source']}",
                 self._location_line(event)]
        if ack_code and Config.SOS_ACK_ENABLED:
            lines.append(f"To confirm you have seen this alert, reply to this bot with: ACK {ack_code}")
        return "\n".join(lines)

    def _run(self):
        while self._running:
            self._wake.clear()
            try:
                for event in self.store.due(time.time()):
                    if not self._running:
                        return
                    self._attempt(event)
                self._send_followups()
                self._poll_acknowledgements()
            except Exception as e:
                print(f"[SOS] Worker error: {type(e).__name__}: {e}")
            self._wake.wait(timeout=1.0)

    def _send(self, address, text):
        try:
            return self.transport.send(text) if address is None else self.transport.send(text, chat_id=address)
        except Exception as e:
            return SendResult(False, retryable=True, maybe_sent=True, error=type(e).__name__)

    @staticmethod
    def _retry_delay(attempt, retry_after=None):
        """Seconds until the next attempt, or None to give up. Fast attempts first
        (SOS_MAX_ATTEMPTS, doubling), then one every SOS_RETRY_TAIL_INTERVAL for about
        SOS_RETRY_WINDOW: a 10-minute outage must not lose the alert.

        The window is counted in ATTEMPTS, which are stored, not in wall-clock time. The Pi has
        no battery-backed clock, and the clock jumps when NTP first syncs, which is typically the
        moment the network comes back. A window measured with time.time() would expire at exactly
        that moment and fail the alert just as it could have been sent."""
        tail = math.ceil(Config.SOS_RETRY_WINDOW / max(Config.SOS_RETRY_TAIL_INTERVAL, 1e-3))
        if attempt < Config.SOS_MAX_ATTEMPTS:
            delay = Config.SOS_RETRY_BASE * 2 ** (attempt - 1)
        elif attempt < Config.SOS_MAX_ATTEMPTS + tail:
            delay = Config.SOS_RETRY_TAIL_INTERVAL
        else:
            return None
        return min(retry_after or delay, MAX_SCHEDULE_DELAY)

    def _attempt(self, event):
        event_id = event["id"]
        attempt = event["attempts"] + 1
        if not self.store.transition(event_id, SENDING, f"attempt {attempt}", attempts=attempt):
            return
        deliveries = self.store.deliveries(event_id)
        if not deliveries:
            # An alert from before schema 2 (no recipients recorded): the configured chat.
            self.store.add_delivery(event_id, "configured contact", None,
                                    status=RETRYING if event["maybe_sent"] else PENDING)
            if event["maybe_sent"]:
                self.store.mark_open_deliveries_maybe_sent(event_id)
            deliveries = self.store.deliveries(event_id)

        retry_after, errors = None, []
        for d in deliveries:
            if d["status"] not in (PENDING, RETRYING):
                continue
            text = self._format(event, d["ack_code"])
            if d["maybe_sent"]:
                # Telegram has no idempotency key, so a resend after a timeout can duplicate the
                # message. For an SOS a duplicate is far less harmful than a missing alert, so it
                # IS retried, but labelled, so the recipient knows it is the same emergency.
                text = f"{POSSIBLE_REPEAT}\nAttempt {attempt} of alert {event_id[:8]}\n{text}"
            self.store.update_delivery(d["id"], status=SENDING, attempts=d["attempts"] + 1)
            result = self._send(d["address"], text)
            maybe_sent = int(bool(d["maybe_sent"] or result.maybe_sent))
            if result.accepted:
                # The delivery row is the per-recipient record; the event history keeps one line
                # per status change.
                self.store.update_delivery(d["id"], status=ACCEPTED, accepted_at=time.time(),
                                           provider_ref=result.provider_ref, last_error=None, maybe_sent=maybe_sent)
            elif result.retryable:
                self.store.update_delivery(d["id"], status=RETRYING, last_error=result.error, maybe_sent=maybe_sent)
                errors.append(result.error)
                if result.retry_after:
                    retry_after = max(retry_after or 0, result.retry_after)
            else:
                self.store.update_delivery(d["id"], status=UNKNOWN if maybe_sent else FAILED,
                                           last_error=result.error, maybe_sent=maybe_sent)
                errors.append(result.error)

        self._settle(event_id, attempt, retry_after, errors)
        self._on_change(self.store.get(event_id))

    def _settle(self, event_id, attempt, retry_after, errors):
        event = self.store.get(event_id)
        rows = self.store.deliveries(event_id)
        accepted = [d for d in rows if d["status"] in ACCEPTED_DELIVERY]
        open_ = [d for d in rows if d["status"] in OPEN_DELIVERY]
        maybe_sent = int(bool(event["maybe_sent"] or any(d["maybe_sent"] for d in rows)))
        error = "; ".join(e for e in errors if e) or None
        delay = self._retry_delay(attempt, retry_after) if open_ else None
        if open_ and delay is not None:
            detail = error or "retrying"
            if accepted:
                detail = f"{len(accepted)} recipient(s) accepted; retrying {len(open_)}: {detail}"
            self.store.transition(event_id, RETRYING, detail, last_error=error, maybe_sent=maybe_sent,
                                  next_attempt_at=time.time() + delay)
            return
        for d in open_:                          # out of retries
            self.store.update_delivery(d["id"], status=UNKNOWN if d["maybe_sent"] else FAILED)
        if accepted:
            final, detail = ACCEPTED, (f"provider accepted for {len(accepted)} of {len(rows)} recipient(s); "
                                       "recipient read not confirmed")
        else:
            final, detail = (UNKNOWN if maybe_sent else FAILED), error
        if not self.store.transition(event_id, final, detail, last_error=None if accepted else error,
                                     maybe_sent=maybe_sent,
                                     provider_ref=(accepted[0]["provider_ref"] if accepted else None)):
            # The alert ended while this send was in flight. Its status stays, but the
            # fact that Telegram took the message must never be lost.
            if accepted:
                self.store.note(event_id, f"provider accepted message {accepted[0]['provider_ref']} "
                                          "after the alert had already ended")

    def _send_followups(self):
        if self.dry_run:
            return
        for f in self.store.due_followups(time.time()):
            if not self._running:
                return
            result = self._send(f["address"], f["text"])
            if result.accepted:
                self.store.update_followup(f["id"], status=ACCEPTED, provider_ref=result.provider_ref,
                                           attempts=f["attempts"] + 1, last_error=None)
            elif result.retryable and (delay := self._retry_delay(f["attempts"] + 1, result.retry_after)) is not None:
                # Same persistence as the alert: a false-alarm notice lost to a short outage
                # would leave a contact believing an emergency is still going on.
                self.store.update_followup(f["id"], status=RETRYING, attempts=f["attempts"] + 1,
                                           last_error=result.error, next_attempt_at=time.time() + delay)
            else:
                self.store.update_followup(f["id"], status=FAILED, attempts=f["attempts"] + 1,
                                           last_error=result.error)
            if f["event_id"]:
                self.store.note(f["event_id"], f"{f['kind'].replace('_', ' ')} message to "
                                               f"{masked(f['address'])}: {'accepted' if result.accepted else result.error}")

    def _poll_acknowledgements(self, now=None):
        """Read replies to the bot and mark deliveries whose contact replied with their code.
        Only replies from the chat the alert was sent to count."""
        now = time.time() if now is None else now
        if (self.dry_run or not Config.SOS_ACK_ENABLED or not hasattr(self.transport, "get_updates")
                or now - self._last_ack_poll < Config.SOS_ACK_POLL_SECONDS):
            return
        waiting = self.store.awaiting_ack(now - Config.SOS_ACK_WINDOW)
        if not waiting:
            return
        self._last_ack_poll = now
        updates, error = self.transport.get_updates(self._updates_offset)
        if error:
            return
        for update_id, chat_id, text in updates:
            self._updates_offset = max(self._updates_offset, update_id + 1)
            match = ACK_REPLY.search(text)
            if not match:
                continue
            for d in waiting:
                address = d["address"] or str(Config.TELEGRAM_CHAT_ID)
                if d["ack_code"] == match.group(1) and address == chat_id and d["status"] == ACCEPTED:
                    self.store.update_delivery(d["id"], status=ACKNOWLEDGED, acknowledged_at=now)
                    self.store.note(d["event_id"], f"{d['name']} ({masked(d['address'])}) acknowledged the alert")
                    d["status"] = ACKNOWLEDGED
                    self._on_change(self.store.get(d["event_id"]))
