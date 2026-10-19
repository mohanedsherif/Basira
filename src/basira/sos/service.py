"""
sos/service.py — The one SOS service every trigger goes through.

    voice ("Basira, help")  ─┐
    Omi button long press   ─┤
    GPIO button long press  ─┼─► SosService.trigger(source, language, request_id)
    mobile app SOS button   ─┘        │  (fast, never blocks the caller)
                                      ├─ atomic accept + cooldown + idempotency (store.py)
                                      ├─ "Sending help." (voice engine queue)
                                      └─ queue the event ──► worker thread:
                                             claim (atomic, leased) → photo (capture.py)
                                             → Telegram (telegram.py) → persist outcome
                                             → speak the result

The worker thread is owned by the app lifecycle (start / stop in app.py).

Exclusive delivery: a worker must claim() an event (pending → sending, one
SQLite write) before touching it, so two workers — threads or Basira processes
sharing the database — never both send it. Before every outbound request the
owner renews its lease and marks "a request may have left" (start_transmit);
recovery (store.reconcile, at start and every RECOVERY_INTERVAL s) only acts
on events whose lease has expired, so it can't take over a delivery in progress.

This prevents duplicates made by Basira itself. It is not exactly-once delivery:
a request whose answer was lost is "delivery_unknown" and is never resent.
"""

import math
import os
import queue
import socket
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

from ..config import Config
from . import store as S
from .messages import COOLDOWN_SPOKEN, COOLDOWN_TEXT, SAFE_ERRORS, SPOKEN, caregiver_message, languages
from .telegram import Delivery, TelegramClient, validate_credentials

SOURCES   = ("voice", "omi_button", "gpio_button", "mobile_app")
LANGUAGES = ("en", "ar", "both")
NOTICE_INTERVAL = 10   # seconds between spoken "wait" / "not set up" notices
# Delivery lease: longer than the longest gap between two renewals (photo capture,
# or one Telegram request 5 + 20 s plus a flood-control wait of at most 30 s).
LEASE_S = 90
RECOVERY_INTERVAL = 30  # seconds between recovery sweeps while the worker is idle
MAX_LOCATION_AGE = 3600 # seconds; an older phone fix is not sent as the wearer's location


def clean_location(raw):
    """
    The phone's GPS fix as {latitude, longitude, accuracy_m, age_s}, or None.
    A missing or malformed location never blocks an SOS: it is dropped and the
    alert says the location is unavailable.
    """
    if not isinstance(raw, dict):
        return None

    def number(key, low, high):
        value = raw.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        value = float(value)
        return value if math.isfinite(value) and low <= value <= high else None

    lat, lon = number("latitude", -90, 90), number("longitude", -180, 180)
    age = number("age_seconds", 0, MAX_LOCATION_AGE)
    if lat is None or lon is None or (raw.get("age_seconds") is not None and age is None):
        return None
    return {"latitude": lat, "longitude": lon, "accuracy_m": number("accuracy_m", 0, 100_000), "age_s": age}


@dataclass
class SosResult:
    outcome: str                          # accepted | duplicate | cooldown | unavailable
    event: dict = None                    # public event, when there is one
    cooldown_remaining: int = 0
    error_code: str = None                # cooldown_active | sos_disabled | sos_unconfigured | ...
    extra: dict = field(default_factory=dict)

    @property
    def accepted(self):
        return self.outcome in ("accepted", "duplicate")

    @property
    def event_id(self):
        return self.event["id"] if self.event else None

    @property
    def status(self):
        return self.event["status"] if self.event else None

    def to_dict(self):
        return {
            "outcome":            self.outcome,
            "accepted":           self.accepted,
            "event_id":           self.event_id,
            "status":             self.status,
            "delivery_kind":      self.event["delivery_kind"] if self.event else None,
            "cooldown_remaining": self.cooldown_remaining,
            "error_code":         self.error_code,
            "cooldown_remaining_seconds": self.cooldown_remaining,
            "message":            SAFE_ERRORS.get(self.error_code) if self.error_code != "cooldown_active" else
                                  COOLDOWN_TEXT.format(seconds=self.cooldown_remaining),
            "event":              self.event,
        }


