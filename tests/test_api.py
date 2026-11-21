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


@pytest.mark.parametrize("path", ["/status", "/detections", "/sos", "/faces"])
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


def test_sos_rejects_non_numeric_location(api):
    base, s, _ = api
    assert s.post(f"{base}/sos", json={"latitude": "here"}).status_code == 400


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
