"""SOS service: cooldown, idempotency, persistence, delivery outcomes, photo capture, restart."""

import threading

import numpy as np
import pytest
import requests

from basira.sos.capture import FramePhotoCapture
from basira.sos.messages import COOLDOWN_SPOKEN, SPOKEN
from basira.sos.service import SosService
from basira.sos.store import SosStore
from basira.sos.telegram import TelegramClient
from sos_fakes import (
    CHAT,
    TOKEN,
    FakeClock,
    FakeFrameSource,
    FakeSession,
    FakeVoice,
    connect_failure,
    error,
    ok,
)


@pytest.fixture
def env(tmp_path):
    clock = FakeClock()
    store = SosStore(str(tmp_path / "sos.db"), clock=clock)
    yield tmp_path, clock, store
    store.close()


def make(env, *script, voice=None, photo=True, stale=False, **kw):
    tmp_path, clock, store = env
    session = FakeSession(*script)
    tg = TelegramClient(TOKEN, CHAT, session=session, sleep=lambda s: clock.advance(s))
    source = FakeFrameSource(clock, age=10.0 if stale else 0.0)
    if not photo:
        source.frame = None                                        # camera down
    capture = FramePhotoCapture(source, timeout=0.2, clock=clock, sleep=lambda s: clock.advance(s))
    svc = SosService(store=store, telegram=tg, capture=capture, clock=clock,
                     voice=voice if voice is not None else FakeVoice(), enabled=True, **kw)
    svc.start()
    return svc, session


def run(svc):
    assert svc.wait_idle(10)
    svc.stop()


# ── Accept / cooldown / idempotency ───────────────────


def test_first_trigger_accepted_and_acknowledged(env):
    svc, _ = make(env)
    r = svc.trigger("voice", "en")
    assert r.outcome == "accepted" and r.accepted and r.event_id
    assert r.cooldown_remaining == 60
    assert svc.voice.said[0] == ("en", "Sending help.")
    run(svc)


def test_cross_source_triggers_within_cooldown_are_rejected(env):
    svc, _ = make(env)
    first = svc.trigger("voice", "en")
    env[1].advance(10)
    for source in ("omi_button", "gpio_button", "mobile_app", "voice"):
        r = svc.trigger(source, "ar")
        assert r.outcome == "cooldown" and not r.accepted and r.event_id is None
        assert r.error_code == "cooldown_active" and r.cooldown_remaining == 50
    run(svc)
    events, _ = svc.store.history()
    assert [e["id"] for e in events] == [first.event_id]           # no extra history rows


def test_cooldown_feedback_is_brief_and_localised(env):
    svc, _ = make(env)
    svc.trigger("voice", "ar")
    run(svc)
    svc.voice.said.clear()
    svc.trigger("gpio_button", "ar")
    svc.trigger("gpio_button", "ar")                               # not repeated right away
    assert svc.voice.said == [("ar", COOLDOWN_SPOKEN["ar"].format(seconds=60))]
    svc.trigger("mobile_app", "ar")                                # the app shows it instead
    assert len(svc.voice.said) == 1


def test_trigger_at_expiry_is_accepted(env):
    svc, _ = make(env)
    svc.trigger("voice", "en")
    env[1].advance(59.9)
    assert svc.trigger("voice", "en").outcome == "cooldown"
    env[1].advance(0.1)                                            # exactly 60 s
    assert svc.trigger("mobile_app", "en").outcome == "accepted"
    run(svc)


def test_cooldown_cannot_be_configured_below_60(env):
    svc, _ = make(env, cooldown_s=5)
    assert svc.cooldown_s == 60
    run(svc)
    from basira.config import Config
    assert Config.SOS_COOLDOWN_SECONDS >= 60 and Config.SOS_LONG_PRESS_MS == 2000


def test_cooldown_survives_restart(env):
    tmp_path, clock, store = env
    svc, _ = make(env)
    svc.trigger("voice", "en")
    run(svc)
    store.close()
    clock.advance(30)
    reopened = SosStore(str(tmp_path / "sos.db"), clock=clock)
    svc2 = SosService(store=reopened, telegram=object(), voice=FakeVoice(), enabled=True)
    r = svc2.trigger("mobile_app", "en")
    assert r.outcome == "cooldown" and r.cooldown_remaining == 30
    reopened.close()