def public_event(event):
    """What the mobile app may see: no owner, idempotency key or internal sequence."""
    if not event:
        return None
    return {
        "id":                  event["id"],
        "created_at":          _iso(event["created_at"]),
        "updated_at":          _iso(event["updated_at"]),
        "source":              event["source"],
        "language":            event["language"],
        "status":              event["status"],
        "photo_available":     event["photo_available"],
        "delivery_kind":       event["delivery_kind"],
        "telegram_message_id": event["telegram_message_id"],
        "attempt_count":       event["attempt_count"],
        "error_code":          event["error_code"],
        "safe_error_message":  event["safe_error_message"],
        "photo_error":         event.get("photo_error"),
        "location_available":  event.get("latitude") is not None,
    }


def _iso(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")


class SosService:
    def __init__(self, store=None, telegram=None, capture=None, voice=None, enabled=None,
                 cooldown_s=None, clock=time.monotonic):
        self.enabled    = Config.SOS_ENABLED if enabled is None else enabled
        # The cooldown can be made longer, never shorter than Config.SOS_MIN_COOLDOWN
        self.cooldown_s = max(Config.SOS_MIN_COOLDOWN,
                              Config.SOS_COOLDOWN_SECONDS if cooldown_s is None else cooldown_s)
        self.store      = store or S.SosStore()
        self.capture    = capture
        self.voice      = voice
        self.clock      = clock
        self._stop      = threading.Event()
        self.problems   = []
        if telegram is None and self.enabled:
            token   = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
            chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
            self.problems = validate_credentials(token, chat_id)
            if not self.problems:
                telegram = TelegramClient(token, chat_id, stop_event=self._stop)
        self.telegram   = telegram
        self._jobs      = queue.Queue()
        self._thread    = None
        self._thread_lock = threading.Lock()
        self._last_notice = -math.inf
        self._listeners = []          # called on every trigger, e.g. to stop text reading / OCR
        self.worker_id  = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"

    # ── Lifecycle ─────────────────────────────────────

    @property
    def configured(self):
        return self.telegram is not None

    @property
    def unavailable_reason(self):
        if not self.enabled:
            return "sos_disabled"
        if not self.configured:
            return "sos_unconfigured"
        return None

    def start(self):
        with self._thread_lock:                  # one worker per service, however often start() runs
            if self._thread:
                return
            self._stop.clear()
            self._recover()
            self._thread = threading.Thread(target=self._run, daemon=True, name="sos-worker")
            self._thread.start()
        reason = self.unavailable_reason
        if reason:
            detail = "; ".join(self.problems) if self.problems else "BASIRA_SOS_ENABLED=false"
            print(f"[SOS] Unavailable ({reason}): {detail}")
        else:
            print(f"[SOS] Ready — Telegram chat configured, cooldown {self.cooldown_s}s")

    def stop(self, timeout=5):
        """Finish the delivery in progress (bounded); queued events stay pending for reconcile."""
        self._stop.set()
        self._jobs.put(None)
        with self._thread_lock:
            if self._thread:
                self._thread.join(timeout)
                self._thread = None

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    def _recover(self):
        """Queue pending events that are safe to send (from a restart or a worker that died)."""
        for event_id in self.store.reconcile(Config.SOS_RESUME_MAX_AGE):
            if self.unavailable_reason:
                self.store.update(event_id, status=S.FAILED, error_code=self.unavailable_reason)
                continue
            print(f"[SOS] Recovering undelivered event {event_id}")
            self._jobs.put(event_id)

    def wait_idle(self, timeout=10):
        """Block until every queued delivery has finished (tests / shutdown)."""
        end = time.monotonic() + timeout
        while self._jobs.unfinished_tasks and time.monotonic() < end:
            time.sleep(0.01)
        return self._jobs.unfinished_tasks == 0

    # ── Trigger ───────────────────────────────────────

    def add_trigger_listener(self, callback):
        """callback(source) runs at the start of every trigger, before the cooldown check.
        It must return quickly (e.g. set a cancel flag); its errors never affect the SOS."""
        self._listeners.append(callback)

    def _notify_listeners(self, source):
        for callback in list(self._listeners):
            try:
                callback(source)
            except Exception as e:
                print(f"[SOS] Trigger listener failed: {type(e).__name__}")

    def trigger(self, source, language=None, request_id=None, owner=S.DEFAULT_OWNER, location=None):
        """Accept or reject one SOS. Returns quickly; delivery continues on the worker.
        location: the phone's GPS fix (mobile app only); see clean_location()."""
        if source not in SOURCES:
            raise ValueError(f"unknown SOS source {source!r}")
        self._notify_listeners(source)       # stop reading aloud / OCR first: the wearer asked for help
        language = language if language in LANGUAGES else Config.LANGUAGE
        language = language if language in LANGUAGES else "en"
        cleaned = clean_location(location)
        if location is not None and cleaned is None:
            print(f"[SOS] Ignoring an invalid location from {source}")

        reason = self.unavailable_reason
        if reason:
            print(f"[SOS] Trigger from {source} rejected: {reason}")
            if source != "mobile_app":
                self._notice("unavailable", language)
            return SosResult("unavailable", error_code=reason)

        try:
            outcome, event, remaining = self.store.accept(
                source, language, self.cooldown_s, owner=owner, idempotency_key=request_id, location=cleaned)
        except Exception as e:
            print(f"[SOS] Could not record the event ({type(e).__name__}) — SOS not sent")
            self._say("failed", language)
            return SosResult("unavailable", error_code="internal_error")

        remaining = math.ceil(remaining)
        if outcome == "cooldown":
            print(f"[SOS] Trigger from {source} ignored: cooldown, {remaining}s left")
            if source != "mobile_app":
                self._notice("cooldown", language, remaining)
            return SosResult("cooldown", cooldown_remaining=remaining, error_code="cooldown_active")
        if outcome == "duplicate":
            return SosResult("duplicate", public_event(event), remaining)

        print(f"[SOS] Accepted event {event['id']} from {source} ({language}"
              f"{', with location' if cleaned else ''})")
        speech_error = self._say("ack", language)
        if speech_error:
            self.store.update(event["id"], speech_error=speech_error)
        self._jobs.put(event["id"])
        return SosResult("accepted", public_event(self.store.get(event["id"])), remaining)

    def status(self, owner=S.DEFAULT_OWNER):
        remaining = math.ceil(self.store.cooldown_remaining(self.cooldown_s, owner)) if self.enabled else 0
        last = self.store.latest(owner)
        return {
            "enabled":            self.enabled,
            "configured":         self.configured,
            "available":          self.unavailable_reason is None,
            "unavailable_reason": self.unavailable_reason,
            "message":            SAFE_ERRORS.get(self.unavailable_reason),
            "cooldown_active":    remaining > 0,
            "cooldown_remaining": remaining,
            "cooldown_seconds":   self.cooldown_s,
            # The latest alert did not (certainly) reach Telegram. "configured" only
            # means the settings are valid, never that Telegram is reachable.
            "delivery_failing":   bool(last and last["status"] in (S.FAILED, S.UNKNOWN)),
            "last_event":         public_event(last),
        }

    def event(self, event_id, owner=S.DEFAULT_OWNER):
        """One event of this owner, or None (another owner's event looks the same as none)."""
        event = self.store.get(event_id)
        return public_event(event) if event and event["owner"] == owner else None

    def event_for_key(self, idempotency_key, owner=S.DEFAULT_OWNER):
        """The event a mobile request key created, or None if that request never arrived."""
        return public_event(self.store.find_by_key(owner, idempotency_key))

    def history(self, owner=S.DEFAULT_OWNER, limit=20, before=None):
        events, cursor = self.store.history(owner, limit, before)
        return {"events": [public_event(e) for e in events], "next_cursor": cursor}

    # ── Worker ────────────────────────────────────────

    def _run(self):
        while True:
            try:
                event_id = self._jobs.get(timeout=RECOVERY_INTERVAL)
            except queue.Empty:
                if not self._stop.is_set():
                    try:
                        self._recover()          # e.g. another Basira process died mid-delivery
                    except Exception as e:
                        print(f"[SOS] Recovery sweep failed: {type(e).__name__}")
                continue
            try:
                if event_id is None:
                    return
                if self._stop.is_set():
                    continue          # shutting down: stays "pending", reconciled on the next start
                self._deliver(event_id)
            except Exception as e:
                print(f"[SOS] Delivery error for {event_id}: {type(e).__name__}")
            finally:
                self._jobs.task_done()

    def _deliver(self, event_id):
        claim, event = self.store.claim(event_id, self.worker_id, LEASE_S, Config.SOS_RESUME_MAX_AGE)
        if claim == "expired":
            # Never deliver an old request as if it were current
            print(f"[SOS] Event {event_id} expired before it could be sent")
            self._say("failed", event["language"])
            return
        if claim != "claimed":
            return                    # done already, or another worker owns it
        photo, photo_error = None, None
        try:
            photo = self.capture.capture() if self.capture else None
            photo_error = None if photo else (getattr(self.capture, "last_error", None) or "no_camera")
        except Exception as e:
            print(f"[SOS] Photo capture failed: {type(e).__name__}")
            photo_error = "camera_error"
        if not photo:
            print(f"[SOS] No current photo ({photo_error}) — sending the alert as text")
        text = caregiver_message(event, bool(photo))

        self.store.update(event_id, photo_available=bool(photo), photo_error=photo_error)

        def before_send():
            # Persisted before every request: a crash after this is never blindly resent
            return self.store.start_transmit(event_id, self.worker_id, LEASE_S)

        try:
            delivery = self.telegram.deliver(text, photo, before_send=before_send)
        except Exception as e:
            print(f"[SOS] Telegram client error: {type(e).__name__}")
            delivery = Delivery(S.UNKNOWN, error_code="internal_error")
        finally:
            photo = None          # drop the image buffer; nothing is kept on disk

        if delivery.status == "aborted":
            print(f"[SOS] Event {event_id}: lease lost to recovery — not sending")
            return
        owned = self.store.finish(event_id, self.worker_id, status=delivery.status,
                                  delivery_kind=delivery.delivery_kind, telegram_message_id=delivery.message_id,
                                  attempt_count=delivery.attempts, error_code=delivery.error_code)
        if not owned:
            print(f"[SOS] Event {event_id}: outcome not recorded (no longer owned)")
        detail = delivery.delivery_kind or delivery.error_code
        print(f"[SOS] Event {event_id}: {delivery.status} ({detail}, {delivery.attempts} attempt(s))")
        speech_error = self._say(delivery.status, event["language"])
        if speech_error:
            self.store.update(event_id, speech_error=speech_error)

    # ── Speech ────────────────────────────────────────

    def _say(self, key, language, texts=None):
        """
        Speak an SOS phrase; returns a safe error code instead of raising.
        say_lang only queues the phrase, so a stalled TTS engine can't hold up delivery.
        "danger" priority: SOS feedback goes before descriptions and assistant answers
        and queues alongside immediate danger warnings without dropping them.
        """
        if self.voice is None:
            return "no_voice"
        fixed = SPOKEN[key]
        texts = texts or fixed
        try:
            for lang in languages(language):
                # Pre-warmed fixed phrase as the offline fallback; never dropped as stale
                self.voice.say_lang(texts[lang], lang, "danger", fallback=fixed[lang], keep=True)
            return None
        except Exception as e:
            print(f"[SOS] Could not speak '{key}': {type(e).__name__}")
            return "speech_failed"

    def _notice(self, key, language, remaining=None):
        """Cooldown / unavailable feedback, at most once per NOTICE_INTERVAL."""
        now = self.clock()
        if now - self._last_notice >= NOTICE_INTERVAL:
            self._last_notice = now
            texts = None
            if key == "cooldown":
                texts = {lang: text.format(seconds=remaining) for lang, text in COOLDOWN_SPOKEN.items()}
            self._say(key, language, texts)
