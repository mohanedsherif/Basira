"""
sos/store.py — Durable SOS events, cooldown and idempotency keys (SQLite, like the
other Basira stores in .runtime/).

Every state change that must be exclusive is one SQLite write transaction
(`BEGIN IMMEDIATE` or a single conditional UPDATE), so it holds across threads
and across Basira processes sharing the database file:

  accept()          idempotency check + cooldown check + new event + cooldown reservation
  claim()           pending → sending, owned by one worker (with a lease); only one wins
  start_transmit()  "a request may now reach Telegram", renews the lease — only by the owner
  finish()          the outcome — only by the owner
  reconcile()       recovery: touches "sending" events only after their lease has expired

No transaction is held open during speech, camera capture or HTTP.

Cooldown clock: acceptance stores the wall-clock time *and* the system monotonic
clock with this boot's id. Any process on the same boot measures the cooldown
on the monotonic clock, so changing the system time in either direction has no
effect. After a reboot (or where no boot id is available) it falls back to the
wall clock, capped at one cooldown: a clock set backwards extends it by at most
one cooldown, and a clock set forwards can shorten it.

Photos are never stored; history is metadata only (plus the phone's location, when it sent one).
"""

import os
import sqlite3
import threading
import time
import uuid

from ..config import Config
from .messages import SAFE_ERRORS

# Basira runs one wearer per device, and the mobile pairing code identifies that
# device, so every trigger source belongs to the same owner.
DEFAULT_OWNER = "wearer"

PENDING, SENDING, SENT, FAILED, UNKNOWN = "pending", "sending", "sent", "failed", "delivery_unknown"
ACTIVE_STATUSES = (PENDING, SENDING)
PHOTO, TEXT_ONLY = "photo", "text_only"   # delivery_kind

_FIELDS = ("id", "seq", "owner", "created_at", "updated_at", "source", "language", "status",
           "photo_available", "delivery_kind", "telegram_message_id", "attempt_count",
           "error_code", "safe_error_message", "speech_error", "photo_error", "idempotency_key",
           "claimed_by", "lease_until", "transmit_started",
           "latitude", "longitude", "location_accuracy_m", "location_at")
_UPDATABLE = {"status", "photo_available", "delivery_kind", "telegram_message_id", "attempt_count",
              "error_code", "safe_error_message", "speech_error", "photo_error"}

_PROCESS_BOOT_ID = f"process-{uuid.uuid4()}"


def current_boot_id():
    """Linux boot id (shared by every process until reboot); elsewhere, this process only."""
    try:
        with open("/proc/sys/kernel/random/boot_id", encoding="ascii") as f:
            return "boot-" + f.read().strip()
    except OSError:
        return _PROCESS_BOOT_ID


