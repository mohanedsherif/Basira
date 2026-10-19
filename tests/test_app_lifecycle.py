"""
The real application lifecycle (app.main) with fake camera, detector, audio and Telegram
transport: SOS registration, trigger routing, worker startup, recovery, shutdown.
The SOS service, store, worker, mobile HTTP server and headless loop are the real ones.
"""

import json
import socket
import threading
import time
import urllib.error
import urllib.request

import numpy as np
import pytest

import basira.api.mobile as mobile_mod
import basira.app as app
import basira.ui.headless as headless
from basira.config import Config
from basira.sos.store import SosStore
from sos_fakes import CHAT, TOKEN, FakeClock, FakeSession, FakeTimer


class FakeVoiceEngine:
    def __init__(self):
        self.said, self.started, self.stopped = [], False, False

    def start(self):  self.started = True
    def stop(self):   self.stopped = True
    def is_busy(self): return False
    def wait_until_idle(self, timeout=10): return True
    def say(self, en, ar=None, priority="medium"): self.said.append(en)
    def say_lang(self, text, lang, priority="high", fallback=None, keep=False): self.said.append(text)


class FakeStream:
    def __init__(self):
        self.frame = np.full((480, 640, 3), 80, np.uint8)
        self.started = self.stopped = False

    def start(self): self.started = True
    def stop(self):  self.stopped = True
    def get_frame(self): return self.frame
    def get_frame_with_time(self): return self.frame.copy(), time.monotonic()


class FakeDetector:
    def __init__(self, stream, voice):
        self.started = self.stopped = False

    def start(self): self.started = True
    def stop(self):  self.stopped = True
    def request_scene_summary(self): pass


def workers():
    return [t for t in threading.enumerate() if t.name == "sos-worker" and t.is_alive()]


