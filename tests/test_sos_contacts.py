"""SOS completion (Phase 2): contacts, per-recipient deliveries, location, long retries,
cancellation after acceptance, follow-ups and acknowledgements. Every send goes through a fake
transport; the conftest tripwire fails any test that reaches the real Telegram API."""

import sqlite3
import time

import pytest

from basira.config import Config
from basira.control.controller import Controller
from basira.services import sos as S
from basira.speech import phrases


class ChatTransport:
    """Scripted results per chat id (None = the chat configured in .env)."""
    name = "fake"

    def __init__(self, script=None, updates=None):
        self.script = {k: list(v) for k, v in (script or {}).items()}
        self.sent = []                 # (chat_id, text)
        self.updates = list(updates or [])
        self.update_calls = []

    def send(self, text, chat_id=None):
        self.sent.append((chat_id, text))
        queue = self.script.get(chat_id) or []
        result = queue.pop(0) if queue else S.SendResult(True, provider_ref="m1")
        if isinstance(result, Exception):
            raise result
        return result

    def get_updates(self, offset):
        self.update_calls.append(offset)
        return [u for u in self.updates if u[0] >= offset], None

    def to(self, chat_id):
        return [t for c, t in self.sent if c == chat_id]


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(Config, "SOS_RETRY_BASE", 0.01)
    monkeypatch.setattr(Config, "SOS_MAX_ATTEMPTS", 2)
    monkeypatch.setattr(Config, "SOS_COOLDOWN", 60.0)
    monkeypatch.setattr(Config, "SOS_RETRY_WINDOW", 0.0)
    monkeypatch.setattr(Config, "SOS_RETRY_TAIL_INTERVAL", 0.01)
    monkeypatch.setattr(Config, "SOS_ACK_POLL_SECONDS", 0.0)
    monkeypatch.setattr(Config, "TELEGRAM_CHAT_ID", "100000001")


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "sos.sqlite3"


def drain(svc, event_id, rounds=200):
    """Run the worker loop body synchronously until the alert settles (no threads, no sleeps
    beyond the tiny retry delays)."""
    for _ in range(rounds):
        for event in svc.store.due(time.time() + 1.0):
            svc._attempt(event)
        svc._send_followups()
        if svc.store.get(event_id)["status"] in S.TERMINAL_STATES:
            return svc.store.get(event_id)
    raise AssertionError(f"stuck in {svc.store.get(event_id)['status']}")


def with_contacts(db_path, transport, *contacts):
    svc = S.SosService(S.SosStore(db_path), transport)
    svc._running = True
    for name, address in contacts:
        svc.store.add_contact(name, address)
    return svc


# ── recipients ────────────────────────────────────────────────────────────

def test_without_saved_contacts_the_configured_chat_is_used(db_path):
    svc = with_contacts(db_path, ChatTransport())
    event, _ = svc.trigger("button")
    final = drain(svc, event["id"])
    assert final["status"] == S.ACCEPTED and final["recipients"] == 1 and final["accepted_count"] == 1
    assert [c for c, _ in svc.transport.sent] == [None]


def test_every_enabled_contact_gets_one_delivery(db_path):
    svc = with_contacts(db_path, ChatTransport(), ("Mona", "1111111"), ("Omar", "2222222"))
    off = svc.store.add_contact("Old", "3333333")
    svc.store.update_contact(off["id"], enabled=0)
    event, _ = svc.trigger("mobile")
    final = drain(svc, event["id"])
    assert final["status"] == S.ACCEPTED and final["accepted_count"] == 2
    assert sorted(c for c, _ in svc.transport.sent) == ["1111111", "2222222"]
    assert all(d["address"].startswith("…") for d in final["deliveries"])     # chat ids masked


def test_a_contact_that_accepted_is_never_sent_the_alert_again(db_path):
    transport = ChatTransport({"2222222": [S.SendResult(False, retryable=True, error="network"),
                                           S.SendResult(True, provider_ref="m2")]})
    svc = with_contacts(db_path, transport, ("Mona", "1111111"), ("Omar", "2222222"))
    event, _ = svc.trigger("mobile")
    final = drain(svc, event["id"])
    assert final["status"] == S.ACCEPTED and final["accepted_count"] == 2
    assert len(transport.to("1111111")) == 1 and len(transport.to("2222222")) == 2


