"""Mobile API SOS routes: POST /api/sos, GET /api/sos/status, /history and /events/<id>."""

import json
import urllib.error
import urllib.request

import pytest

from basira.api.mobile import MobileApi, MobileApiServer
from basira.sos.service import SosService
from basira.sos.store import SosStore
from basira.sos.telegram import TelegramClient
from sos_fakes import CHAT, TOKEN, FakeClock, FakeSession, FakeVoice, error


@pytest.fixture
def setup(tmp_path):
    clock = FakeClock()
    store = SosStore(str(tmp_path / "sos.db"), clock=clock)
    session = FakeSession()
    sos = SosService(store=store, telegram=TelegramClient(TOKEN, CHAT, session=session),
                     voice=FakeVoice(), enabled=True, clock=clock)
    sos.start()
    api = MobileApi(None, code="ABCD2345", sos=sos)
    yield api, sos, clock, session
    sos.stop()
    store.close()


def call(api, method, path, query=None, body=None):
    status, ctype, data = api.handle(method, path, query or {}, body or {})
    assert ctype.startswith("application/json")
    return status, json.loads(data)


def test_trigger_returns_promptly_with_event(setup):
    api, sos, _, _ = setup
    status, data = call(api, "POST", "/api/sos", body={"language": "ar", "idempotency_key": "k-00000001"})
    assert status == 202 and data["outcome"] == "accepted" and data["event_id"]
    assert data["event"]["source"] == "mobile_app" and data["event"]["language"] == "ar"
    assert data["status"] in ("pending", "sending", "sent")
    sos.wait_idle()
    assert sos.voice.said[0] == ("ar", "جاري إرسال طلب المساعدة.")


def test_phone_location_is_sent_as_a_map_link(setup):
    api, sos, clock, session = setup
    location = {"latitude": 30.0444196, "longitude": 31.2357116, "accuracy_m": 12.4, "age_seconds": 3}
    status, data = call(api, "POST", "/api/sos", body={"idempotency_key": "loc-00000001", "location": location})
    assert status == 202 and data["event"]["location_available"] is True
    sos.wait_idle()
    text = session.calls[0]["data"]["text"]
    assert "📍 Location: https://maps.google.com/?q=30.044420,31.235712" in text
    assert "Accuracy: about 12 m" in text and "before the request" not in text     # a fresh fix
    ev = sos.store.get(data["event_id"])
    assert (ev["latitude"], ev["longitude"], ev["location_at"]) == (30.0444196, 31.2357116, clock() - 3)


def test_old_fix_is_labelled_with_its_age(setup):
    api, sos, _, session = setup
    call(api, "POST", "/api/sos", body={"language": "ar", "location": {"latitude": -33.9, "longitude": 18.4,
                                                                        "age_seconds": 300}})
    sos.wait_idle()
    text = session.calls[0]["data"]["text"]
    assert "📍 الموقع: https://maps.google.com/?q=-33.900000,18.400000" in text
    assert "تم تحديد الموقع قبل الطلب بـ 5 دقيقة." in text and "الدقة" not in text


@pytest.mark.parametrize("location", [
    "30,31", {"latitude": 91, "longitude": 0}, {"latitude": 0, "longitude": 181},
    {"latitude": "30", "longitude": "31"}, {"latitude": float("nan"), "longitude": 0},
    {"latitude": True, "longitude": 0}, {"longitude": 31}, {"latitude": 1, "longitude": 1, "age_seconds": 7200},
    {"latitude": 1, "longitude": 1, "age_seconds": -5},
])
def test_bad_location_never_blocks_the_sos(setup, location):
    api, sos, _, session = setup
    status, data = call(api, "POST", "/api/sos", body={"location": location})
    assert status == 202 and data["event"]["location_available"] is False
    sos.wait_idle()
    assert "Location unavailable: the phone could not get a location." in session.calls[0]["data"]["text"]


