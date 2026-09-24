import json
import time
import urllib.request

import pytest

from basira.assistant.memory import Memory
from basira.omi.app_server import BasiraOmiApp, OmiAppServer


class FakeDetector:
    def get_boxes(self):
        return [{"label": "car", "direction": "on your left", "dist": 4.5, "color_en": "red"}]


class FakeVoice:
    def __init__(self):
        self.said = []

    def say_raw(self, text, voice, priority="high"):
        self.said.append((text, voice))


@pytest.fixture
def app(tmp_path):
    m = Memory(str(tmp_path / "m.db"))
    now = time.time()
    m.add("scene", "A kitchen with a white fridge", ts=now - 300)
    m.add("read", "Pharmacy open until 10 pm", ts=now - 60)
    yield BasiraOmiApp(m, FakeDetector(), FakeVoice(), uid="u1")
    m.close()


def call(app, path, **params):
    return app.handle(path, {"uid": "u1", "app_id": "a", "tool_name": "t", **params})


def test_wrong_uid_is_refused(app):
    status, body = app.handle("/tools/today", {"uid": "someone-else"})
    assert status == 403 and "error" in body


def test_recent_and_today(app):
    status, body = call(app, "/tools/recent", minutes=10)
    assert status == 200 and "Pharmacy" in body["result"] and "kitchen" in body["result"]
    assert "Pharmacy" in call(app, "/tools/today")[1]["result"]


def test_search(app):
    assert "Pharmacy" in call(app, "/tools/search", query="pharmacy hours")[1]["result"]
    assert "no memory" in call(app, "/tools/search", query="zebra")[1]["result"]
    assert call(app, "/tools/search")[0] == 400


def test_current_view(app):
    result = call(app, "/tools/current")[1]["result"]
    assert "red car on your left about 4.5 m away" in result
    assert "kitchen" in result


def test_speak_picks_voice_by_script(app):
    from basira.config import Config
    assert call(app, "/tools/speak", message="Lunch is ready")[0] == 200
    assert call(app, "/tools/speak", message="الغدا جاهز")[0] == 200
    assert app.voice.said == [("Lunch is ready", Config.VOICE_EN), ("الغدا جاهز", Config.VOICE_AR)]


def test_http_server_roundtrip(app):
    server = OmiAppServer(app, host="127.0.0.1", port=0)
    server.start()
    port = server.server.server_address[1]
    try:
        manifest = json.load(urllib.request.urlopen(
            f"http://127.0.0.1:{port}/.well-known/omi-tools.json"))
        assert {t["name"] for t in manifest["tools"]} >= {"basira_search_memory", "basira_speak"}
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/tools/search",
            data=json.dumps({"uid": "u1", "query": "pharmacy"}).encode(),
            headers={"Content-Type": "application/json"})
        assert "Pharmacy" in json.load(urllib.request.urlopen(req))["result"]
    finally:
        server.stop()