def test_partial_acceptance_is_reported_per_recipient(db_path):
    transport = ChatTransport({"2222222": [S.SendResult(False, error="telegram HTTP 403: blocked")]})
    svc = with_contacts(db_path, transport, ("Mona", "1111111"), ("Omar", "2222222"))
    event, _ = svc.trigger("mobile")
    final = drain(svc, event["id"])
    statuses = {d["name"]: d["status"] for d in final["deliveries"]}
    assert final["status"] == S.ACCEPTED and statuses == {"Mona": S.ACCEPTED, "Omar": S.FAILED}
    assert "1 of 2" in final["history"][-1]["detail"]


def test_while_some_recipients_retry_the_alert_is_not_called_accepted(db_path):
    transport = ChatTransport({"2222222": [S.SendResult(False, retryable=True, error="network")]})
    svc = with_contacts(db_path, transport, ("Mona", "1111111"), ("Omar", "2222222"))
    event, _ = svc.trigger("mobile")
    svc._attempt(svc.store.due(time.time())[0])
    middle = svc.store.get(event["id"])
    assert middle["status"] == S.RETRYING and middle["accepted_count"] == 1


# ── cancellation ──────────────────────────────────────────────────────────

def test_cancel_is_refused_once_any_contact_accepted_and_false_alarm_reaches_only_them(db_path):
    transport = ChatTransport({"2222222": [S.SendResult(False, retryable=True, error="network")] * 5})
    svc = with_contacts(db_path, transport, ("Mona", "1111111"), ("Omar", "2222222"))
    event, _ = svc.trigger("mobile")
    svc._attempt(svc.store.due(time.time())[0])
    cancelled, reason = svc.cancel_with_reason(event["id"])
    assert cancelled is None and "already received" in reason
    assert svc.false_alarm(event["id"]) == 1
    svc._send_followups()
    assert any(t.startswith("FALSE ALARM") for t in transport.to("1111111"))
    assert not any(t.startswith("FALSE ALARM") for t in transport.to("2222222"))


def test_false_alarm_also_reaches_a_contact_whose_delivery_is_unknown(db_path):
    # Omar's send timed out after the request left: it may have arrived, so he must hear it was false.
    transport = ChatTransport({"2222222": [S.SendResult(False, error="timeout", maybe_sent=True)] * 5})
    svc = with_contacts(db_path, transport, ("Mona", "1111111"), ("Omar", "2222222"))
    event, _ = svc.trigger("mobile")
    final = drain(svc, event["id"])
    assert {d["name"]: d["status"] for d in final["deliveries"]} == {"Mona": S.ACCEPTED, "Omar": S.UNKNOWN}
    assert svc.false_alarm(event["id"]) == 2
    svc._send_followups()
    assert any(t.startswith("FALSE ALARM") for t in transport.to("2222222"))


def test_cancel_before_any_acceptance_cancels_every_recipient(db_path):
    svc = with_contacts(db_path, ChatTransport(), ("Mona", "1111111"), ("Omar", "2222222"))
    event, _ = svc.trigger("mobile")
    cancelled, reason = svc.cancel_with_reason(event["id"])
    assert reason is None and cancelled["status"] == S.CANCELLED
    assert {d["status"] for d in cancelled["deliveries"]} == {S.CANCELLED}
    assert svc.transport.sent == []


# ── location ──────────────────────────────────────────────────────────────

def test_alert_states_accuracy_and_age_of_the_location(db_path):
    svc = with_contacts(db_path, ChatTransport())
    location = S.validate_location({"latitude": 30.0444, "longitude": 31.2357, "accuracy_m": 35,
                                    "location_at": time.time() - 40, "location_source": "last_known"})
    event, _ = svc.trigger("mobile", location=location)
    drain(svc, event["id"])
    text = svc.transport.sent[0][1]
    assert "±35 m" in text and "s old at alert time" in text and "30.0444,31.2357" in text


