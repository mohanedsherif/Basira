"""SOS: durable state, honest delivery status, retries, duplicates and restart recovery.
Every send here goes through a scripted transport; the autouse tripwire in conftest fails
any test that reaches for the real Telegram API."""

import sqlite3
import threading
import time

import pytest
import requests

from basira.config import Config
from basira.services import sos as S


class ScriptedTransport:
    name = "scripted"

    def __init__(self, *results):
        self.results = list(results)
        self.sent = []

    def send(self, text):
        self.sent.append(text)
        result = self.results.pop(0) if self.results else S.SendResult(True, provider_ref="1")
        if isinstance(result, Exception):
            raise result
        return result


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "sos.sqlite3"


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(Config, "SOS_RETRY_BASE", 0.01)
    monkeypatch.setattr(Config, "SOS_MAX_ATTEMPTS", 3)
    monkeypatch.setattr(Config, "SOS_COOLDOWN", 60.0)
    # These tests cover the fast attempts. The long retry tail (SOS_RETRY_WINDOW) is tested
    # separately in tests/test_sos_contacts.py.
    monkeypatch.setattr(Config, "SOS_RETRY_WINDOW", 0.0)


def service(db_path, transport):
    return S.SosService(S.SosStore(db_path), transport)


def run_until(svc, event_id, states, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        event = svc.store.get(event_id)
        if event["status"] in states:
            return event
        time.sleep(0.01)
    raise AssertionError(f"stuck in {svc.store.get(event_id)['status']}")


@pytest.fixture
def live(db_path):
    created = []

    def make(*results):
        svc = service(db_path, ScriptedTransport(*results))
        svc.start()
        created.append(svc)
        return svc

    yield make
    for svc in created:
        svc.stop()


def test_alert_is_on_disk_before_any_send(db_path):
    svc = service(db_path, ScriptedTransport())
    event, created = svc.trigger("button")
    assert created and event["status"] == S.PENDING and svc.transport.sent == []
    other = S.SosStore(db_path)
    assert other.get(event["id"])["status"] == S.PENDING
    other.close()
    svc.store.close()


def test_accepted_is_the_best_state_and_is_not_called_delivered(live):
    svc = live(S.SendResult(True, provider_ref="42"))
    event = run_until(svc, svc.trigger("button")[0]["id"], S.TERMINAL_STATES)
    assert event["status"] == S.ACCEPTED and event["provider_ref"] == "42"
    assert "delivered" not in {h["to_status"] for h in event["history"]}
    assert "not confirmed" in event["history"][-1]["detail"]


def test_status_history_is_complete(live):
    svc = live(S.SendResult(False, retryable=True, error="network"), S.SendResult(True))
    event = run_until(svc, svc.trigger("mobile")[0]["id"], S.TERMINAL_STATES)
    assert [h["to_status"] for h in event["history"]] == [
        S.PENDING, S.SENDING, S.RETRYING, S.SENDING, S.ACCEPTED]


def test_network_outage_retries_then_succeeds(live):
    svc = live(S.SendResult(False, retryable=True, error="down"),
               S.SendResult(False, retryable=True, error="down"), S.SendResult(True))
    event = run_until(svc, svc.trigger("button")[0]["id"], S.TERMINAL_STATES)
    assert event["status"] == S.ACCEPTED and event["attempts"] == 3


def test_retries_are_limited_and_failure_is_explicit(live):
    svc = live(*[S.SendResult(False, retryable=True, error="down")] * 9)
    event = run_until(svc, svc.trigger("button")[0]["id"], S.TERMINAL_STATES)
    assert event["status"] == S.FAILED and event["attempts"] == 3
    assert event["last_error"] == "down"


def test_backoff_doubles(monkeypatch, db_path):
    monkeypatch.setattr(Config, "SOS_RETRY_BASE", 10.0)
    monkeypatch.setattr(Config, "SOS_MAX_ATTEMPTS", 5)
    svc = service(db_path, ScriptedTransport(S.SendResult(False, retryable=True, error="x")))
    event, _ = svc.trigger("button")
    svc._attempt(svc.store.get(event["id"]))
    wait = svc.store.get(event["id"])["next_attempt_at"] - time.time()
    assert 9.0 < wait <= 10.0
    svc.store.close()


def test_rate_limit_delay_from_telegram_is_respected(monkeypatch, db_path):
    svc = service(db_path, ScriptedTransport(S.SendResult(False, retryable=True, error="rl", retry_after=30)))
    event, _ = svc.trigger("button")
    svc._attempt(svc.store.get(event["id"]))
    assert svc.store.get(event["id"])["next_attempt_at"] - time.time() > 25
    svc.store.close()


def test_permanent_rejection_fails_at_once(live):
    svc = live(S.SendResult(False, error="telegram HTTP 401: Unauthorized"))
    event = run_until(svc, svc.trigger("button")[0]["id"], S.TERMINAL_STATES)
    assert event["status"] == S.FAILED and event["attempts"] == 1
    assert "401" in event["last_error"]


def test_timeout_means_unknown_never_failed_or_accepted(live):
    timeout = S.SendResult(False, retryable=True, maybe_sent=True, error="no reply")
    svc = live(timeout, timeout, timeout)
    event = run_until(svc, svc.trigger("button")[0]["id"], S.TERMINAL_STATES)
    assert event["status"] == S.UNKNOWN and event["maybe_sent"] == 1


def test_unknown_outcome_is_remembered_across_later_clean_failures(live):
    svc = live(S.SendResult(False, retryable=True, maybe_sent=True, error="no reply"),
               S.SendResult(False, retryable=True, error="down"),
               S.SendResult(False, retryable=True, error="down"))
    event = run_until(svc, svc.trigger("button")[0]["id"], S.TERMINAL_STATES)
    assert event["status"] == S.UNKNOWN, "the first attempt may have arrived"


def test_transport_exception_does_not_lose_the_alert(live):
    svc = live(RuntimeError("socket blew up"), S.SendResult(True))
    event = run_until(svc, svc.trigger("button")[0]["id"], S.TERMINAL_STATES)
    assert event["status"] == S.ACCEPTED


def test_repeat_press_joins_the_existing_alert(db_path):
    svc = service(db_path, ScriptedTransport())
    first, created1 = svc.trigger("button")
    second, created2 = svc.trigger("mobile")
    assert created1 and not created2 and first["id"] == second["id"]
    assert len(svc.store.list()) == 1
    svc.store.close()


def test_simultaneous_presses_create_one_alert(db_path):
    svc = service(db_path, ScriptedTransport())
    results = []
    threads = [threading.Thread(target=lambda: results.append(svc.trigger("button"))) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(created for _, created in results) == 1
    assert len(svc.store.list()) == 1
    svc.store.close()


def test_request_id_is_idempotent_after_the_cooldown(db_path, monkeypatch):
    monkeypatch.setattr(Config, "SOS_COOLDOWN", 0.0)
    svc = service(db_path, ScriptedTransport())
    first, _ = svc.trigger("mobile", request_id="phone-retry-1")
    svc.store.transition(first["id"], S.ACCEPTED)
    again, created = svc.trigger("mobile", request_id="phone-retry-1")
    assert not created and again["id"] == first["id"]
    svc.store.close()


@pytest.mark.parametrize("status", [S.FAILED, S.CANCELLED])
def test_request_id_reused_after_a_dead_alert_starts_a_new_one(db_path, status):
    """BUG-003 regression: the phone keeps its request id after a lost reply. If that alert
    then failed, pressing again returned the dead alert and nothing was ever sent again.
    (Only for outcomes known not to have reached anyone; see the UNKNOWN test below.)"""
    svc = service(db_path, ScriptedTransport())
    first, _ = svc.trigger("mobile", request_id="phone-1")
    svc.store.transition(first["id"], status, "gave up")
    second, created = svc.trigger("mobile", request_id="phone-1")
    assert created and second["id"] != first["id"] and second["status"] == S.PENDING
    # The new alert now owns the id, so a retry of *this* press is still idempotent.
    third, created_again = svc.trigger("mobile", request_id="phone-1")
    assert not created_again and third["id"] == second["id"]
    # The dead alert keeps its outcome and says what replaced it.
    old = svc.store.get(first["id"])
    assert old["status"] == status
    assert any(second["id"] in (h["detail"] or "") for h in old["history"])
    assert len(svc.store.list()) == 2
    svc.store.close()


def test_request_id_reused_after_an_unknown_outcome_is_not_resent(db_path):
    """Phase 1 review regression: UNKNOWN means the message may have arrived. A phone retry of
    the same press must not resend it automatically (duplicate delivery); it gets the alert
    back, and the app tells the user the outcome is unknown."""
    svc = service(db_path, ScriptedTransport())
    first, _ = svc.trigger("mobile", request_id="phone-1")
    svc.store.transition(first["id"], S.UNKNOWN, "timed out", maybe_sent=1)
    again, created = svc.trigger("mobile", request_id="phone-1")
    assert not created and again["id"] == first["id"] and again["status"] == S.UNKNOWN
    assert len(svc.store.list()) == 1 and svc.transport.sent == []
    svc.store.close()


def test_a_fresh_press_after_an_unknown_outcome_still_sends(db_path):
    """The user pressing again (new request id) is a new request for help, not a resend."""
    svc = service(db_path, ScriptedTransport())
    first, _ = svc.trigger("mobile", request_id="phone-1")
    svc.store.transition(first["id"], S.UNKNOWN, "timed out", maybe_sent=1)
    second, created = svc.trigger("mobile", request_id="phone-2")
    assert created and second["id"] != first["id"]
    svc.store.close()


def test_resend_after_a_possible_delivery_is_labelled(live):
    """A read timeout means Telegram may have the message. The retry still goes out (a
    duplicate SOS is safer than none) but says it may be a repeat of the same emergency."""
    svc = live(S.SendResult(False, retryable=True, maybe_sent=True, error="no reply from Telegram"),
               S.SendResult(True, provider_ref="9"))
    event, _ = svc.trigger("button", "help")
    run_until(svc, event["id"], (S.ACCEPTED,))
    first, second = svc.transport.sent
    assert not first.startswith("POSSIBLE REPEAT")
    assert second.startswith(S.POSSIBLE_REPEAT) and "Attempt 2" in second and "help" in second


def test_resend_after_a_clean_failure_is_not_labelled(live):
    svc = live(S.SendResult(False, retryable=True, error="connection timed out"),
               S.SendResult(True, provider_ref="9"))
    event, _ = svc.trigger("button")
    run_until(svc, event["id"], (S.ACCEPTED,))
    assert not any(t.startswith("POSSIBLE REPEAT") for t in svc.transport.sent)


def test_cancel_between_scheduling_and_sending_sends_nothing(db_path):
    """Review of BUG-002: the worker reads due alerts, then moves each to SENDING. A cancel in
    between must win, and nothing may be sent."""
    svc = service(db_path, ScriptedTransport())
    event, _ = svc.trigger("button")
    due = svc.store.due(time.time())[0]
    assert svc.cancel(event["id"])["status"] == S.CANCELLED
    svc._attempt(due)
    assert svc.transport.sent == [] and svc.store.get(event["id"])["status"] == S.CANCELLED
    svc.store.close()


def test_new_alert_allowed_after_cooldown(db_path, monkeypatch):
    monkeypatch.setattr(Config, "SOS_COOLDOWN", 0.0)
    svc = service(db_path, ScriptedTransport())
    first, _ = svc.trigger("button")
    svc.store.transition(first["id"], S.ACCEPTED)
    assert svc.trigger("button")[1]
    svc.store.close()


@pytest.mark.parametrize("status", [S.FAILED, S.UNKNOWN])
def test_pressing_again_after_a_failure_starts_a_new_alert(db_path, status):
    """A failed alert must never swallow the next press, however soon it comes."""
    svc = service(db_path, ScriptedTransport())
    first, _ = svc.trigger("button")
    svc.store.transition(first["id"], status, "gave up")
    second, created = svc.trigger("button")
    assert created and second["id"] != first["id"]
    svc.store.close()


def test_active_alert_is_joined_however_old_it_is(db_path, monkeypatch):
    monkeypatch.setattr(Config, "SOS_COOLDOWN", 0.0)
    svc = service(db_path, ScriptedTransport())
    first, _ = svc.trigger("button")
    second, created = svc.trigger("button")
    assert not created and second["id"] == first["id"]
    svc.store.close()


def test_cancelled_alert_does_not_block_a_real_one(db_path):
    svc = service(db_path, ScriptedTransport())
    first, _ = svc.trigger("button")
    assert svc.cancel(first["id"])["status"] == S.CANCELLED
    assert svc.trigger("button")[1]
    svc.store.close()


def test_terminal_states_cannot_change(db_path):
    svc = service(db_path, ScriptedTransport())
    event, _ = svc.trigger("button")
    assert svc.store.transition(event["id"], S.ACCEPTED)
    assert svc.store.transition(event["id"], S.FAILED) is False
    assert svc.cancel(event["id"]) is None
    assert svc.store.get(event["id"])["status"] == S.ACCEPTED
    svc.store.close()


class BlockingTransport:
    """Holds the send open until released, then reports Telegram's acceptance."""
    name = "blocking"

    def __init__(self):
        self.started, self.release = threading.Event(), threading.Event()

    def send(self, text):
        self.started.set()
        self.release.wait(5)
        return S.SendResult(True, provider_ref="42")


def test_cancel_is_refused_while_the_alert_is_being_sent(db_path):
    """BUG-002 regression: cancelling mid-send recorded "cancelled" although Telegram had
    accepted the message, and the acceptance was lost."""
    transport = BlockingTransport()
    svc = service(db_path, transport)
    svc.start()
    try:
        event, _ = svc.trigger("mobile")
        assert transport.started.wait(5)
        assert svc.store.get(event["id"])["status"] == S.SENDING
        assert svc.cancel(event["id"]) is None
        transport.release.set()
        final = run_until(svc, event["id"], (S.ACCEPTED,))
        assert final["provider_ref"] == "42"
        assert S.CANCELLED not in [h["to_status"] for h in final["history"]]
    finally:
        transport.release.set()
        svc.stop()


def test_cancel_still_works_between_retries(db_path):
    svc = service(db_path, ScriptedTransport())
    event, _ = svc.trigger("button")
    svc.store.transition(event["id"], S.RETRYING, "no network", next_attempt_at=time.time() + 60)
    assert svc.cancel(event["id"])["status"] == S.CANCELLED
    svc.store.close()


def test_acceptance_is_recorded_even_if_the_alert_ended_meanwhile(db_path):
    """Whatever ends an alert during a send, a provider acceptance must stay on record."""
    svc = service(db_path, ScriptedTransport())

    class EndsMeanwhile:
        def send(self, text):
            svc.store.transition(svc.current, S.CANCELLED, "ended elsewhere")
            return S.SendResult(True, provider_ref="77")

    svc.transport = EndsMeanwhile()
    event, _ = svc.trigger("button")
    svc.current = event["id"]
    svc._attempt(svc.store.get(event["id"]))
    final = svc.store.get(event["id"])
    assert final["status"] == S.CANCELLED          # terminal states still never change
    assert any("accepted" in (h["detail"] or "") and "77" in (h["detail"] or "")
               for h in final["history"])
    svc.store.close()


def test_crash_during_send_is_retried_and_flagged(db_path):
    svc = service(db_path, ScriptedTransport())
    event, _ = svc.trigger("button")
    svc.store.transition(event["id"], S.SENDING, "attempt 1", attempts=1)
    svc.store.close()         # the process dies here

    restarted = service(db_path, ScriptedTransport(S.SendResult(True)))
    restarted.start()
    try:
        recovered = run_until(restarted, event["id"], S.TERMINAL_STATES)
    finally:
        restarted.stop()
    assert recovered["status"] == S.ACCEPTED and recovered["maybe_sent"] == 1
    assert any("restart" in (h["detail"] or "") for h in recovered["history"])


def test_pending_alert_survives_a_restart(db_path):
    first = service(db_path, ScriptedTransport())
    event, _ = first.trigger("button")
    first.store.close()
    second = service(db_path, ScriptedTransport(S.SendResult(True)))
    second.start()
    try:
        assert run_until(second, event["id"], S.TERMINAL_STATES)["status"] == S.ACCEPTED
    finally:
        second.stop()


def test_dry_run_sends_nothing_and_says_so(db_path):
    svc = S.SosService(S.SosStore(db_path), None)
    assert svc.dry_run
    svc.start()
    try:
        event, created = svc.trigger("button")
        time.sleep(0.1)
        assert created and svc.store.get(event["id"])["status"] == S.DRY_RUN
    finally:
        svc.stop()


@pytest.mark.parametrize("dry_run,token,chat,profile", [
    (True, "t", "c", "pi"),          # dry run on
    (False, "", "c", "pi"),          # no token
    (False, "t", "", "pi"),          # no chat
    (False, "t", "c", "simulation"),  # simulation can never send
])
def test_no_real_transport_unless_every_condition_holds(monkeypatch, dry_run, token, chat, profile):
    monkeypatch.setattr(Config, "SOS_DRY_RUN", dry_run)
    monkeypatch.setattr(Config, "TELEGRAM_BOT_TOKEN", token)
    monkeypatch.setattr(Config, "TELEGRAM_CHAT_ID", chat)
    monkeypatch.setattr(Config, "PROFILE", profile)
    assert S.build_transport() is None


def test_real_transport_only_when_fully_configured(monkeypatch):
    monkeypatch.setattr(Config, "SOS_DRY_RUN", False)
    monkeypatch.setattr(Config, "TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setattr(Config, "TELEGRAM_CHAT_ID", "c")
    monkeypatch.setattr(Config, "PROFILE", "pi")
    assert isinstance(S.build_transport(), S.TelegramTransport)


class FakeResponse:
    def __init__(self, status, body):
        self.status_code, self._body = status, body

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


def transport_with(monkeypatch, outcome):
    def post(url, json=None, timeout=None):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(S.requests, "post", post)
    return S.TelegramTransport("SECRET-TOKEN", "123")


def test_telegram_ok_response(monkeypatch):
    r = transport_with(monkeypatch, FakeResponse(200, {"ok": True, "result": {"message_id": 9}})).send("x")
    assert r.accepted and r.provider_ref == "9"


def test_http_200_without_ok_is_not_accepted(monkeypatch):
    assert not transport_with(monkeypatch, FakeResponse(200, {"ok": False})).send("x").accepted


def test_telegram_429_is_retryable_with_delay(monkeypatch):
    r = transport_with(monkeypatch, FakeResponse(429, {"parameters": {"retry_after": 7}})).send("x")
    assert r.retryable and r.retry_after == 7


def test_telegram_5xx_is_retryable(monkeypatch):
    assert transport_with(monkeypatch, FakeResponse(502, None)).send("x").retryable


def test_telegram_403_is_permanent(monkeypatch):
    r = transport_with(monkeypatch, FakeResponse(403, {"description": "bot was blocked"})).send("x")
    assert not r.retryable and "blocked" in r.error


def test_connect_failure_is_clean_retry(monkeypatch):
    r = transport_with(monkeypatch, requests.exceptions.ConnectTimeout()).send("x")
    assert r.retryable and not r.maybe_sent


def test_read_timeout_is_maybe_sent(monkeypatch):
    r = transport_with(monkeypatch, requests.exceptions.ReadTimeout()).send("x")
    assert r.retryable and r.maybe_sent


def test_token_never_appears_in_an_error(monkeypatch):
    error = requests.exceptions.ConnectionError("https://api.telegram.org/botSECRET-TOKEN/sendMessage failed")
    r = transport_with(monkeypatch, error).send("x")
    assert "SECRET-TOKEN" not in (r.error or "")


def test_message_contains_location_only_when_known(db_path):
    svc = service(db_path, ScriptedTransport())
    with_gps = svc._format({"created_at": 0, "message": "help", "source": "m", "latitude": 30.0, "longitude": 31.0})
    no_gps = svc._format({"created_at": 0, "message": "help", "source": "m", "latitude": None, "longitude": None})
    assert "30.0,31.0" in with_gps and "not available" in no_gps
    svc.store.close()


def test_schema_version_is_recorded(db_path):
    S.SosStore(db_path).close()
    db = sqlite3.connect(db_path)
    assert db.execute("PRAGMA user_version").fetchone()[0] == S.SCHEMA_VERSION
    assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    db.close()


def test_newer_database_is_refused_rather_than_damaged(db_path):
    S.SosStore(db_path).close()
    db = sqlite3.connect(db_path)
    db.execute(f"PRAGMA user_version={S.MAX_KNOWN_USER_VERSION + 1}")
    db.close()
    with pytest.raises(RuntimeError, match="newer"):
        S.SosStore(db_path)


def test_reopening_preserves_history(db_path):
    svc = service(db_path, ScriptedTransport())
    event, _ = svc.trigger("button")
    svc.store.close()
    again = S.SosStore(db_path)
    assert len(again.get(event["id"])["history"]) == 1
    again.close()