def test_concurrent_triggers_accept_exactly_one(env):
    tmp_path, clock, _ = env
    # separate connections to one database file, like separate worker processes
    stores = [SosStore(str(tmp_path / "sos.db"), clock=clock) for _ in range(8)]
    services = [SosService(store=s, telegram=object(), voice=FakeVoice(), enabled=True) for s in stores]
    barrier, results = threading.Barrier(len(services)), []

    def go(svc, i):
        barrier.wait()
        results.append(svc.trigger(("voice", "omi_button", "gpio_button", "mobile_app")[i % 4], "en"))

    threads = [threading.Thread(target=go, args=(s, i)) for i, s in enumerate(services)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(r.outcome for r in results) == ["accepted"] + ["cooldown"] * 7
    assert len(stores[0].history()[0]) == 1
    for s in stores:
        s.close()


def test_idempotency_key_returns_original_event(env):
    svc, session = make(env)
    first = svc.trigger("mobile_app", "en", request_id="tap-0001-abc")
    env[1].advance(5)
    again = svc.trigger("mobile_app", "en", request_id="tap-0001-abc")
    assert again.outcome == "duplicate" and again.accepted and again.event_id == first.event_id
    assert again.cooldown_remaining == 55
    run(svc)
    after = svc.trigger("mobile_app", "en", request_id="tap-0001-abc")   # after delivery, too
    assert after.event_id == first.event_id and after.status == "sent"
    assert len(session.calls) == 1 and len(svc.store.history()[0]) == 1
    assert svc.voice.said.count(("en", "Sending help.")) == 1


def test_duplicate_voice_recognition_creates_one_event(env):
    svc, session = make(env)
    for _ in range(3):                                             # same final result delivered 3 times
        svc.trigger("voice", "en")
    run(svc)
    assert len(svc.store.history()[0]) == 1 and len(session.calls) == 1


# ── Delivery ──────────────────────────────────────────


def test_photo_and_timestamp_are_sent(env):
    svc, session = make(env, ok(777))
    r = svc.trigger("voice", "en")
    run(svc)
    call = session.calls[0]
    assert call["method"] == "sendPhoto" and call["data"]["chat_id"] == CHAT
    caption = call["data"]["caption"]
    assert caption.startswith("🚨 BASIRA SOS\n\nThe user requested help. Please check on them.")
    assert "Requested at: 2027-01-15 08:00:00 UTC" in caption
    assert "Source: Voice command" in caption and f"Event ID: {r.event_id}" in caption
    # The Pi has no GPS: the caregiver is told plainly that no location came with this one
    assert "Location: not sent (only help requests from the phone app include a location)." in caption
    name, jpeg, mime = call["files"]["photo"]
    assert mime == "image/jpeg" and jpeg[:2] == b"\xff\xd8"
    assert call["timeout"] == (5, 20)
    ev = svc.store.get(r.event_id)
    assert (ev["status"], ev["delivery_kind"], ev["photo_available"], ev["telegram_message_id"]) == \
        ("sent", "photo", True, 777)
    assert svc.voice.said[-1] == ("en", "Help request sent.")


def test_arabic_event_gets_arabic_caption_and_speech(env):
    svc, session = make(env)
    svc.trigger("voice", "ar")
    run(svc)
    caption = session.calls[0]["data"]["caption"]
    assert "طلب المستخدم المساعدة." in caption and "وقت الطلب:" in caption and "المصدر: أمر صوتي" in caption and "UTC" in caption
    assert "BASIRA SOS" not in caption
    assert svc.voice.said == [("ar", "جاري إرسال طلب المساعدة."), ("ar", "تم إرسال طلب المساعدة.")]


def test_both_languages(env):
    svc, session = make(env)
    svc.trigger("gpio_button", "both")
    run(svc)
    caption = session.calls[0]["data"]["caption"]
    assert "BASIRA SOS" in caption and "استغاثة من بصيرة" in caption
    assert [lang for lang, _ in svc.voice.said[:2]] == ["en", "ar"]


def test_camera_failure_sends_text_only(env):
    svc, session = make(env, ok(9), photo=False)
    r = svc.trigger("omi_button", "en")
    run(svc)
    call = session.calls[0]
    assert call["method"] == "sendMessage" and call["files"] is None
    assert "Photo unavailable" in call["data"]["text"] and "Source: Omi button" in call["data"]["text"]
    ev = svc.store.get(r.event_id)
    assert (ev["status"], ev["delivery_kind"], ev["photo_available"]) == ("sent", "text_only", False)


def test_stale_frame_is_never_sent_as_current(env):
    svc, session = make(env, stale=True)
    svc.trigger("voice", "en")
    run(svc)
    assert session.calls[0]["method"] == "sendMessage"


def test_rejected_photo_falls_back_to_text(env):
    svc, session = make(env, error(400, "Bad Request: PHOTO_INVALID_DIMENSIONS"), ok(5))
    r = svc.trigger("voice", "en")
    run(svc)
    assert [c["method"] for c in session.calls] == ["sendPhoto", "sendMessage"]
    ev = svc.store.get(r.event_id)
    assert (ev["status"], ev["delivery_kind"], ev["attempt_count"]) == ("sent", "text_only", 2)


@pytest.mark.parametrize("answer, code", [
    (error(401, "Unauthorized"), "invalid_credentials"),
    (error(400, "Bad Request: chat not found"), "chat_not_found"),
    (error(403, "Forbidden: bot was blocked by the user"), "chat_forbidden"),
])
def test_definite_failures_are_reported(env, answer, code):
    svc, session = make(env, answer)
    r = svc.trigger("voice", "en")
    run(svc)
    ev = svc.store.get(r.event_id)
    assert (ev["status"], ev["error_code"]) == ("failed", code)
    assert ev["safe_error_message"] and TOKEN not in ev["safe_error_message"]
    assert len(session.calls) == 1
    assert svc.voice.said[-1] == ("en", SPOKEN["failed"]["en"])


def test_rate_limit_honours_retry_after(env):
    svc, session = make(env, error(429, "Too Many Requests: retry after 7", retry_after=7), ok(8))
    start = env[1]()
    r = svc.trigger("voice", "en")
    run(svc)
    assert len(session.calls) == 2 and env[1]() - start >= 7
    assert svc.store.get(r.event_id)["status"] == "sent"


def test_rate_limit_retries_are_bounded(env):
    svc, session = make(env, *[error(429, "Too Many Requests", retry_after=1)] * 5)
    r = svc.trigger("voice", "en")
    run(svc)
    ev = svc.store.get(r.event_id)
    assert len(session.calls) == 3 and (ev["status"], ev["error_code"]) == ("failed", "rate_limited")


def test_network_down_before_sending_is_retried_then_fails(env):
    svc, session = make(env, connect_failure(), connect_failure(), connect_failure())
    r = svc.trigger("voice", "en")
    run(svc)
    ev = svc.store.get(r.event_id)
    assert len(session.calls) == 3 and (ev["status"], ev["error_code"]) == ("failed", "network_error")


def test_network_recovers_on_retry(env):
    svc, session = make(env, requests.ConnectTimeout("connect timeout"), ok(3))
    r = svc.trigger("voice", "en")
    run(svc)
    assert len(session.calls) == 2 and svc.store.get(r.event_id)["status"] == "sent"


@pytest.mark.parametrize("answer, code", [
    (requests.ReadTimeout("read timed out"), "timeout"),
    (requests.ConnectionError("Connection aborted: RemoteDisconnected"), "connection_lost"),
    (error(502, "Bad Gateway"), "provider_error"),
    (__import__("sos_fakes").FakeResponse(200, None), "invalid_response"),
])
def test_ambiguous_outcomes_are_unknown_and_not_retried(env, answer, code):
    svc, session = make(env, answer)
    r = svc.trigger("voice", "en")
    run(svc)
    ev = svc.store.get(r.event_id)
    assert (ev["status"], ev["error_code"]) == ("delivery_unknown", code)
    assert len(session.calls) == 1                                  # no blind resend, no text fallback
    assert svc.voice.said[-1] == ("en", SPOKEN["delivery_unknown"]["en"])


def test_speech_failure_does_not_prevent_delivery(env):
    svc, session = make(env, voice=FakeVoice(fail=True))
    r = svc.trigger("voice", "en")
    assert r.outcome == "accepted"
    run(svc)
    ev = svc.store.get(r.event_id)
    assert ev["status"] == "sent" and ev["speech_error"] == "speech_failed" and len(session.calls) == 1


def test_no_voice_engine_still_delivers(env):
    tmp_path, clock, store = env
    session = FakeSession()
    svc = SosService(store=store, telegram=TelegramClient(TOKEN, CHAT, session=session), enabled=True)
    svc.start()
    r = svc.trigger("mobile_app", "en")
    run(svc)
    assert store.get(r.event_id)["status"] == "sent"


def test_no_temporary_files_and_logs_never_contain_token(env, capsys):
    tmp_path = env[0]
    svc, _ = make(env, connect_failure(), requests.ReadTimeout(f"https://api.telegram.org/bot{TOKEN}/x"))
    svc.trigger("voice", "en")
    run(svc)
    assert sorted(p.name for p in tmp_path.iterdir() if not p.name.startswith("sos.db")) == []
    out = capsys.readouterr()
    assert TOKEN not in out.out + out.err and "api.telegram.org" not in out.out + out.err
    assert TOKEN not in repr(svc.telegram)


# ── Configuration ─────────────────────────────────────


def test_missing_credentials_are_unavailable_not_a_crash(env, monkeypatch, capsys):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "not a chat")
    voice = FakeVoice()
    svc = SosService(store=env[2], voice=voice, enabled=True)
    svc.start()
    r = svc.trigger("voice", "ar")
    svc.stop()
    assert r.outcome == "unavailable" and r.error_code == "sos_unconfigured"
    assert voice.said == [("ar", SPOKEN["unavailable"]["ar"])]
    st = svc.status()
    assert st["available"] is False and st["configured"] is False and st["unavailable_reason"] == "sos_unconfigured"
    assert "TELEGRAM_BOT_TOKEN is not set" in capsys.readouterr().out
    assert env[2].history()[0] == []