@pytest.mark.parametrize("status,words", [("permission_denied", "permission denied"), ("no_fix", "no GPS fix")])
def test_missing_location_is_said_honestly_and_never_blocks(db_path, status, words):
    svc = with_contacts(db_path, ChatTransport())
    event, created = svc.trigger("mobile", location=S.validate_location({"location_status": status}))
    assert created
    drain(svc, event["id"])
    text = svc.transport.sent[0][1]
    assert "Location: not available (" in text and words in text


def test_a_better_location_after_acceptance_is_sent_as_a_follow_up(db_path):
    svc = with_contacts(db_path, ChatTransport(), ("Mona", "1111111"))
    event, _ = svc.trigger("mobile", location=S.validate_location({"location_status": "no_fix"}))
    drain(svc, event["id"])
    fresh = S.validate_location({"latitude": 30.1, "longitude": 31.2, "accuracy_m": 8,
                                 "location_at": time.time(), "location_source": "fresh"})
    updated = svc.update_location(event["id"], fresh)
    svc._send_followups()
    assert updated["accuracy_m"] == 8 and updated["location_source"] == "fresh"
    assert transport_texts(svc, "1111111")[-1].startswith("Updated location")


def transport_texts(svc, chat):
    return svc.transport.to(chat)


@pytest.mark.parametrize("body", [{"latitude": 91, "longitude": 0}, {"latitude": "x", "longitude": 1},
                                  {"latitude": 1, "longitude": 1, "location_source": "guess"},
                                  {"location_status": "maybe"}])
def test_invalid_location_values_are_refused(body):
    with pytest.raises(ValueError):
        S.validate_location(body)


# ── long retries (network outage) ─────────────────────────────────────────

def test_an_outage_longer_than_the_fast_attempts_is_survived(db_path, monkeypatch):
    monkeypatch.setattr(Config, "SOS_RETRY_WINDOW", 600.0)
    down = [S.SendResult(False, retryable=True, error="ConnectionError")] * 6
    svc = with_contacts(db_path, ChatTransport({None: down}))
    event, _ = svc.trigger("button")
    final = drain(svc, event["id"])
    assert final["status"] == S.ACCEPTED and final["attempts"] == 7


def test_after_the_retry_window_the_alert_fails_explicitly(db_path, monkeypatch):
    monkeypatch.setattr(Config, "SOS_RETRY_WINDOW", 0.0)
    svc = with_contacts(db_path, ChatTransport({None: [S.SendResult(False, retryable=True, error="x")] * 9}))
    event, _ = svc.trigger("button")
    assert drain(svc, event["id"])["status"] == S.FAILED


# ── restart recovery per recipient ────────────────────────────────────────

def test_crash_mid_send_resends_only_to_recipients_not_yet_accepted(db_path):
    svc = with_contacts(db_path, ChatTransport(), ("Mona", "1111111"), ("Omar", "2222222"))
    event, _ = svc.trigger("mobile")
    mona, omar = svc.store.deliveries(event["id"])
    svc.store.transition(event["id"], S.SENDING, "attempt 1", attempts=1)
    svc.store.update_delivery(mona["id"], status=S.ACCEPTED, accepted_at=time.time())
    svc.store.update_delivery(omar["id"], status=S.SENDING)
    svc.store.close()                                   # power cut

    again = S.SosService(S.SosStore(db_path), ChatTransport())
    again._running = True
    again._recover_interrupted()
    final = drain(again, event["id"])
    assert final["status"] == S.ACCEPTED and final["accepted_count"] == 2
    assert again.transport.to("1111111") == []
    assert again.transport.to("2222222")[0].startswith("POSSIBLE REPEAT")


def test_version_1_database_is_migrated_without_losing_alerts(db_path):
    db = sqlite3.connect(db_path)
    db.executescript(S.SCHEMA_V1)
    db.execute("INSERT INTO sos_events (id, request_id, created_at, source, message, status) "
               "VALUES ('old1', NULL, ?, 'button', 'help', 'pending')", (time.time(),))
    db.execute("PRAGMA user_version=1")
    db.commit()
    db.close()
    svc = S.SosService(S.SosStore(db_path), ChatTransport())
    svc._running = True
    final = drain(svc, "old1")
    assert final["status"] == S.ACCEPTED and final["message"] == "help"
    assert [c for c, _ in svc.transport.sent] == [None]          # the configured chat