class SosStore:
    def __init__(self, path=None, clock=time.time, mono=None, boot_id=None):
        """
        clock: wall clock (event times). mono: monotonic clock shared by this boot's
        processes; defaults to time.monotonic, or to `clock` when a test clock is given.
        """
        self.path    = path or Config.SOS_DB_PATH
        self.clock   = clock
        self.mono    = mono or (time.monotonic if clock is time.time else clock)
        self.boot_id = boot_id or current_boot_id()
        self._lock   = threading.Lock()
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        # isolation_level=None: we issue BEGIN IMMEDIATE ourselves
        self._db = sqlite3.connect(self.path, timeout=10, isolation_level=None, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS sos_events ("
            " seq                 INTEGER PRIMARY KEY AUTOINCREMENT,"
            " id                  TEXT NOT NULL UNIQUE,"
            " owner               TEXT NOT NULL,"
            " created_at          REAL NOT NULL,"
            " updated_at          REAL NOT NULL,"
            " source              TEXT NOT NULL,"
            " language            TEXT NOT NULL,"
            " status              TEXT NOT NULL,"
            " photo_available     INTEGER,"
            " delivery_kind       TEXT,"
            " telegram_message_id INTEGER,"
            " attempt_count       INTEGER NOT NULL DEFAULT 0,"
            " error_code          TEXT,"
            " safe_error_message  TEXT,"
            " speech_error        TEXT,"
            " photo_error         TEXT,"
            " idempotency_key     TEXT,"
            " claimed_by          TEXT,"
            " lease_until         REAL,"
            " transmit_started    INTEGER NOT NULL DEFAULT 0,"
            " latitude            REAL,"
            " longitude           REAL,"
            " location_accuracy_m REAL,"
            " location_at         REAL,"
            " UNIQUE (owner, idempotency_key))")
        self._db.execute("CREATE INDEX IF NOT EXISTS idx_sos_owner_seq ON sos_events(owner, seq)")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS sos_cooldown ("
            " owner            TEXT PRIMARY KEY,"
            " last_accepted_at REAL NOT NULL,"
            " event_id         TEXT NOT NULL,"
            " mono_at          REAL,"
            " boot_id          TEXT)")
        self._migrate()

    def _migrate(self):
        """Databases from earlier SOS versions: add columns, rename unknown / text."""
        with self._lock:
            cols = {r[1] for r in self._db.execute("PRAGMA table_info(sos_events)")}
            if "photo_error" not in cols:
                self._db.execute("ALTER TABLE sos_events ADD COLUMN photo_error TEXT")
            if "transmit_started" not in cols:
                self._db.execute("ALTER TABLE sos_events ADD COLUMN claimed_by TEXT")
                self._db.execute("ALTER TABLE sos_events ADD COLUMN lease_until REAL")
                self._db.execute("ALTER TABLE sos_events ADD COLUMN transmit_started INTEGER NOT NULL DEFAULT 0")
                # Before claims existed, "sending" was set right before the request: it may have gone out
                self._db.execute("UPDATE sos_events SET transmit_started = 1 WHERE status = ?", (SENDING,))
            if "latitude" not in cols:
                for col in ("latitude", "longitude", "location_accuracy_m", "location_at"):
                    self._db.execute(f"ALTER TABLE sos_events ADD COLUMN {col} REAL")
            cols = {r[1] for r in self._db.execute("PRAGMA table_info(sos_cooldown)")}
            if "mono_at" not in cols:
                self._db.execute("ALTER TABLE sos_cooldown ADD COLUMN mono_at REAL")
                self._db.execute("ALTER TABLE sos_cooldown ADD COLUMN boot_id TEXT")
            self._db.execute("UPDATE sos_events SET status = ? WHERE status = 'unknown'", (UNKNOWN,))
            self._db.execute("UPDATE sos_events SET delivery_kind = ? WHERE delivery_kind = 'text'", (TEXT_ONLY,))

    # ── Accept (atomic) ───────────────────────────────

    def accept(self, source, language, cooldown_s, owner=DEFAULT_OWNER, idempotency_key=None, location=None):
        """
        Returns (outcome, event, cooldown_remaining):
            ("accepted",  new event,      cooldown_s)
            ("duplicate", original event, remaining)   same idempotency key seen before
            ("cooldown",  None,           remaining)   no event is created
        location: {latitude, longitude, accuracy_m, age_s} (service.clean_location), stored
        with a new event only; a duplicate keeps the original event's location.
        """
        loc = location or {}
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                now = self.clock()
                remaining = self._remaining(owner, cooldown_s)
                if idempotency_key:
                    row = self._db.execute(
                        "SELECT * FROM sos_events WHERE owner = ? AND idempotency_key = ?",
                        (owner, idempotency_key)).fetchone()
                    if row:
                        self._db.execute("COMMIT")
                        return "duplicate", _event(row), remaining
                if remaining > 0:
                    self._db.execute("COMMIT")
                    return "cooldown", None, remaining
                event_id = str(uuid.uuid4())
                # The phone sends the fix's age, not its clock time: the phone and Pi clocks may differ
                location_at = now - loc["age_s"] if loc.get("age_s") is not None else None
                self._db.execute(
                    "INSERT INTO sos_events (id, owner, created_at, updated_at, source, language,"
                    " status, idempotency_key, latitude, longitude, location_accuracy_m, location_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (event_id, owner, now, now, source, language, PENDING, idempotency_key,
                     loc.get("latitude"), loc.get("longitude"), loc.get("accuracy_m"), location_at))
                self._db.execute(
                    "INSERT INTO sos_cooldown (owner, last_accepted_at, event_id, mono_at, boot_id)"
                    " VALUES (?, ?, ?, ?, ?) ON CONFLICT(owner) DO UPDATE SET"
                    " last_accepted_at = excluded.last_accepted_at, event_id = excluded.event_id,"
                    " mono_at = excluded.mono_at, boot_id = excluded.boot_id",
                    (owner, now, event_id, self.mono(), self.boot_id))
                row = self._db.execute("SELECT * FROM sos_events WHERE id = ?", (event_id,)).fetchone()
                self._db.execute("COMMIT")
                return "accepted", _event(row), float(cooldown_s)
            except BaseException:
                self._db.execute("ROLLBACK")
                raise

    def cooldown_remaining(self, cooldown_s, owner=DEFAULT_OWNER):
        with self._lock:
            return self._remaining(owner, cooldown_s)

    def _remaining(self, owner, cooldown_s):
        row = self._db.execute("SELECT last_accepted_at, mono_at, boot_id FROM sos_cooldown WHERE owner = ?",
                               (owner,)).fetchone()
        if row is None:
            return 0.0
        last_wall, mono_at, boot_id = row
        mono_now = self.mono()
        if boot_id == self.boot_id and mono_at is not None and mono_now >= mono_at:
            elapsed = mono_now - mono_at             # same boot: immune to system clock changes
        else:
            elapsed = self.clock() - last_wall       # after a reboot: wall clock only
        # min(): a wall clock that jumped backwards can't lock SOS out for longer than one cooldown
        return max(0.0, min(float(cooldown_s), cooldown_s - elapsed))

    # ── Delivery ownership ────────────────────────────

    def claim(self, event_id, worker, lease_s, max_age):
        """
        Atomically take a pending event for delivery. Returns ("claimed", event),
        ("expired", event) when it is too old to send as a current request, or
        (None, event-or-None) when another worker has it or it is already done.
        """
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                now = self.clock()
                row = self._db.execute("SELECT * FROM sos_events WHERE id = ?", (event_id,)).fetchone()
                if row is None or row["status"] != PENDING:
                    self._db.execute("COMMIT")
                    return None, (_event(row) if row else None)
                if now - row["created_at"] > max_age:
                    self._db.execute(
                        "UPDATE sos_events SET status = ?, error_code = 'expired', safe_error_message = ?,"
                        " updated_at = ? WHERE id = ?", (FAILED, SAFE_ERRORS["expired"], now, event_id))
                    outcome = "expired"
                else:
                    self._db.execute(
                        "UPDATE sos_events SET status = ?, claimed_by = ?, lease_until = ?,"
                        " transmit_started = 0, updated_at = ? WHERE id = ?",
                        (SENDING, worker, now + lease_s, now, event_id))
                    outcome = "claimed"
                row = self._db.execute("SELECT * FROM sos_events WHERE id = ?", (event_id,)).fetchone()
                self._db.execute("COMMIT")
                return outcome, _event(row)
            except BaseException:
                self._db.execute("ROLLBACK")
                raise

    def start_transmit(self, event_id, worker, lease_s):
        """Before each outbound request: mark "may have reached Telegram" and renew the lease.
        False if this worker no longer owns the event (then it must not send)."""
        with self._lock:
            now = self.clock()
            cur = self._db.execute(
                "UPDATE sos_events SET transmit_started = 1, lease_until = ?, updated_at = ?"
                " WHERE id = ? AND claimed_by = ? AND status = ?",
                (now + lease_s, now, event_id, worker, SENDING))
            return cur.rowcount == 1

    def finish(self, event_id, worker, **fields):
        """The owner records the outcome (it knows better than a recovery's guess). False if not the owner."""
        bad = set(fields) - _UPDATABLE
        if bad:
            raise ValueError(f"not updatable: {sorted(bad)}")
        if "error_code" in fields and "safe_error_message" not in fields:
            fields["safe_error_message"] = SAFE_ERRORS.get(fields["error_code"]) if fields["error_code"] else None
        fields["updated_at"] = self.clock()
        fields["lease_until"] = None
        cols = ", ".join(f"{k} = ?" for k in fields)
        with self._lock:
            cur = self._db.execute(f"UPDATE sos_events SET {cols} WHERE id = ? AND claimed_by = ?",
                                   (*fields.values(), event_id, worker))
            return cur.rowcount == 1

    # ── Event lifecycle ───────────────────────────────

    def get(self, event_id):
        with self._lock:
            row = self._db.execute("SELECT * FROM sos_events WHERE id = ?", (event_id,)).fetchone()
        return _event(row) if row else None

    def find_by_key(self, owner, idempotency_key):
        with self._lock:
            row = self._db.execute("SELECT * FROM sos_events WHERE owner = ? AND idempotency_key = ?",
                                   (owner, idempotency_key)).fetchone()
        return _event(row) if row else None

    def update(self, event_id, **fields):
        bad = set(fields) - _UPDATABLE
        if bad:
            raise ValueError(f"not updatable: {sorted(bad)}")
        if "error_code" in fields and "safe_error_message" not in fields:
            fields["safe_error_message"] = SAFE_ERRORS.get(fields["error_code"]) if fields["error_code"] else None
        fields["updated_at"] = self.clock()
        cols = ", ".join(f"{k} = ?" for k in fields)
        with self._lock:
            self._db.execute(f"UPDATE sos_events SET {cols} WHERE id = ?", (*fields.values(), event_id))

    def history(self, owner=DEFAULT_OWNER, limit=20, before_seq=None):
        """Newest first. Returns (events, next_cursor or None)."""
        limit = max(1, min(int(limit), 100))
        with self._lock:
            if before_seq is None:
                rows = self._db.execute(
                    "SELECT * FROM sos_events WHERE owner = ? ORDER BY seq DESC LIMIT ?",
                    (owner, limit + 1)).fetchall()
            else:
                rows = self._db.execute(
                    "SELECT * FROM sos_events WHERE owner = ? AND seq < ? ORDER BY seq DESC LIMIT ?",
                    (owner, int(before_seq), limit + 1)).fetchall()
        events = [_event(r) for r in rows[:limit]]
        return events, (events[-1]["seq"] if len(rows) > limit else None)

    def latest(self, owner=DEFAULT_OWNER):
        events, _ = self.history(owner, limit=1)
        return events[0] if events else None

    def reconcile(self, resume_max_age):
        """
        Recovery (startup and periodic sweeps). Returns the ids of pending events
        that are safe to deliver now; the worker still has to claim() each one.

        - "sending" with a live lease: another worker is on it → untouched.
        - "sending", lease expired, a request may have gone out → "delivery_unknown", never resent.
        - "sending", lease expired, no request yet (e.g. died during the photo) → back to "pending".
        - "pending" and recent → deliver. Older → "failed" (a late alert would mislead the caregiver).
        """
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                now = self.clock()
                expired = "status = ? AND (lease_until IS NULL OR lease_until < ?)"
                self._db.execute(
                    f"UPDATE sos_events SET status = ?, error_code = 'interrupted_sending',"
                    f" safe_error_message = ?, lease_until = NULL, updated_at = ?"
                    f" WHERE {expired} AND transmit_started = 1",
                    (UNKNOWN, SAFE_ERRORS["interrupted_sending"], now, SENDING, now))
                self._db.execute(
                    f"UPDATE sos_events SET status = ?, claimed_by = NULL, lease_until = NULL, updated_at = ?"
                    f" WHERE {expired} AND transmit_started = 0", (PENDING, now, SENDING, now))
                self._db.execute(
                    "UPDATE sos_events SET status = ?, error_code = 'interrupted', safe_error_message = ?,"
                    " updated_at = ? WHERE status = ? AND created_at < ?",
                    (FAILED, SAFE_ERRORS["interrupted"], now, PENDING, now - resume_max_age))
                rows = self._db.execute("SELECT id FROM sos_events WHERE status = ? ORDER BY seq",
                                        (PENDING,)).fetchall()
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
        return [r[0] for r in rows]

    def close(self):
        with self._lock:
            self._db.close()


def _event(row):
    event = {k: row[k] for k in _FIELDS}
    if event["photo_available"] is not None:
        event["photo_available"] = bool(event["photo_available"])
    event["transmit_started"] = bool(event["transmit_started"])
    return event