def test_valid_env_credentials_configure_telegram(env, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", CHAT)
    svc = SosService(store=env[2], enabled=True)
    assert svc.configured and svc.status()["available"]


def test_disabled_service(env):
    svc = SosService(store=env[2], telegram=object(), voice=FakeVoice(), enabled=False)
    r = svc.trigger("mobile_app", "en")
    assert r.outcome == "unavailable" and r.error_code == "sos_disabled"


def test_unknown_source_is_rejected(env):
    svc = SosService(store=env[2], telegram=object(), enabled=True)
    with pytest.raises(ValueError):
        svc.trigger("pager", "en")


# ── Persistence and restart ───────────────────────────


def test_state_transitions_and_history_order(env):
    tmp_path, clock, store = env
    seen = []

    class Recording(TelegramClient):
        def deliver(self, text, photo_jpeg=None, **kw):
            seen.append(store.get(event_id)["status"])             # persisted before the request
            return super().deliver(text, photo_jpeg, **kw)

    svc = SosService(store=store, telegram=Recording(TOKEN, CHAT, session=FakeSession()), enabled=True)
    svc.start()
    first = svc.trigger("voice", "en")
    event_id = first.event_id
    assert first.status == "pending"
    run(svc)
    assert seen == ["sending"] and store.get(event_id)["status"] == "sent"

    ids = [event_id]
    for _ in range(4):
        clock.advance(61)
        svc2 = SosService(store=store, telegram=TelegramClient(TOKEN, CHAT, session=FakeSession()), enabled=True)
        svc2.start()
        event_id = svc2.trigger("mobile_app", "en").event_id
        ids.append(event_id)
        run(svc2)
    page1 = svc2.history(limit=2)
    page2 = svc2.history(limit=2, before=page1["next_cursor"])
    page3 = svc2.history(limit=2, before=page2["next_cursor"])
    got = [e["id"] for e in page1["events"] + page2["events"] + page3["events"]]
    assert got == list(reversed(ids)) and page3["next_cursor"] is None
    assert page1["events"][0]["created_at"].endswith("Z")


def test_restart_reconciles_without_blind_resend(env):
    tmp_path, clock, store = env
    _, sending, _ = store.accept("voice", "en", 60)
    store.claim(sending["id"], "dead-worker", 90, 120)          # a worker that crashed mid-request
    store.start_transmit(sending["id"], "dead-worker", 90)
    clock.advance(61)
    _, old_pending, _ = store.accept("gpio_button", "en", 60)
    clock.advance(200)                                             # now older than SOS_RESUME_MAX_AGE
    _, fresh_pending, _ = store.accept("mobile_app", "en", 60)
    clock.advance(1)

    session = FakeSession()
    svc = SosService(store=store, telegram=TelegramClient(TOKEN, CHAT, session=session), enabled=True)
    svc.start()
    run(svc)
    assert store.get(sending["id"])["status"] == "delivery_unknown"
    assert store.get(sending["id"])["error_code"] == "interrupted_sending"
    assert store.get(old_pending["id"])["status"] == "failed"
    assert store.get(fresh_pending["id"])["status"] == "sent"      # never reached Telegram: safe to send
    assert len(session.calls) == 1


def test_capture_waits_for_fresh_frame(env):
    clock = env[1]
    source = FakeFrameSource(clock, age=5.0)

    def sleep(s):
        clock.advance(s)
        source.age = 0.0                                           # a new frame arrives
    jpeg = FramePhotoCapture(source, timeout=1, clock=clock, sleep=sleep).capture()
    assert jpeg[:2] == b"\xff\xd8"


def test_capture_downscales_big_frames(env):
    import cv2
    source = FakeFrameSource(env[1], frame=np.zeros((3000, 4000, 3), np.uint8))
    jpeg = FramePhotoCapture(source, max_side=1280, clock=env[1]).capture()
    img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    assert max(img.shape[:2]) == 1280


def test_capture_times_out(env):
    clock = env[1]
    source = FakeFrameSource(clock, age=99)
    assert FramePhotoCapture(source, timeout=0.5, clock=clock, sleep=lambda s: clock.advance(s)).capture() is None


# ── Hardening: clock policy, ordering, failures, expiry, shutdown ──


def test_request_at_59_999_seconds_is_rejected(env):
    svc, _ = make(env)
    svc.trigger("voice", "en")
    env[1].advance(59.999)
    r = svc.trigger("omi_button", "en")
    assert r.outcome == "cooldown" and r.cooldown_remaining == 1
    run(svc)


def _two_processes(tmp_path, boot_a="boot-1", boot_b="boot-1"):
    """Two Basira processes: own connections and services, one database, one system monotonic clock."""
    wall, mono = FakeClock(1_800_000_000.0), FakeClock(5_000.0)
    stores = [SosStore(str(tmp_path / "shared.db"), clock=wall, mono=mono, boot_id=b) for b in (boot_a, boot_b)]
    services = [SosService(store=st, telegram=object(), voice=FakeVoice(), enabled=True, clock=mono)
                for st in stores]
    return wall, mono, stores, services


@pytest.mark.parametrize("jump", [3600, -3600])
def test_wall_clock_change_does_not_affect_cooldown_across_processes(tmp_path, jump):
    wall, mono, stores, (a, b) = _two_processes(tmp_path)
    assert a.trigger("voice", "en").outcome == "accepted"
    wall.advance(jump)                                             # system time set an hour ahead / back
    mono.advance(20)                                               # 20 s really passed
    r = b.trigger("mobile_app", "en")                              # the *other* process
    assert r.outcome == "cooldown" and r.cooldown_remaining == 40
    assert b.status()["cooldown_remaining"] == 40
    mono.advance(40)
    assert b.trigger("gpio_button", "en").outcome == "accepted"    # not extended by a backwards jump
    for st in stores:
        st.close()


def test_after_reboot_cooldown_falls_back_to_capped_wall_clock(tmp_path):
    wall, mono, stores, (a, b) = _two_processes(tmp_path, boot_a="boot-1", boot_b="boot-2")
    assert a.trigger("voice", "en").outcome == "accepted"
    mono.t = 3.0                                                   # rebooted: monotonic restarted
    wall.advance(15)
    assert b.trigger("voice", "en").cooldown_remaining == 45       # wall clock after a reboot
    wall.advance(-7200)                                            # clock set back 2 h after reboot
    assert b.trigger("voice", "en").cooldown_remaining == 60       # capped: at most one cooldown
    wall.advance(7200 + 45)                                        # clock restored, 60 s after acceptance
    assert b.trigger("voice", "en").outcome == "accepted"
    for st in stores:
        st.close()


def test_boot_id_is_shared_by_processes_only_on_linux():
    from basira.sos.store import current_boot_id
    bid = current_boot_id()
    assert bid.startswith("boot-") or bid.startswith("process-")
    assert current_boot_id() == bid


def test_order_is_persist_then_speak_then_photo_then_telegram(env):
    tmp_path, clock, store = env
    log = []

    class Voice(FakeVoice):
        def say_lang(self, text, lang, priority="high", **kw):
            log.append(("speak", text, len(store.history()[0])))
            super().say_lang(text, lang, priority, **kw)

    class Capture:
        last_error = None

        def capture(self):
            log.append(("photo",))
            return None

    class Telegram(TelegramClient):
        def deliver(self, text, photo_jpeg=None, **kw):
            log.append(("telegram",))
            return super().deliver(text, photo_jpeg, **kw)

    svc = SosService(store=store, telegram=Telegram(TOKEN, CHAT, session=FakeSession()),
                     capture=Capture(), voice=Voice(), enabled=True, clock=clock)
    svc.start()
    svc.trigger("voice", "en")
    run(svc)
    assert log[0] == ("speak", "Sending help.", 1)                 # the event already exists
    assert [e[0] for e in log[1:]] == ["photo", "telegram", "speak"]


def test_persistence_failure_is_not_accepted_and_sends_nothing(env):
    session = FakeSession()

    class BrokenStore(SosStore):
        def accept(self, *a, **kw):
            raise OSError("disk full")

    store = BrokenStore(str(env[0] / "broken.db"), clock=env[1])
    voice = FakeVoice()
    svc = SosService(store=store, telegram=TelegramClient(TOKEN, CHAT, session=session),
                     voice=voice, enabled=True, clock=env[1])
    svc.start()
    r = svc.trigger("gpio_button", "en")
    run(svc)
    assert r.outcome == "unavailable" and not r.accepted and r.error_code == "internal_error"
    assert session.calls == [] and voice.said == [("en", SPOKEN["failed"]["en"])]
    store.close()


def test_camera_failure_reason_is_recorded_separately(env):
    svc, _ = make(env, stale=True)
    r = svc.trigger("voice", "en")
    run(svc)
    ev = svc.store.get(r.event_id)
    assert (ev["status"], ev["delivery_kind"], ev["photo_error"]) == ("sent", "text_only", "stale_frame")
    assert svc.event(r.event_id)["photo_error"] == "stale_frame"


def test_event_older_than_max_age_at_pickup_is_expired_not_sent(env):
    tmp_path, clock, store = env
    session = FakeSession()
    svc = SosService(store=store, telegram=TelegramClient(TOKEN, CHAT, session=session),
                     voice=FakeVoice(), enabled=True, clock=clock)
    r = svc.trigger("voice", "en")                                 # queued, worker not running yet
    clock.advance(100)                                             # recent enough for reconcile ...
    svc._thread = threading.Thread(target=svc._run, daemon=True)   # ... but the worker is slow
    clock.advance(100)
    svc._thread.start()
    run(svc)
    ev = store.get(r.event_id)
    assert (ev["status"], ev["error_code"]) == ("failed", "expired") and session.calls == []


def test_shutdown_keeps_queued_events_pending_for_reconcile(env):
    tmp_path, clock, store = env
    session = FakeSession()
    svc = SosService(store=store, telegram=TelegramClient(TOKEN, CHAT, session=session),
                     voice=FakeVoice(), enabled=True, clock=clock)
    r = svc.trigger("mobile_app", "en")                            # queued
    svc._stop.set()                                                # shutdown begins before pickup
    svc._jobs.put(None)
    svc._run()
    assert store.get(r.event_id)["status"] == "pending" and session.calls == []

    svc2 = SosService(store=store, telegram=TelegramClient(TOKEN, CHAT, session=session),
                      voice=FakeVoice(), enabled=True, clock=clock)
    svc2.start()                                                   # next start: still recent -> delivered
    run(svc2)
    assert store.get(r.event_id)["status"] == "sent" and len(session.calls) == 1


def test_owners_are_isolated(env):
    tmp_path, clock, store = env
    svc = SosService(store=store, telegram=TelegramClient(TOKEN, CHAT, session=FakeSession()),
                     voice=FakeVoice(), enabled=True, clock=clock)
    svc.start()
    a = svc.trigger("mobile_app", "en", request_id="same-key-123", owner="alice")
    b = svc.trigger("mobile_app", "en", request_id="same-key-123", owner="bob")
    assert a.outcome == b.outcome == "accepted" and a.event_id != b.event_id
    run(svc)
    assert [e["id"] for e in svc.history("alice")["events"]] == [a.event_id]
    assert svc.event(b.event_id, owner="alice") is None
    assert svc.status("alice")["last_event"]["id"] == a.event_id


def test_status_reports_delivery_failing(env):
    svc, _ = make(env, error(403, "Forbidden: bot was blocked by the user"))
    assert svc.status()["delivery_failing"] is False
    svc.trigger("voice", "en")
    run(svc)
    st = svc.status()
    assert st["configured"] and st["delivery_failing"] and st["last_event"]["error_code"] == "chat_forbidden"


def test_old_database_is_migrated(env):
    import sqlite3
    tmp_path, clock, _ = env
    path = str(tmp_path / "old.db")
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE sos_events (seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE,"
               " owner TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL, source TEXT NOT NULL,"
               " language TEXT NOT NULL, status TEXT NOT NULL, photo_available INTEGER, delivery_kind TEXT,"
               " telegram_message_id INTEGER, attempt_count INTEGER NOT NULL DEFAULT 0, error_code TEXT,"
               " safe_error_message TEXT, speech_error TEXT, idempotency_key TEXT,"
               " UNIQUE (owner, idempotency_key))")
    db.execute("INSERT INTO sos_events (id, owner, created_at, updated_at, source, language, status,"
               " delivery_kind) VALUES ('a', 'wearer', 1, 1, 'voice', 'en', 'unknown', NULL),"
               " ('b', 'wearer', 2, 2, 'voice', 'en', 'sent', 'text')")
    db.commit()
    db.close()
    store = SosStore(path, clock=clock)
    assert store.get("a")["status"] == "delivery_unknown" and store.get("b")["delivery_kind"] == "text_only"
    assert store.get("a")["photo_error"] is None
    assert store.get("a")["latitude"] is None
    _, ev, _ = store.accept("mobile_app", "en", 60, location={"latitude": 1.5, "longitude": 2.5,
                                                             "accuracy_m": None, "age_s": None})
    assert (ev["latitude"], ev["longitude"], ev["location_at"]) == (1.5, 2.5, None)
    store.close()


def test_cooldown_message_does_not_claim_success(env):
    svc, _ = make(env)
    svc.trigger("voice", "en")
    env[1].advance(25)
    d = svc.trigger("mobile_app", "en").to_dict()
    assert d["message"] == "An SOS was already started. Please wait 35 seconds."
    assert d["cooldown_remaining_seconds"] == 35
    for text in [*COOLDOWN_SPOKEN.values(), d["message"]]:
        assert "sent" not in text.lower() and "إرسال" not in text
    run(svc)


def test_telegram_photo_limits_are_respected(env):
    capture = FramePhotoCapture(FakeFrameSource(env[1], frame=np.zeros((20, 1000, 3), np.uint8)), clock=env[1])
    assert capture.encode(np.zeros((20, 1000, 3), np.uint8)) is None     # aspect ratio 50 > 20
    assert capture.capture() is None and capture.last_error == "encode_failed"


# ── Exclusive delivery ownership (two workers, one database) ──


class BlockingSession(FakeSession):
    """Holds each request until released, like a slow Telegram answer."""

    def __init__(self, *script):
        super().__init__(*script)
        self.entered, self.release = threading.Event(), threading.Event()

    def post(self, *a, **kw):
        self.entered.set()
        assert self.release.wait(5)
        return super().post(*a, **kw)


def _workers(tmp_path, session, clock=None):
    """Two independent services (as in two processes): own connection, own worker, one database."""
    clock = clock or FakeClock()
    stores = [SosStore(str(tmp_path / "shared.db"), clock=clock) for _ in range(2)]
    services = [SosService(store=st, telegram=TelegramClient(TOKEN, CHAT, session=session),
                           voice=FakeVoice(), enabled=True, clock=clock) for st in stores]
    return clock, stores, services


def test_two_workers_racing_for_one_event_send_it_once(tmp_path):
    session = FakeSession()
    clock, stores, (a, b) = _workers(tmp_path, session)
    event_id = a.trigger("voice", "en").event_id                  # queued in a, not yet delivered
    barrier = threading.Barrier(2)

    def deliver(svc):
        barrier.wait()
        svc._deliver(event_id)

    threads = [threading.Thread(target=deliver, args=(svc,)) for svc in (a, b)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(session.calls) == 1                                 # exactly one outbound attempt
    ev = stores[0].get(event_id)
    assert ev["status"] == "sent" and ev["claimed_by"] in (a.worker_id, b.worker_id)
    for st in stores:
        st.close()


def test_startup_recovery_in_a_second_process_does_not_double_send(tmp_path):
    session = FakeSession()
    clock, stores, (a, b) = _workers(tmp_path, session)
    a.start()
    event_id = a.trigger("mobile_app", "en").event_id
    b.start()                                                      # recovery sees the event too
    assert a.wait_idle(5) and b.wait_idle(5)
    a.stop()
    b.stop()
    assert len(session.calls) == 1 and stores[1].get(event_id)["status"] == "sent"
    for st in stores:
        st.close()


def test_recovery_never_takes_over_a_delivery_in_progress(tmp_path):
    session = BlockingSession()
    clock, stores, (a, b) = _workers(tmp_path, session)
    a.start()
    event_id = a.trigger("voice", "en").event_id
    assert session.entered.wait(5)                                 # a is waiting for Telegram
    clock.advance(30)                                              # well inside the lease
    assert stores[1].reconcile(120) == []                          # b starting up: nothing to take
    b.start()
    assert stores[1].get(event_id)["status"] == "sending"
    session.release.set()
    assert a.wait_idle(5) and b.wait_idle(5)
    a.stop()
    b.stop()
    assert len(session.calls) == 1 and stores[0].get(event_id)["status"] == "sent"
    for st in stores:
        st.close()


def test_worker_that_died_before_sending_is_recovered_and_sent_once(tmp_path):
    session = FakeSession()
    clock, stores, (a, b) = _workers(tmp_path, session)
    event_id = a.trigger("voice", "en").event_id
    assert stores[0].claim(event_id, "dead-worker", 90, 120)[0] == "claimed"   # died taking the photo
    clock.advance(91)                                              # lease expired, still recent
    b.start()
    assert b.wait_idle(5)
    b.stop()
    assert len(session.calls) == 1 and stores[1].get(event_id)["status"] == "sent"
    for st in stores:
        st.close()


def test_worker_that_lost_its_lease_does_not_send(tmp_path):
    session = FakeSession()
    clock, stores, (a, b) = _workers(tmp_path, session)
    event_id = a.trigger("voice", "en").event_id
    assert stores[0].claim(event_id, a.worker_id, 90, 120)[0] == "claimed"
    clock.advance(91)                                              # a stalled past its lease
    assert stores[1].reconcile(120) == [event_id]                  # b recovers and delivers it
    b._deliver(event_id)
    assert stores[0].start_transmit(event_id, a.worker_id, 90) is False
    assert len(session.calls) == 1
    for st in stores:
        st.close()


def test_uncertain_request_stays_delivery_unknown_after_recovery(tmp_path):
    session = FakeSession()
    clock, stores, (a, b) = _workers(tmp_path, session)
    event_id = a.trigger("voice", "en").event_id
    stores[0].claim(event_id, "dead-worker", 90, 120)
    stores[0].start_transmit(event_id, "dead-worker", 90)         # request may have reached Telegram
    clock.advance(91)
    b.start()
    assert b.wait_idle(5)
    b.stop()
    ev = stores[1].get(event_id)
    assert (ev["status"], ev["error_code"]) == ("delivery_unknown", "interrupted_sending")
    assert session.calls == []                                     # never blindly resent
    for st in stores:
        st.close()


def test_start_twice_runs_one_worker(env):
    svc, _ = make(env)
    first = svc._thread
    svc.start()
    assert svc._thread is first
    run(svc)
    assert not svc.running


# ── Offline speech fallback (real VoiceEngine queue, no audio device) ──


@pytest.fixture
def engine(tmp_path, monkeypatch):
    from basira.config import Config
    from basira.speech.tts import VoiceEngine
    monkeypatch.setattr(Config, "AUDIO_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(Config, "RUNTIME_DIR", tmp_path)
    return VoiceEngine()


def _queued(engine):
    return [item[2] for item in sorted(engine._queue.queue)]


def test_countdown_falls_back_to_cached_fixed_phrase_without_local_tts(engine, monkeypatch):
    monkeypatch.setattr(type(engine), "local_tts_available", staticmethod(lambda: False))
    dynamic = COOLDOWN_SPOKEN["ar"].format(seconds=35)
    engine.say_lang(dynamic, "ar", "danger", fallback=SPOKEN["cooldown"]["ar"], keep=True)
    assert _queued(engine) == ["تم بدء طلب مساعدة بالفعل. يرجى الانتظار."]
    assert SPOKEN["cooldown"]["en"] == "An SOS was already started. Please wait."


def test_countdown_is_spoken_when_cached_or_synthesisable(engine, monkeypatch):
    from basira.config import Config
    monkeypatch.setattr(type(engine), "local_tts_available", staticmethod(lambda: False))
    dynamic = COOLDOWN_SPOKEN["en"].format(seconds=35)
    open(engine._cache_path(dynamic, Config.VOICE_EN), "wb").close()        # cached earlier
    engine.say_lang(dynamic, "en", "danger", fallback=SPOKEN["cooldown"]["en"])
    monkeypatch.setattr(type(engine), "local_tts_available", staticmethod(lambda: True))  # e.g. Piper
    other = COOLDOWN_SPOKEN["en"].format(seconds=12)
    engine.say_lang(other, "en", "danger", fallback=SPOKEN["cooldown"]["en"])
    assert sorted(_queued(engine)) == sorted([dynamic, other])


def test_all_fixed_sos_phrases_are_prewarmed_for_offline_use():
    import inspect

    from basira.speech import tts
    assert "SPOKEN.values()" in inspect.getsource(tts.VoiceEngine._prewarm)
    for key in ("ack", "sent", "failed", "delivery_unknown", "cooldown", "unavailable"):
        assert SPOKEN[key]["en"] and SPOKEN[key]["ar"]


def test_sos_feedback_is_never_dropped_as_stale(engine, monkeypatch):
    import time as _time
    played = []
    monkeypatch.setattr("os.path.exists", lambda p: True)                   # everything "cached"
    engine._play = lambda path, p: played.append(path)
    old = _time.time() - 60                                                 # waited a minute in the queue
    engine._queue.put((0, old, "Danger! car", "v", False))                  # stale live alert: dropped
    engine._queue.put((0, old, "Help request sent.", "v", False))
    engine._keep.add("Help request sent.")
    engine._running = True
    t = threading.Thread(target=engine._run, daemon=True)
    t.start()
    deadline = _time.monotonic() + 5
    while (not engine._queue.empty() or engine._speaking) and _time.monotonic() < deadline:
        _time.sleep(0.01)
    engine._running = False
    t.join(3)
    assert played == [engine._cache_path("Help request sent.", "v")]


def test_service_speech_uses_fallback_and_keep(env):
    svc, _ = make(env)
    svc.trigger("voice", "en")
    run(svc)
    env[1].advance(10)
    svc.trigger("gpio_button", "en")                                        # cooldown notice
    calls = svc.voice.calls
    assert all(keep for _, _, _, keep in calls)
    assert all(priority == "danger" for _, priority, _, _ in calls)
    assert calls[0][2] == SPOKEN["ack"]["en"]
    assert calls[-1][0] == "An SOS was already started. Please wait 50 seconds."
    assert calls[-1][2] == "An SOS was already started. Please wait."