# ── acknowledgement ───────────────────────────────────────────────────────

def test_only_a_reply_with_the_right_code_from_the_right_chat_acknowledges(db_path):
    transport = ChatTransport()
    svc = with_contacts(db_path, transport, ("Mona", "1111111"), ("Omar", "2222222"))
    event, _ = svc.trigger("mobile")
    drain(svc, event["id"])
    codes = {d["address"]: d["ack_code"] for d in svc.store.deliveries(event["id"])}
    assert f"ACK {codes['1111111']}" in transport.to("1111111")[0]
    transport.updates = [(10, "2222222", f"ack {codes['1111111']}"),     # Omar sends Mona's code
                         (11, "1111111", "ACK 0000"),                    # wrong code
                         (12, "1111111", f"ok ACK {codes['1111111']}")]  # Mona, right code
    svc._poll_acknowledgements(now=time.time())
    final = svc.store.get(event["id"])
    statuses = {d["name"]: d["status"] for d in final["deliveries"]}
    assert statuses == {"Mona": S.ACKNOWLEDGED, "Omar": S.ACCEPTED} and final["acknowledged_count"] == 1
    assert final["status"] == S.ACCEPTED                     # the alert's own state is unchanged


def test_parse_updates_ignores_non_messages():
    body = {"ok": True, "result": [{"update_id": 5, "message": {"chat": {"id": 42}, "text": "ACK 1234"}},
                                   {"update_id": 6, "edited_message": {}}]}
    assert S.parse_updates(body) == [(5, "42", "ACK 1234")]


# ── dry run ───────────────────────────────────────────────────────────────

def test_dry_run_records_recipients_and_follow_ups_but_sends_nothing(db_path):
    svc = S.SosService(S.SosStore(db_path), None)
    svc._running = True
    contact = svc.store.add_contact("Mona", "1111111")
    event, _ = svc.trigger("mobile")
    assert event["status"] == S.DRY_RUN and {d["status"] for d in event["deliveries"]} == {S.DRY_RUN}
    assert svc.test_contact(contact["id"]) == {"queued": True, "dry_run": True}
    svc._send_followups()
    assert {f["status"] for f in svc.store.followups(kind="contact_test")} == {S.DRY_RUN}


# ── spoken confirmations ──────────────────────────────────────────────────

class Voice:
    def __init__(self):
        self.said = []

    def say(self, en, ar, priority="medium"):
        self.said.append(en)


def controller():
    return Controller(camera=None, detector=None, voice=Voice(), sos=None, ocr_reader=object())


def test_acceptance_and_acknowledgement_are_spoken_once_each_and_never_confused():
    c = controller()
    base = {"id": "e1", "status": S.RETRYING, "accepted_count": 0, "acknowledged_count": 0}
    c.on_sos_change(dict(base))
    c.on_sos_change(dict(base, accepted_count=1))
    c.on_sos_change(dict(base, status=S.ACCEPTED, accepted_count=2))
    c.on_sos_change(dict(base, status=S.ACCEPTED, accepted_count=2, acknowledged_count=1))
    c.on_sos_change(dict(base, status=S.ACCEPTED, accepted_count=2, acknowledged_count=1))
    assert c.voice.said == [phrases.SOS_SENT[0], phrases.SOS_ACKNOWLEDGED[0]]
    assert "not confirmed" in phrases.SOS_SENT[0] and "seeing" in phrases.SOS_ACKNOWLEDGED[0]


def test_unknown_failed_and_cancelled_have_their_own_words():
    c = controller()
    for i, status in enumerate((S.UNKNOWN, S.FAILED, S.CANCELLED)):
        c.on_sos_change({"id": f"e{i}", "status": status})
    assert c.voice.said == [phrases.SOS_UNKNOWN[0], phrases.SOS_FAILED[0], phrases.SOS_CANCELLED[0]]


