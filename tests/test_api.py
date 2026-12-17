"""HTTP API against a real server socket, with the real SOS service in dry-run mode."""

import numpy as np
import pytest
import requests

from basira.api.server import ApiServer
from basira.config import Config
from basira.control.controller import Controller
from basira.services import sos as S

TOKEN = "test-token-123"


class StubCamera:
    connected = True
    last_error = None

    def capture_high_resolution(self):
        return np.zeros((100, 100, 3), np.uint8)

    def get_frame(self):
        return np.zeros((100, 100, 3), np.uint8)


class StubDetector:
    def __init__(self):
        self.recent_alerts = [{"label": "car", "text": "Warning, car, ahead"}]
        self.summaries = 0
        self.reloaded = 0

    def status(self):
        return {"model": "yolo11n", "detection_state": "ACTIVE"}

    def get_boxes(self):
        return [{"label": "car", "conf": 0.9}]

    def diagnostics(self):
        return {"source": {"mode": "LIVE"}, "objects": [{"label": "car", "track_id": 3}],
                "performance": {"latency_p95_ms": float("nan")}}

    def request_scene_summary(self):
        self.summaries += 1

    def reload_faces(self):
        self.reloaded += 1


class StubVoice:
    muted = False

    def __init__(self):
        self.said = []

    def status(self):
        return {"running": True}

    def toggle_mute(self):
        self.muted = not self.muted

    def say(self, en, ar=None, priority="medium"):
        self.said.append((en, priority))

    def read_aloud(self, text, language="en"):
        self.said.append((text, "reading"))


class StubOcr:
    def read(self, image):
        return []


@pytest.fixture
def api(tmp_path):
    sos = S.SosService(S.SosStore(tmp_path / "db.sqlite3"), None)
    sos.start()
    controller = Controller(StubCamera(), StubDetector(), StubVoice(), sos, ocr_reader=StubOcr())
    server = ApiServer(controller, host="127.0.0.1", port=0, token=TOKEN)
    server.start()
    base = f"http://127.0.0.1:{server.port}"
    session = requests.Session()
    session.headers["Authorization"] = f"Bearer {TOKEN}"
    yield base, session, controller
    server.stop()
    controller.close()
    sos.stop()


def test_health_needs_no_token_and_reveals_nothing(api):
    base, _, _ = api
    r = requests.get(f"{base}/health")
    assert r.status_code == 200 and r.json() == {"ok": True}


def test_health_proves_the_token_to_a_challenge_without_revealing_it(api):
    import hashlib
    import hmac
    base, _, _ = api
    challenge = "0123456789abcdef0123456789abcdef"
    body = requests.get(f"{base}/health", params={"challenge": challenge}).json()
    expected = hmac.new(TOKEN.encode(), f"basira-discovery-v1:{challenge}".encode(), hashlib.sha256).hexdigest()
    assert body == {"ok": True, "service": "basira", "proof": expected}
    assert TOKEN not in str(body)
    other = requests.get(f"{base}/health", params={"challenge": "f" * 32}).json()
    assert other["proof"] != expected


@pytest.mark.parametrize("challenge", ["", "short", "G" * 32, "0" * 33, "../../etc"])
def test_health_ignores_a_malformed_challenge(api, challenge):
    base, _, _ = api
    assert requests.get(f"{base}/health", params={"challenge": challenge}).json() == {"ok": True}


def test_status_reports_the_hostname_and_the_server_reports_its_thread(api):
    import socket
    base, session, _ = api
    assert session.get(f"{base}/status").json()["network"] == {"hostname": socket.gethostname()}


def test_api_server_alive_follows_its_thread(tmp_path):
    controller = Controller(StubCamera(), StubDetector(), StubVoice(), None, ocr_reader=StubOcr())
    server = ApiServer(controller, host="127.0.0.1", port=0, token=TOKEN)
    assert server.alive is False
    server.start()
    assert server.alive is True
    server.stop()
    server._thread.join(3)
    assert server.alive is False
    controller.close()