def test_duplicate_keeps_the_original_location(setup):
    api, sos, _, _ = setup
    first = {"latitude": 10.0, "longitude": 20.0}
    call(api, "POST", "/api/sos", body={"idempotency_key": "loc-00000002", "location": first})
    _, again = call(api, "POST", "/api/sos", body={"idempotency_key": "loc-00000002",
                                                   "location": {"latitude": 50.0, "longitude": 60.0}})
    assert again["outcome"] == "duplicate"
    assert sos.store.get(again["event_id"])["latitude"] == 10.0


def test_retry_with_same_key_returns_original(setup):
    api, sos, _, session = setup
    _, first = call(api, "POST", "/api/sos", body={"idempotency_key": "k-00000002"})
    status, again = call(api, "POST", "/api/sos", body={"idempotency_key": "k-00000002"})
    assert status == 200 and again["outcome"] == "duplicate" and again["event_id"] == first["event_id"]
    sos.wait_idle()
    assert len(session.calls) == 1


def test_cooldown_and_status(setup):
    api, sos, clock, _ = setup
    call(api, "POST", "/api/sos", body={"idempotency_key": "k-00000003"})
    clock.advance(15)
    status, data = call(api, "POST", "/api/sos", body={"idempotency_key": "k-00000004"})
    assert status == 429 and data["error_code"] == "cooldown_active" and data["cooldown_remaining"] == 45
    assert data["event_id"] is None and data["error"]
    sos.wait_idle()
    status, st = call(api, "GET", "/api/sos/status")
    assert status == 200 and st["available"] and st["cooldown_active"] and st["cooldown_remaining"] == 45
    assert st["last_event"]["status"] == "sent" and st["last_event"]["delivery_kind"] == "text_only"
    clock.advance(45)
    assert call(api, "GET", "/api/sos/status")[1]["cooldown_active"] is False


def test_history_paginates_newest_first(setup):
    api, sos, clock, _ = setup
    ids = []
    for i in range(3):
        ids.append(call(api, "POST", "/api/sos", body={"idempotency_key": f"k-1000000{i}"})[1]["event_id"])
        sos.wait_idle()
        clock.advance(60)
    _, page = call(api, "GET", "/api/sos/history", {"limit": "2"})
    assert [e["id"] for e in page["events"]] == ids[::-1][:2] and page["next_cursor"]
    _, page2 = call(api, "GET", "/api/sos/history", {"limit": "2", "before": str(page["next_cursor"])})
    assert [e["id"] for e in page2["events"]] == [ids[0]] and page2["next_cursor"] is None
    event = page["events"][0]
    assert set(event) >= {"id", "created_at", "source", "language", "status", "photo_available",
                          "delivery_kind", "safe_error_message"}
    assert "owner" not in event and "idempotency_key" not in event and "seq" not in event


def test_failed_delivery_is_safe_in_history(tmp_path):
    clock = FakeClock()
    store = SosStore(str(tmp_path / "sos.db"), clock=clock)
    sos = SosService(store=store, telegram=TelegramClient(TOKEN, CHAT, session=FakeSession(
        error(401, f"Unauthorized: token {TOKEN} rejected"))), enabled=True)
    sos.start()
    api = MobileApi(None, code="X", sos=sos)
    call(api, "POST", "/api/sos")
    sos.wait_idle()
    raw = api.handle("GET", "/api/sos/history", {}, {})[2].decode()
    raw += api.handle("GET", "/api/sos/status", {}, {})[2].decode()
    assert TOKEN not in raw and CHAT not in raw and "api.telegram.org" not in raw and str(tmp_path) not in raw
    assert json.loads(api.handle("GET", "/api/sos/history", {}, {})[2])["events"][0]["error_code"] == \
        "invalid_credentials"
    sos.stop()
    store.close()