def test_still_trying_is_repeated_at_most_every_interval(monkeypatch):
    c = controller()
    clock = [1000.0]
    monkeypatch.setattr("basira.control.controller.time.monotonic", lambda: clock[0])
    event = {"id": "e1", "status": S.RETRYING, "accepted_count": 0}
    c.on_sos_change(event)                       # first retry: "saved, still trying" was said at the press
    clock[0] += 60
    c.on_sos_change(event)
    clock[0] += Config.SOS_STILL_TRYING_EVERY
    c.on_sos_change(event)
    assert c.voice.said == [phrases.SOS_STILL_TRYING[0]]


# ── API ───────────────────────────────────────────────────────────────────

from test_api import api  # noqa: E402,F401  (fixture: dry-run SOS service behind the real API server)


def test_contacts_api_add_list_verify_disable_delete(api):
    base, s, _ = api
    assert s.post(f"{base}/sos/contacts", json={"name": "Mona", "address": "abc"}).status_code == 400
    assert s.post(f"{base}/sos/contacts", json={"name": "", "address": "1234567"}).status_code == 400
    created = s.post(f"{base}/sos/contacts", json={"name": "Mona", "address": "1234567"}).json()
    assert created["address"] == "…4567" and created["verified"] is False
    assert s.post(f"{base}/sos/contacts", json={"name": "Again", "address": "1234567"}).status_code == 409
    listed = s.get(f"{base}/sos/contacts").json()
    assert [c["name"] for c in listed["contacts"]] == ["Mona"] and listed["dry_run"] is True
    assert "1234567" not in str(listed)                         # full chat id never returned
    cid = created["id"]
    assert s.post(f"{base}/sos/contacts/{cid}/test").json() == {"queued": True, "dry_run": True}
    assert s.post(f"{base}/sos/contacts/{cid}", json={"verified": True}).json()["verified"] is True
    assert s.post(f"{base}/sos/contacts/{cid}", json={"enabled": "no"}).status_code == 400
    assert s.post(f"{base}/sos/contacts/{cid}", json={"enabled": False}).json()["enabled"] is False
    assert s.delete(f"{base}/sos/contacts/{cid}").json() == {"deleted": cid}
    assert s.delete(f"{base}/sos/contacts/{cid}").status_code == 404


def test_contacts_need_the_token(api):
    import requests
    base, _, _ = api
    assert requests.get(f"{base}/sos/contacts").status_code == 401
    assert requests.post(f"{base}/sos/contacts", json={"name": "x", "address": "1234567"}).status_code == 401


def test_sos_api_accepts_location_and_a_later_update(api):
    base, s, _ = api
    event = s.post(f"{base}/sos", json={"request_id": "r1", "latitude": 30.0, "longitude": 31.0,
                                        "accuracy_m": 50, "location_at": time.time() - 20,
                                        "location_source": "last_known"}).json()["event"]
    assert event["accuracy_m"] == 50 and event["location_source"] == "last_known"
    better = s.post(f"{base}/sos/{event['id']}/location",
                    json={"latitude": 30.001, "longitude": 31.001, "accuracy_m": 6, "location_source": "fresh"})
    assert better.status_code == 200 and better.json()["accuracy_m"] == 6
    assert s.post(f"{base}/sos/{event['id']}/location", json={"latitude": 200, "longitude": 0}).status_code == 400


def test_sos_without_location_says_it_was_not_requested(api):
    base, s, _ = api
    event = s.post(f"{base}/sos", json={}).json()["event"]
    assert event["location_status"] == "not_requested"


def test_false_alarm_needs_explicit_confirmation(api):
    base, s, _ = api
    event = s.post(f"{base}/sos", json={}).json()["event"]
    assert s.post(f"{base}/sos/{event['id']}/false-alarm", json={}).status_code == 400
    assert s.post(f"{base}/sos/{event['id']}/false-alarm", json={"confirm": True}).json()["dry_run"] is True


# ── Phase 3 review: rollback safety, clock jumps, follow-up persistence, threads ──

def test_the_database_stays_openable_by_the_previous_releases(db_path):
    # 74fb463 and dac0ed0 refuse user_version > 1 while the app starts; a rollback after this
    # migration must not stop the glasses from starting.
    S.SosStore(db_path).close()
    db = sqlite3.connect(db_path)
    assert db.execute("PRAGMA user_version").fetchone()[0] == 1
    assert db.execute("SELECT 1 FROM sqlite_master WHERE name='sos_contacts'").fetchone()
    # What the old code does: insert with version-1 columns only, then read every column.
    db.execute("INSERT INTO sos_events (id, request_id, created_at, source, message, status) "
               "VALUES ('old2', NULL, ?, 'button', 'help', 'pending')", (time.time(),))
    db.commit()
    assert db.execute("SELECT * FROM sos_events WHERE id='old2'").fetchone()
    db.close()