@pytest.mark.parametrize("path", ["/status", "/detections", "/diagnostics", "/sos", "/faces"])
def test_everything_else_requires_the_token(api, path):
    base, _, _ = api
    assert requests.get(base + path).status_code == 401
    assert requests.get(base + path, headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_commands_require_the_token(api):
    base, _, controller = api
    assert requests.post(f"{base}/sos", json={}).status_code == 401
    assert controller.sos.store.list() == []


def test_empty_server_token_locks_everything(tmp_path):
    controller = Controller(StubCamera(), StubDetector(), StubVoice(), None, ocr_reader=StubOcr())
    server = ApiServer(controller, host="127.0.0.1", port=0, token="")
    server.start()
    try:
        r = requests.get(f"http://127.0.0.1:{server.port}/status", headers={"Authorization": "Bearer "})
        assert r.status_code == 401
    finally:
        server.stop()
        controller.close()


def test_status(api):
    base, s, _ = api
    body = s.get(f"{base}/status").json()
    assert body["camera"]["connected"] is True
    assert body["sos"] == {"enabled": True, "dry_run": True}
    assert body["profile"] == Config.PROFILE


def test_detections(api):
    base, s, _ = api
    body = s.get(f"{base}/detections").json()
    assert body["boxes"][0]["label"] == "car" and body["alerts"][0]["label"] == "car"


def test_summary_command(api):
    base, s, controller = api
    assert s.post(f"{base}/commands/summary").json() == {"accepted": True}
    assert controller.detector.summaries == 1


def test_describe_falls_back_to_summary_when_vlm_is_off(api):
    base, s, controller = api
    assert s.post(f"{base}/commands/describe").json() == {"accepted": False}
    assert controller.detector.summaries == 1


def test_mute_toggles(api):
    base, s, _ = api
    assert s.post(f"{base}/commands/mute").json() == {"muted": True}
    assert s.post(f"{base}/commands/mute").json() == {"muted": False}


def test_read_command_speaks_a_result(api):
    base, s, controller = api
    assert s.post(f"{base}/commands/read").json() == {"accepted": True}
    controller._pool.submit(lambda: None).result(timeout=5)
    assert ("No readable text found", "medium") in controller.voice.said


def test_reading_feedback_does_not_cancel_obstacle_alerts(api):
    """Phase 1 review: "Reading" was said at "high", which interrupts and drains queued
    medium obstacle alerts ("Chair, ahead") just because a button was pressed."""
    base, s, controller = api
    s.post(f"{base}/commands/read")
    controller._pool.submit(lambda: None).result(timeout=5)
    assert ("Reading", "medium") in controller.voice.said


def test_unknown_routes(api):
    base, s, _ = api
    assert s.post(f"{base}/commands/selfdestruct").status_code == 404
    assert s.get(f"{base}/nope").status_code == 404


def test_settings_validate(api, monkeypatch):
    base, s, _ = api
    monkeypatch.setattr(Config, "LANGUAGE", "en")
    monkeypatch.setattr(Config, "CONFIDENCE", 0.5)
    monkeypatch.setattr(Config, "VOICE_RATE", "+10%")
    assert s.post(f"{base}/settings", json={"language": "ar", "confidence": 0.6, "voice_rate": "+20%"}).json() == {
        "language": "ar", "confidence": 0.6, "voice_rate": "+20%"}
    assert s.post(f"{base}/settings", json={"language": "klingon"}).status_code == 400
    assert s.post(f"{base}/settings", json={"confidence": "high"}).status_code == 400
    assert s.post(f"{base}/settings", json={"voice_rate": "fast; rm -rf"}).status_code == 400


def test_confidence_is_clamped(api, monkeypatch):
    base, s, _ = api
    monkeypatch.setattr(Config, "CONFIDENCE", 0.5)
    assert s.post(f"{base}/settings", json={"confidence": 0.01}).json()["confidence"] == 0.3


def test_confidence_cannot_be_raised_until_detection_goes_quiet(api, monkeypatch):
    """BUG-014 regression: 0.95 was accepted, which silences almost every warning."""
    base, s, controller = api
    monkeypatch.setattr(Config, "CONFIDENCE", 0.4)
    assert s.post(f"{base}/settings", json={"confidence": 0.95}).json()["confidence"] == 0.6
    assert Config.CONFIDENCE == 0.6


def test_confidence_change_is_announced(api, monkeypatch):
    base, s, controller = api
    monkeypatch.setattr(Config, "CONFIDENCE", 0.4)
    s.post(f"{base}/settings", json={"confidence": 0.5})
    assert ("Detection threshold 50 percent", "medium") in controller.voice.said
    controller.voice.said.clear()
    s.post(f"{base}/settings", json={"confidence": 0.5})      # unchanged: nothing to announce
    assert controller.voice.said == []


def test_bad_bodies(api):
    base, s, _ = api
    assert s.post(f"{base}/settings", data="not json", headers={"Content-Type": "application/json"}).status_code == 400
    assert s.post(f"{base}/settings", json=[1, 2]).status_code == 400
    assert s.post(f"{base}/settings", data=b"x" * 70000).status_code == 413


def test_sos_round_trip_in_dry_run(api):
    base, s, controller = api
    body = s.post(f"{base}/sos", json={"message": "help", "latitude": 30.1, "longitude": 31.2,
                                       "request_id": "r1"}).json()
    assert body["created"] is True and body["event"]["status"] == S.DRY_RUN
    assert ("Emergency alerts are in test mode, nothing was sent", "high") in controller.voice.said
    event = s.get(f"{base}/sos/{body['event']['id']}").json()
    assert event["latitude"] == 30.1 and event["history"][0]["to_status"] == S.DRY_RUN
    listing = s.get(f"{base}/sos").json()
    assert listing["dry_run"] is True and len(listing["events"]) == 1


def test_sos_phone_retry_is_idempotent(api):
    base, s, _ = api
    first = s.post(f"{base}/sos", json={"request_id": "same"}).json()
    second = s.post(f"{base}/sos", json={"request_id": "same"}).json()
    assert second["created"] is False and first["event"]["id"] == second["event"]["id"]


def test_repeat_sos_press_is_still_answered_aloud(api):
    base, s, controller = api
    s.post(f"{base}/sos", json={})
    s.post(f"{base}/sos", json={})
    spoken = [t for t, _ in controller.voice.said if "test mode" in t]
    assert len(spoken) == 2


def test_sos_with_a_malformed_location_is_still_recorded(api):
    """A bad location is dropped, never a reason to refuse the alert (Phase 2: location must
    never block an SOS). It used to be answered with 400, which lost the alert."""
    base, s, _ = api
    response = s.post(f"{base}/sos", json={"latitude": "here"})
    assert response.status_code == 200
    event = response.json()["event"]
    assert event["latitude"] is None and event["location_status"] == "unavailable"


def test_sos_unknown_id(api):
    base, s, _ = api
    assert s.get(f"{base}/sos/doesnotexist").status_code == 404


def test_terminal_sos_cannot_be_cancelled(api):
    base, s, _ = api
    event = s.post(f"{base}/sos", json={}).json()["event"]
    assert s.post(f"{base}/sos/{event['id']}/cancel").status_code == 409


def test_faces_list_and_delete(api, tmp_path, monkeypatch):
    base, s, controller = api
    monkeypatch.setattr(Config, "FACE_DATABASE_DIR", tmp_path)
    (tmp_path / "Ahmed.npz").write_bytes(b"x")
    assert s.get(f"{base}/faces").json() == {"faces": ["Ahmed"]}
    assert s.delete(f"{base}/faces/Ahmed").json() == {"deleted": "Ahmed"}
    assert not (tmp_path / "Ahmed.npz").exists()
    assert controller.detector.reloaded == 1
    assert s.delete(f"{base}/faces/Ahmed").status_code == 404


def test_face_delete_cannot_escape_the_directory(api, tmp_path, monkeypatch):
    base, s, _ = api
    faces = tmp_path / "faces"
    faces.mkdir()
    monkeypatch.setattr(Config, "FACE_DATABASE_DIR", faces)
    (tmp_path / "secret.npz").write_bytes(b"x")
    r = s.delete(f"{base}/faces/..%2Fsecret")
    assert r.status_code in (400, 404)
    assert (tmp_path / "secret.npz").exists()


def test_internal_errors_do_not_leak_details(api, monkeypatch):
    base, s, controller = api
    monkeypatch.setattr(controller, "status", lambda: 1 / 0)
    r = s.get(f"{base}/status")
    assert r.status_code == 500 and r.json() == {"error": "internal error"}


# ── Roadmap 2.3: phone access on a private network, and pairing ─────────────────

from basira.api import server as server_module  # noqa: E402


@pytest.mark.parametrize("address, allowed", [
    ("127.0.0.1", True), ("::1", True),
    ("192.168.100.20", True), ("10.0.0.7", True), ("172.20.1.1", True),
    ("fe80::1", True), ("fd12:3456::1", True), ("::ffff:192.168.1.5", True),
    ("8.8.8.8", False), ("100.64.1.1", False), ("2001:4860::8888", False), ("::ffff:8.8.8.8", False),
    ("not an address", False),
])
def test_only_private_network_clients_are_allowed(address, allowed):
    assert server_module.client_allowed(address) is allowed


def test_public_clients_are_refused_even_with_the_token(api, monkeypatch):
    base, s, _ = api
    monkeypatch.setattr(server_module, "client_allowed", lambda address: False)
    assert requests.get(f"{base}/health").status_code == 403
    assert s.get(f"{base}/status").status_code == 403
    assert requests.post(f"{base}/pair", json={"pin": "123456"}).status_code == 403


@pytest.mark.parametrize("host, bound", [("lan", "0.0.0.0"), ("127.0.0.1", "127.0.0.1"), ("", "127.0.0.1")])
def test_lan_mode_binds_every_interface(host, bound):
    assert server_module.bind_address(host) == bound


def test_config_accepts_lan_and_addresses_only(monkeypatch):
    for value, ok in (("lan", True), ("127.0.0.1", True), ("0.0.0.0", True), ("192.168.1.9", True),
                      ("everywhere", False)):
        monkeypatch.setattr(Config, "API_HOST", value)
        problems = [p for p in Config.validate() if "BASIRA_API_HOST" in p]
        assert (problems == []) is ok, (value, problems)


def start_pairing(base, s):
    r = s.post(f"{base}/pairing/start")
    assert r.status_code == 200, r.text
    return r.json()


def test_pairing_needs_the_token_to_open(api):
    base, _, _ = api
    assert requests.post(f"{base}/pairing/start").status_code == 401


@pytest.fixture
def cors_api(tmp_path):
    """A server with the one Expo Web development origin explicitly enabled."""
    sos = S.SosService(S.SosStore(tmp_path / "db.sqlite3"), None)
    sos.start()
    controller = Controller(StubCamera(), StubDetector(), StubVoice(), sos, ocr_reader=StubOcr())
    server = ApiServer(
        controller, host="127.0.0.1", port=0, token=TOKEN,
        cors_origins=("http://localhost:8081",),
    )
    server.start()
    base = f"http://127.0.0.1:{server.port}"
    session = requests.Session()
    session.headers["Authorization"] = f"Bearer {TOKEN}"
    yield base, session
    server.stop()
    controller.close()
    sos.stop()


def test_cors_preflight_allows_the_configured_expo_web_origin(cors_api):
    base, _ = cors_api
    r = requests.options(f"{base}/pair", headers={
        "Origin": "http://localhost:8081",
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type",
    })
    assert r.status_code == 204
    assert r.headers["Access-Control-Allow-Origin"] == "http://localhost:8081"
    assert set(r.headers["Access-Control-Allow-Methods"].replace(" ", "").split(",")) == {"GET", "POST", "DELETE"}
    assert set(r.headers["Access-Control-Allow-Headers"].replace(" ", "").lower().split(",")) == {"authorization", "content-type"}
    assert r.headers["Vary"] == "Origin"


def test_cors_rejects_untrusted_origin_without_consuming_the_pairing_pin(cors_api):
    base, session = cors_api
    opened = start_pairing(base, session)
    r = requests.options(f"{base}/pair", headers={
        "Origin": "http://attacker.invalid",
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type",
    })
    assert r.status_code == 403 and "Access-Control-Allow-Origin" not in r.headers
    r = requests.post(f"{base}/pair", json={"pin": opened["pin"]}, headers={"Origin": "http://attacker.invalid"})
    assert r.status_code == 403 and "Access-Control-Allow-Origin" not in r.headers
    # The rejected cross-origin request cannot use up a valid, one-time code.
    assert requests.post(
        f"{base}/pair", json={"pin": opened["pin"]}, headers={"Origin": "http://localhost:8081"}
    ).json() == {"token": TOKEN}


def test_cors_actual_pairing_response_is_exposed_only_to_the_configured_origin(cors_api):
    base, session = cors_api
    opened = start_pairing(base, session)
    r = requests.post(
        f"{base}/pair", json={"pin": opened["pin"]}, headers={"Origin": "http://localhost:8081"}
    )
    assert r.status_code == 200 and r.json() == {"token": TOKEN}
    assert r.headers["Access-Control-Allow-Origin"] == "http://localhost:8081"
    assert r.headers["Vary"] == "Origin"


def test_cors_does_not_bypass_bearer_authentication(cors_api):
    base, _ = cors_api
    r = requests.get(f"{base}/status", headers={"Origin": "http://localhost:8081"})
    assert r.status_code == 401
    assert r.headers["Access-Control-Allow-Origin"] == "http://localhost:8081"


def test_pairing_with_the_right_pin_gives_the_token_once(api):
    base, s, _ = api
    opened = start_pairing(base, s)
    assert len(opened["pin"]) == 6 and opened["pin"].isdigit() and opened["expires_in"] > 0
    assert "token" not in opened
    r = requests.post(f"{base}/pair", json={"pin": opened["pin"]})
    assert r.status_code == 200 and r.json() == {"token": TOKEN}
    assert requests.post(f"{base}/pair", json={"pin": opened["pin"]}).status_code == 409   # one phone per PIN


def test_pairing_is_closed_unless_opened(api):
    base, _, _ = api
    assert requests.post(f"{base}/pair", json={"pin": "123456"}).status_code == 409


def test_wrong_pins_close_the_window(api):
    base, s, _ = api
    opened = start_pairing(base, s)
    wrong = "000000" if opened["pin"] != "000000" else "111111"
    for _ in range(server_module.PAIRING_MAX_ATTEMPTS):
        assert requests.post(f"{base}/pair", json={"pin": wrong}).status_code == 403
    assert requests.post(f"{base}/pair", json={"pin": opened["pin"]}).status_code == 409


def test_pairing_window_expires(api, monkeypatch):
    base, s, _ = api
    monkeypatch.setattr(Config, "API_PAIRING_SECONDS", 0.2)
    opened = start_pairing(base, s)
    import time
    time.sleep(0.3)
    assert requests.post(f"{base}/pair", json={"pin": opened["pin"]}).status_code == 409


@pytest.mark.parametrize("body", [{}, {"pin": 123456}, {"pin": "12345"}, {"pin": "abcdef"}])
def test_malformed_pins_are_rejected(api, body):
    base, s, _ = api
    start_pairing(base, s)
    assert requests.post(f"{base}/pair", json=body).status_code == 400


def test_pairing_never_logs_the_pin_or_the_token(api, capsys):
    base, s, _ = api
    opened = start_pairing(base, s)
    requests.post(f"{base}/pair", json={"pin": opened["pin"]})
    out = capsys.readouterr()
    assert TOKEN not in out.out + out.err and opened["pin"] not in out.out + out.err


def test_pair_tool_prints_the_pin_and_address_but_never_the_token(api, monkeypatch, capsys):
    from basira.tools import pair
    base, _, _ = api
    monkeypatch.setattr(Config, "API_TOKEN", TOKEN)
    monkeypatch.setattr(Config, "API_PORT", int(base.rsplit(":", 1)[1]))
    monkeypatch.setattr(pair, "lan_addresses", lambda: ["192.168.100.20"])
    assert pair.main([]) == 0
    out = capsys.readouterr().out
    assert "192.168.100.20" in out and TOKEN not in out
    pin = next(word for word in out.split() if len(word) == 6 and word.isdigit())
    assert requests.post(f"{base}/pair", json={"pin": pin}).json() == {"token": TOKEN}


def test_pair_tool_explains_when_the_service_is_not_running(monkeypatch, capsys):
    from basira.tools import pair
    monkeypatch.setattr(Config, "API_TOKEN", TOKEN)
    monkeypatch.setattr(Config, "API_PORT", 9)          # nothing listens on the discard port
    assert pair.main([]) == 1
    assert "not running" in capsys.readouterr().out


def strict_json(text):
    """Parse the way JavaScript's JSON.parse does: NaN and Infinity are not JSON."""
    import json

    def refuse(token):
        raise ValueError(f"not JSON: {token}")
    return json.loads(text, parse_constant=refuse)


def test_status_is_strict_json_before_any_measurement(api, monkeypatch):
    """Found by the 2.9 contract test: with no samples yet, latency statistics are NaN, and
    json.dumps wrote a bare NaN. The app's response.json() then failed, it treated the status
    as empty, and showed "camera lost" while everything worked."""
    base, s, controller = api
    monkeypatch.setattr(controller, "status", lambda: {
        "voice": {"start_latency_ms": {"median_ms": float("nan"), "fps": float("inf")}},
        "camera": {"connected": True}})
    body = strict_json(s.get(f"{base}/status").text)
    assert body["voice"]["start_latency_ms"] == {"median_ms": None, "fps": None}
    assert body["camera"]["connected"] is True


def test_diagnostics_combine_detector_and_voice_state(api):
    base, session, _ = api
    r = session.get(f"{base}/diagnostics")
    assert r.status_code == 200
    body = r.json()
    assert body["source"] == {"mode": "LIVE"}
    assert body["objects"] == [{"label": "car", "track_id": 3}]
    assert body["performance"]["latency_p95_ms"] is None        # strict JSON, never NaN
    assert body["voice_assistant"] is None                      # no assistant running: not invented
    assert body["voice_output"] == {"running": True}