def wait_for(cond, timeout=5):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Everything app.main() builds, with fakes at the hardware and network edges."""
    stream, fakes, servers, loops = FakeStream(), {}, [], []
    session = FakeSession()
    monkeypatch.setattr(app, "VoiceEngine", lambda: fakes.setdefault("voice", FakeVoiceEngine()))
    monkeypatch.setattr(app, "make_frame_source", lambda: stream)
    monkeypatch.setattr(app, "DetectorThread",
                        lambda s, v, obstacles=None: fakes.setdefault("detect", FakeDetector(s, v)))
    monkeypatch.setattr("basira.sos.telegram.requests.Session", lambda: session)
    monkeypatch.setattr(headless.signal, "signal", lambda *a: None)        # keep pytest's handlers
    for name, value in {"HEADLESS": True, "ASSISTANT_ENABLED": False, "OMI_ENABLED": False,
                        "BUTTON_GPIO": None, "OBSTACLE_WARNING": False,
                        "SOS_ENABLED": True, "MOBILE_API_ENABLED": True,
                        "MOBILE_API_HOST": "127.0.0.1", "MOBILE_API_PORT": 0,
                        "MOBILE_API_CODE_PATH": str(tmp_path / "code.txt"),
                        "SOS_DB_PATH": str(tmp_path / "sos.db")}.items():
        monkeypatch.setattr(Config, name, value)
    (tmp_path / "code.txt").write_text("PAIR2345")

    class RecordingServer(mobile_mod.MobileApiServer):
        def start(self):
            super().start()
            servers.append(self)
    monkeypatch.setattr(mobile_mod, "MobileApiServer", RecordingServer)

    class ScriptedLoop(headless.HeadlessLoop):
        """The real headless loop; a scenario thread drives it and then quits."""
        scenario = None

        def run(self):
            loops.append(self)
            def drive():
                try:
                    ScriptedLoop.scenario(self)
                finally:
                    self._stop.set()
            threading.Thread(target=drive, daemon=True).start()
            super().run()
    monkeypatch.setattr(headless, "HeadlessLoop", ScriptedLoop)
    return {"stream": stream, "fakes": fakes, "servers": servers, "loops": loops,
            "session": session, "Loop": ScriptedLoop, "tmp": tmp_path}


def post_sos(server, key):
    port = server.server.server_address[1]
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/sos", method="POST",
                                 data=json.dumps({"idempotency_key": key}).encode(),
                                 headers={"Authorization": "Bearer PAIR2345"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def test_full_lifecycle_registers_routes_recovers_and_shuts_down(world, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", CHAT)
    # An SOS accepted 70 s ago by a Basira process that stopped before sending it
    old = SosStore(Config.SOS_DB_PATH, clock=lambda: time.time() - 70, mono=lambda: time.monotonic() - 70)
    _, orphan, _ = old.accept("voice", "en", 60)
    old.close()
    seen = {}

    def scenario(loop):
        session = world["session"]
        seen["recovered"] = wait_for(lambda: len(session.calls) == 1)          # recovery sent it
        seen["workers_running"] = len(workers())
        seen["registered"] = loop.sos is not None and loop.sos.running
        # GPIO long press, through the loop's own button logic (fake clock/timer, no gpiozero)
        FakeTimer.created.clear()
        clock = FakeClock(0.0)
        button = loop.button_detector(clock=clock, timer_factory=FakeTimer)
        button.press()
        clock.advance(2.0)
        FakeTimer.created[-1].fire()
        button.release()
        seen["gpio_sent"] = wait_for(lambda: len(session.calls) == 2)
        # Mobile app, through the real HTTP server: same service, same cooldown
        seen["mobile"] = post_sos(world["servers"][0], "lifecycle-0001")
        loop.sos.start()                                                        # a second start is a no-op
        seen["workers_after_restart_call"] = len(workers())

    world["Loop"].scenario = scenario
    app.main()

    assert seen["recovered"] and seen["registered"] and seen["gpio_sent"]
    assert seen["workers_running"] == 1 and seen["workers_after_restart_call"] == 1
    status, body = seen["mobile"]
    assert status == 429 and body["error_code"] == "cooldown_active"          # cross-source cooldown
    session = world["session"]
    assert len(session.calls) == 2                                            # orphan + GPIO, nothing else
    assert session.calls[0]["method"] == "sendPhoto"                          # fake camera frame was used
    store = SosStore(Config.SOS_DB_PATH)
    events, _ = store.history()
    store.close()
    assert [(e["source"], e["status"]) for e in events] == [("gpio_button", "sent"), ("voice", "sent")]
    assert events[1]["id"] == orphan["id"]
    # Shutdown: worker gone, HTTP server closed, components stopped
    assert workers() == []
    port = world["servers"][0].server.server_address[1]
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=1)
    fakes = world["fakes"]
    assert world["stream"].stopped and fakes["detect"].stopped and fakes["voice"].stopped


def test_missing_credentials_leave_the_rest_of_basira_running(world, monkeypatch, capsys):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    seen = {}

    def scenario(loop):
        seen["status"] = loop.sos.status()
        seen["trigger"] = loop.sos.trigger("gpio_button").to_dict()
        seen["mobile"] = post_sos(world["servers"][0], "nocreds-0001")
        seen["camera_running"] = world["stream"].started and world["fakes"]["detect"].started

    world["Loop"].scenario = scenario
    app.main()                                                                # returns normally

    assert seen["status"]["available"] is False and seen["status"]["unavailable_reason"] == "sos_unconfigured"
    assert seen["trigger"]["error_code"] == "sos_unconfigured"
    assert seen["mobile"][0] == 503 and seen["mobile"][1]["error_code"] == "sos_unconfigured"
    assert seen["camera_running"] and world["session"].calls == []
    assert "Help requests are not set up. Please contact your caregiver another way." in world["fakes"]["voice"].said
    assert "Smart glasses are ready" in world["fakes"]["voice"].said         # the rest still started
    assert workers() == []
    assert "TELEGRAM_BOT_TOKEN is not set" in capsys.readouterr().out


def test_partial_startup_failure_still_cleans_every_constructed_component(world, monkeypatch):
    def fail_start():
        raise RuntimeError("detector startup failed")

    # The camera starts first; a failure in the next component must still stop
    # the camera, detector, voice object, SOS store/server objects, and assistant.
    monkeypatch.setattr(world["fakes"].setdefault(
        "detect", FakeDetector(world["stream"], world["fakes"].setdefault("voice", FakeVoiceEngine()))),
        "start", fail_start)
    with pytest.raises(RuntimeError, match="detector startup failed"):
        app.main()
    assert world["stream"].stopped
    assert world["fakes"]["detect"].stopped
    assert world["fakes"]["voice"].stopped
    assert workers() == []