def test_a_database_written_by_the_unreleased_version_2_build_is_reset_to_1(db_path):
    S.SosStore(db_path).close()
    db = sqlite3.connect(db_path)
    db.execute("PRAGMA user_version=2")
    db.close()
    store = S.SosStore(db_path)
    store.add_contact("Mona", "1111111")          # level-2 tables still there
    store.close()
    db = sqlite3.connect(db_path)
    assert db.execute("PRAGMA user_version").fetchone()[0] == 1
    db.close()


def test_a_clock_jump_forward_does_not_end_the_retries(db_path, monkeypatch):
    # The Pi has no battery clock: NTP moves it forward when the network returns. The alert
    # must then be sent, not failed because "30 minutes have passed".
    monkeypatch.setattr(Config, "SOS_RETRY_WINDOW", 600.0)
    down = [S.SendResult(False, retryable=True, error="ConnectionError")] * 3
    svc = with_contacts(db_path, ChatTransport({None: down}))
    event, _ = svc.trigger("button")
    svc.store._execute("UPDATE sos_events SET created_at=? WHERE id=?", (time.time() - 365 * 86400, event["id"]))
    assert drain(svc, event["id"])["status"] == S.ACCEPTED


def test_a_clock_jump_backward_does_not_strand_a_retry(db_path):
    svc = with_contacts(db_path, ChatTransport())
    event, _ = svc.trigger("button")
    far = time.time() + 10 * 86400                # scheduled by a clock that was days ahead
    svc.store._execute("UPDATE sos_events SET status=?, next_attempt_at=? WHERE id=?", (S.RETRYING, far, event["id"]))
    assert [e["id"] for e in svc.store.due(time.time())] == [event["id"]]


def test_a_false_alarm_survives_an_outage_longer_than_the_fast_attempts(db_path, monkeypatch):
    monkeypatch.setattr(Config, "SOS_RETRY_WINDOW", 600.0)
    transport = ChatTransport()
    svc = with_contacts(db_path, transport, ("Mona", "1111111"))
    event, _ = svc.trigger("mobile")
    drain(svc, event["id"])
    transport.script["1111111"] = [S.SendResult(False, retryable=True, error="ConnectionError")] * 4
    svc.false_alarm(event["id"])
    for _ in range(100):
        svc._send_followups()
        statuses = {f["status"] for f in svc.store.followups(kind="false_alarm")}
        if statuses == {S.ACCEPTED}:
            break
        time.sleep(0.02)                           # the retry delays are 0.01 s here
    assert statuses == {S.ACCEPTED}                # SOS_MAX_ATTEMPTS is 2 in these tests


def test_sos_speech_is_said_once_when_both_threads_report_at_the_same_time():
    import threading

    class SlowVoice(Voice):
        def say(self, en, ar, priority="medium"):
            time.sleep(0.005)                     # widens the race the lock closes
            super().say(en, ar, priority)

    c = Controller(camera=None, detector=None, voice=SlowVoice(), sos=None, ocr_reader=object())
    event = {"id": "e1", "status": S.ACCEPTED, "accepted_count": 1, "acknowledged_count": 0}
    threads = [threading.Thread(target=c.on_sos_change, args=(dict(event),)) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert c.voice.said == [phrases.SOS_SENT[0]]


def test_a_second_false_alarm_tap_sends_nothing_more(db_path):
    transport = ChatTransport()
    svc = with_contacts(db_path, transport, ("Mona", "1111111"))
    event, _ = svc.trigger("mobile")
    drain(svc, event["id"])
    assert svc.false_alarm(event["id"]) == 1
    assert svc.false_alarm(event["id"]) == 0
    svc._send_followups()
    assert sum(t.startswith("FALSE ALARM") for t in transport.to("1111111")) == 1