def test_unconfigured_sos(tmp_path, monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    store = SosStore(str(tmp_path / "sos.db"))
    api = MobileApi(None, code="X", sos=SosService(store=store, enabled=True))
    status, data = call(api, "POST", "/api/sos")
    assert status == 503 and data["error_code"] == "sos_unconfigured" and data["accepted"] is False
    st = call(api, "GET", "/api/sos/status")[1]
    assert st["available"] is False and st["unavailable_reason"] == "sos_unconfigured"
    store.close()


def test_api_without_sos_service():
    api = MobileApi(None, code="X")
    status, data = call(api, "POST", "/api/sos")
    assert status == 503 and data["error_code"] == "sos_not_running"
    assert call(api, "GET", "/api/sos/status")[1]["available"] is False
    assert call(api, "GET", "/api/sos/history")[1] == {"events": [], "next_cursor": None}
    assert call(api, "GET", "/api/faces")[0] == 503                  # faces not installed: no crash


def test_bad_input_is_rejected(setup):
    api = setup[0]
    for body in ({"idempotency_key": "short"}, {"idempotency_key": "bad key!!"}, {"language": "fr"},
                 {"idempotency_key": 12345678}):
        with pytest.raises(ValueError):
            api.handle("POST", "/api/sos", {}, body)
    with pytest.raises(ValueError):
        api.handle("GET", "/api/sos/history", {"limit": "x"}, {})


def test_client_cannot_choose_owner_or_source(setup):
    api, sos, _, _ = setup
    _, data = call(api, "POST", "/api/sos", body={"owner": "someone-else", "source": "voice"})
    assert data["event"]["source"] == "mobile_app"
    assert sos.store.get(data["event_id"])["owner"] == "wearer"


def test_http_requires_pairing_code(setup):
    api = setup[0]
    server = MobileApiServer(api, host="127.0.0.1", port=0)
    server.start()
    base = f"http://127.0.0.1:{server.server.server_address[1]}"
    try:
        for path, method in (("/api/sos", "POST"), ("/api/sos/status", "GET"), ("/api/sos/history", "GET")):
            with pytest.raises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(urllib.request.Request(base + path, method=method, data=b"{}"
                                                              if method == "POST" else None))
            assert e.value.code == 401
        req = urllib.request.Request(base + "/api/sos", method="POST",
                                     data=json.dumps({"idempotency_key": "http-0001"}).encode(),
                                     headers={"Authorization": "Bearer ABCD2345",
                                              "Content-Type": "application/json"})
        resp = urllib.request.urlopen(req)
        assert resp.status == 202 and json.load(resp)["outcome"] == "accepted"
        with pytest.raises(urllib.error.HTTPError) as e:           # second tap, new key: cooldown
            urllib.request.urlopen(urllib.request.Request(
                base + "/api/sos", method="POST", data=json.dumps({"idempotency_key": "http-0002"}).encode(),
                headers={"Authorization": "Bearer ABCD2345"}))
        assert e.value.code == 429 and json.load(e.value)["cooldown_remaining"] == 60
    finally:
        server.stop()


def test_event_detail_restores_state_after_reconnect(setup):
    api, sos, _, _ = setup
    _, accepted = call(api, "POST", "/api/sos", body={"idempotency_key": "k-00000010"})
    assert accepted["accepted"] and accepted["event_id"]
    sos.wait_idle()
    status, data = call(api, "GET", f"/api/sos/events/{accepted['event_id']}")
    assert status == 200 and data["event"]["id"] == accepted["event_id"]
    assert data["event"]["status"] == "sent" and data["event"]["delivery_kind"] == "text_only"
    assert "owner" not in data["event"] and "idempotency_key" not in data["event"]


def test_event_detail_enforces_ownership_and_input(setup):
    api, sos, _, _ = setup
    other = sos.trigger("mobile_app", "en", owner="someone-else")
    sos.wait_idle()
    assert call(api, "GET", f"/api/sos/events/{other.event_id}")[0] == 404   # not this wearer's
    assert call(api, "GET", "/api/sos/events/../../etc/passwd")[0] == 404
    assert call(api, "GET", "/api/sos/events/00000000-0000-0000-0000-000000000000")[0] == 404


def test_status_shows_delivery_failing_without_secrets(setup):
    api, sos, _, session = setup
    session.script.append(error(401, "Unauthorized"))
    call(api, "POST", "/api/sos", body={})
    sos.wait_idle()
    _, st = call(api, "GET", "/api/sos/status")
    assert st["configured"] and st["delivery_failing"]
    assert st["last_event"]["error_code"] == "invalid_credentials"
    blob = json.dumps(st)
    assert TOKEN not in blob and CHAT not in blob and "telegram.org" not in blob


def test_request_lookup_by_key_is_read_only(setup):
    api, sos, _, session = setup
    assert call(api, "GET", "/api/sos/requests/never-sent-01")[0] == 404
    _, first = call(api, "POST", "/api/sos", body={"idempotency_key": "lost-answer-01"})
    sos.wait_idle()
    status, data = call(api, "GET", "/api/sos/requests/lost-answer-01")
    assert status == 200 and data["event"]["id"] == first["event_id"]
    for _ in range(3):
        call(api, "GET", "/api/sos/requests/lost-answer-01")
    assert len(sos.store.history()[0]) == 1 and len(session.calls) == 1     # lookups create nothing
    assert call(api, "GET", "/api/sos/requests/bad key!")[0] == 404
    other = sos.trigger("mobile_app", "en", request_id="other-owner-1", owner="someone-else")
    assert other.accepted and call(api, "GET", "/api/sos/requests/other-owner-1")[0] == 404


# ── Pairing-code rate limit ──


def _get(base, path, code=None, source="127.0.0.1"):
    import http.client
    host, port = base.removeprefix("http://").split(":")
    conn = http.client.HTTPConnection(host, int(port), timeout=5, source_address=(source, 0))
    conn.request("GET", path, headers={"Authorization": f"Bearer {code}"} if code else {})
    resp = conn.getresponse()
    body = json.loads(resp.read() or b"{}")
    conn.close()
    return resp.status, body, resp.getheader("Retry-After")


def test_wrong_codes_are_rate_limited_per_address_and_paired_phone_keeps_access(setup, capsys):
    from basira.api.mobile import AuthLimiter
    api = setup[0]
    server = MobileApiServer(api, host="127.0.0.1", port=0)
    server.start()
    base = f"http://127.0.0.1:{server.server.server_address[1]}"
    try:
        for i in range(AuthLimiter.MAX_FAILURES):                       # attacker on 127.0.0.2
            assert _get(base, "/api/sos/status", f"WRONG{i:03d}", source="127.0.0.2")[0] == 401
        status, body, retry = _get(base, "/api/sos/status", "ABCD2345", source="127.0.0.2")
        assert status == 429 and int(retry) == AuthLimiter.BASE_LOCK   # even the right code is refused
        # The paired phone on another address is unaffected, including SOS itself
        assert _get(base, "/api/sos/status", "ABCD2345")[0] == 200
        req = urllib.request.Request(base + "/api/sos", method="POST",
                                     data=json.dumps({"idempotency_key": "paired-0001"}).encode(),
                                     headers={"Authorization": "Bearer ABCD2345"})
        assert urllib.request.urlopen(req).status == 202
    finally:
        server.stop()
    out = capsys.readouterr().out
    assert "blocked for 30 s" in out and "WRONG" not in out
    assert out.count("ABCD2345") == 1                                  # only the existing startup line


def test_auth_limiter_backs_off_and_forgets_after_success():
    from basira.api.mobile import AuthLimiter
    from sos_fakes import FakeClock
    clock = FakeClock(0.0)
    lim = AuthLimiter(clock=clock)
    for _ in range(4):
        assert lim.failed("a") == 0
    assert lim.failed("a") == 30 and lim.retry_after("a") == 30
    assert lim.retry_after("b") == 0                                   # per address, never global
    clock.advance(30)
    assert lim.retry_after("a") == 0
    for _ in range(5):
        lock = lim.failed("a")
    assert lock == 60                                                  # doubles
    clock.advance(60)
    lim.succeeded("a")
    assert [lim.failed("a") for _ in range(4)] == [0, 0, 0, 0]         # success forgot the history
    clock.advance(61)
    assert lim.failed("a") == 0                                        # failures outside the window reset
    for i in range(AuthLimiter.MAX_TRACKED + 10):                      # memory stays bounded
        lim.failed(f"x{i}")
    assert len(lim._state) <= AuthLimiter.MAX_TRACKED
