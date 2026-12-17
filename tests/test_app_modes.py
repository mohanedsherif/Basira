"""Profiles, config validation, headless control, buttons and the scene-description client."""

import json
import os
import subprocess
import sys
import threading
import time

import numpy as np
import pytest

from basira import env as basira_env
from basira.config import Config
from basira.control import buttons as buttons_module
from basira.control.controller import Controller
from basira.control.headless import HeadlessLoop
from basira.perception.scene_describer import SceneDescriber


@pytest.fixture
def clean_environ(monkeypatch):
    for key in list(os.environ):
        if key.startswith("BASIRA_"):
            monkeypatch.delenv(key)
    return monkeypatch


def project(tmp_path, env_text=None, profiles=None):
    (tmp_path / "config" / "profiles").mkdir(parents=True)
    for name, text in (profiles or {}).items():
        (tmp_path / "config" / "profiles" / f"{name}.env").write_text(text, encoding="utf-8")
    if env_text is not None:
        (tmp_path / ".env").write_text(env_text, encoding="utf-8")
    return tmp_path


def test_parse_env_file(tmp_path):
    f = tmp_path / "x.env"
    f.write_text('# comment\nA=1\nexport B = two\nC="quoted value"\nD=\'single\'\nbad line\nE=a=b\n', encoding="utf-8")
    assert basira_env.parse_env_file(f) == {"A": "1", "B": "two", "C": "quoted value", "D": "single", "E": "a=b"}


def test_missing_env_file_is_fine(tmp_path):
    assert basira_env.parse_env_file(tmp_path / "none") == {}


def test_precedence_real_env_over_dotenv_over_profile(tmp_path, clean_environ):
    root = project(tmp_path, "BASIRA_X=dotenv\nBASIRA_Y=dotenv\n",
                   {"dev": "BASIRA_X=profile\nBASIRA_Y=profile\nBASIRA_Z=profile\n"})
    clean_environ.setenv("BASIRA_X", "real")
    clean_environ.setenv("BASIRA_PROFILE", "dev")
    basira_env.load_environment(root)
    assert (os.environ["BASIRA_X"], os.environ["BASIRA_Y"], os.environ["BASIRA_Z"]) == ("real", "dotenv", "profile")


def test_profile_can_be_chosen_in_dotenv(tmp_path, clean_environ):
    root = project(tmp_path, "BASIRA_PROFILE=simulation\n", {"simulation": "BASIRA_MARK=sim\n"})
    assert basira_env.load_environment(root) == "simulation"
    assert os.environ["BASIRA_MARK"] == "sim"


def test_profile_defaults_to_dev_off_the_pi(tmp_path, clean_environ, monkeypatch):
    monkeypatch.setattr(basira_env, "_running_on_pi", lambda: False)
    assert basira_env.load_environment(project(tmp_path)) == "dev"


def test_profile_defaults_to_pi_on_the_pi(tmp_path, clean_environ, monkeypatch):
    monkeypatch.setattr(basira_env, "_running_on_pi", lambda: True)
    assert basira_env.load_environment(project(tmp_path)) == "pi"


@pytest.mark.parametrize("profile", basira_env.PROFILES)
def test_shipped_profiles_load_and_validate(profile, root):
    code = "import json;from basira.config import Config;print(json.dumps([Config.PROFILE, Config.validate()]))"
    env = {k: v for k, v in os.environ.items() if not k.startswith("BASIRA_")}
    env.update(BASIRA_PROFILE=profile, PYTHONPATH=str(root / "src"), BASIRA_ENV_FILE="none",
               BASIRA_API_TOKEN="x", PYTHONIOENCODING="utf-8")
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == [profile, []]


def test_real_alerts_are_off_by_default(root):
    code = "from basira.config import Config;print(Config.SOS_DRY_RUN)"
    env = {k: v for k, v in os.environ.items() if not k.startswith("BASIRA_")}
    env.update(PYTHONPATH=str(root / "src"), BASIRA_ENV_FILE="none", BASIRA_PROFILE="pi")
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == "True"


@pytest.mark.parametrize("attr,value,needle", [
    ("CAMERA_BACKEND", "kinect", "BASIRA_CAMERA_BACKEND"),
    ("CAMERA_WIDTH", 1, "CAMERA_WIDTH"),
])
def test_validate_catches_camera_mistakes(monkeypatch, attr, value, needle):
    monkeypatch.setattr(Config, attr, value)
    assert any(needle in p for p in Config.validate())


def test_mjpeg_needs_a_url(monkeypatch):
    monkeypatch.setattr(Config, "CAMERA_BACKEND", "mjpeg")
    monkeypatch.setattr(Config, "STREAM_URL", "")
    assert any("BASIRA_STREAM_URL" in p for p in Config.validate())


def test_api_cannot_start_without_a_token(monkeypatch):
    monkeypatch.setattr(Config, "API_ENABLED", True)
    monkeypatch.setattr(Config, "API_TOKEN", "")
    assert any("BASIRA_API_TOKEN" in p for p in Config.validate())


def test_live_sos_needs_credentials(monkeypatch):
    monkeypatch.setattr(Config, "SOS_DRY_RUN", False)
    assert any("TELEGRAM" in p for p in Config.validate())


def test_no_hardcoded_ip_addresses_or_user_paths_in_source(root):
    import re
    pattern = re.compile(r"192\.168\.|C:\\Users|/home/")
    offenders = [str(p) for p in (root / "src").rglob("*.py") if pattern.search(p.read_text(encoding="utf-8"))]
    assert offenders == []


def test_display_is_skipped_without_a_display_server(monkeypatch):
    from basira import app
    monkeypatch.setattr(Config, "DISPLAY", True)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    assert app.display_available() is False


class Cam:
    connected, last_error, fatal, finished = True, None, False, False

    def __init__(self, frame=True):
        self.frame = np.zeros((8, 8, 3), np.uint8) if frame else None

    def get_latest(self, copy=True):
        return self.frame, 1, time.monotonic()


class Det:
    alive = True


class Voice:
    def __init__(self):
        self.said = []

    def say(self, en, ar=None, priority="medium"):
        self.said.append(en)


def test_headless_announces_ready_and_stops_on_request():
    voice, stop = Voice(), threading.Event()
    loop = HeadlessLoop(Cam(), Det(), voice, stop)
    worker = threading.Thread(target=loop.run, daemon=True)
    worker.start()
    time.sleep(1.2)
    stop.set()
    worker.join(3)
    assert not worker.is_alive() and voice.said == ["Smart glasses are ready"]


def test_headless_waits_for_a_camera_instead_of_dying():
    voice = Voice()
    loop = HeadlessLoop(Cam(frame=False), Det(), voice, max_seconds=1.5)
    loop.run()
    assert voice.said == []


def test_headless_stops_on_a_fatal_camera_error():
    cam = Cam()
    cam.fatal, cam.last_error = True, "no picamera2"
    with pytest.raises(RuntimeError, match="no picamera2"):
        HeadlessLoop(cam, Det(), Voice(), max_seconds=3).run()


def test_headless_ends_with_the_recording():
    cam = Cam()
    cam.finished = True
    HeadlessLoop(cam, Det(), Voice(), max_seconds=5).run()


@pytest.mark.skipif(not hasattr(__import__("socket"), "AF_UNIX") or os.name == "nt", reason="unix sockets")
def test_watchdog_is_only_fed_while_the_detector_lives(tmp_path, monkeypatch):
    import socket
    path = str(tmp_path / "notify")
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    sock.bind(path)
    sock.settimeout(3)
    monkeypatch.setenv("NOTIFY_SOCKET", path)
    dead = Det()
    dead.alive = False
    HeadlessLoop(Cam(), dead, Voice(), max_seconds=1.2).run()
    assert sock.recv(64) == b"READY=1"
    sock.settimeout(0.1)
    with pytest.raises(socket.timeout):
        sock.recv(64)


@pytest.mark.parametrize("api_alive, fed", [(True, True), (False, False)])
def test_watchdog_also_needs_every_health_check(monkeypatch, api_alive, fed):
    import basira.control.headless as headless
    sent = []
    monkeypatch.setattr(headless, "notify_systemd", sent.append)
    HeadlessLoop(Cam(), Det(), Voice(), max_seconds=1.2, health_checks=[lambda: api_alive]).run()
    assert sent[0] == "READY=1" and ("WATCHDOG=1" in sent) is fed


class FakeButton:
    created = []

    def __init__(self, pin, bounce_time=None, hold_time=None):
        self.pin, self.hold_time = pin, hold_time
        self.when_pressed = self.when_held = None
        self.closed = False
        FakeButton.created.append(self)

    def close(self):
        self.closed = True


class ActionRecorder:
    def __init__(self):
        self.calls = []

    def request_read(self):
        self.calls.append("read")

    def request_description(self):
        self.calls.append("describe")

    def toggle_mute(self):
        self.calls.append("mute")

    def trigger_sos(self, source):
        self.calls.append(f"sos:{source}")


@pytest.fixture
def fake_gpiozero(monkeypatch):
    import types
    FakeButton.created = []
    module = types.ModuleType("gpiozero")
    module.Button = FakeButton
    monkeypatch.setitem(sys.modules, "gpiozero", module)


def test_buttons_are_off_unless_enabled(monkeypatch, fake_gpiozero):
    monkeypatch.setattr(Config, "GPIO_ENABLED", False)
    assert buttons_module.ButtonPanel(ActionRecorder()).start() is False
    assert FakeButton.created == []


def test_unwired_buttons_are_not_claimed(monkeypatch, fake_gpiozero):
    monkeypatch.setattr(Config, "GPIO_ENABLED", True)
    monkeypatch.setattr(Config, "GPIO_PIN_READ", 17)
    panel = buttons_module.ButtonPanel(ActionRecorder())
    assert panel.start() is True
    assert [b.pin for b in FakeButton.created] == [17]


def test_sos_needs_a_hold_not_a_press(monkeypatch, fake_gpiozero):
    monkeypatch.setattr(Config, "GPIO_ENABLED", True)
    monkeypatch.setattr(Config, "GPIO_PIN_SOS", 22)
    actions = ActionRecorder()
    buttons_module.ButtonPanel(actions).start()
    button = FakeButton.created[0]
    assert button.when_pressed is None and button.hold_time == Config.GPIO_SOS_HOLD
    button.when_held()
    assert actions.calls == ["sos:button"]


def test_buttons_are_released(monkeypatch, fake_gpiozero):
    monkeypatch.setattr(Config, "GPIO_ENABLED", True)
    monkeypatch.setattr(Config, "GPIO_PIN_MUTE", 27)
    panel = buttons_module.ButtonPanel(ActionRecorder())
    panel.start()
    panel.stop()
    assert FakeButton.created[0].closed


def test_missing_gpiozero_is_not_fatal(monkeypatch):
    monkeypatch.setattr(Config, "GPIO_ENABLED", True)
    monkeypatch.setitem(sys.modules, "gpiozero", None)
    assert buttons_module.ButtonPanel(ActionRecorder()).start() is False


class Response:
    def __init__(self, body):
        self.body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self.body


def test_scene_describer_sends_one_downscaled_image(monkeypatch):
    sent = {}

    def post(url, json=None, timeout=None):
        sent.update(url=url, body=json, timeout=timeout)
        return Response({"response": " A corridor. "})

    monkeypatch.setattr("basira.perception.scene_describer.requests.post", post)
    text = SceneDescriber().describe(np.zeros((2000, 3000, 3), np.uint8), "en")
    assert text == "A corridor."
    assert sent["url"].endswith("/api/generate") and sent["body"]["stream"] is False
    import base64
    import cv2
    jpeg = base64.b64decode(sent["body"]["images"][0])
    decoded = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    assert max(decoded.shape) == 768


def test_scene_describer_rejects_an_empty_answer(monkeypatch):
    monkeypatch.setattr("basira.perception.scene_describer.requests.post",
                        lambda *a, **k: Response({"response": "  "}))
    with pytest.raises(RuntimeError):
        SceneDescriber().describe(np.zeros((10, 10, 3), np.uint8))


class Summary:
    def __init__(self):
        self.count = 0

    def request_scene_summary(self):
        self.count += 1


class ReadVoice(Voice):
    def read_aloud(self, text, language="en"):
        self.said.append(("read", text))


class FailingDescriber:
    enabled = True

    def describe(self, frame, language="en"):
        raise ConnectionError("ollama is not running")


class WorkingDescriber:
    enabled = True

    def describe(self, frame, language="en"):
        return "A corridor with a chair on the left."


class FrameCam:
    def get_frame(self):
        return np.zeros((8, 8, 3), np.uint8)


def test_failed_scene_description_falls_back_to_the_summary():
    detector = Summary()
    controller = Controller(FrameCam(), detector, ReadVoice(), describer=FailingDescriber(), ocr_reader=object())
    assert controller.request_description() is True
    controller._pool.submit(lambda: None).result(timeout=5)
    assert detector.count == 1
    controller.close()


def test_scene_description_is_read_aloud():
    voice = ReadVoice()
    controller = Controller(FrameCam(), Summary(), voice, describer=WorkingDescriber(), ocr_reader=object())
    controller.request_description()
    controller._pool.submit(lambda: None).result(timeout=5)
    assert ("read", "A corridor with a chair on the left.") in voice.said
    controller.close()


def test_only_one_slow_task_runs_at_a_time():
    release = threading.Event()

    class SlowDescriber(WorkingDescriber):
        def describe(self, frame, language="en"):
            release.wait(5)
            return "done"

    controller = Controller(FrameCam(), Summary(), ReadVoice(), describer=SlowDescriber(), ocr_reader=object())
    assert controller.request_description() is True
    assert controller.request_description() is False
    release.set()
    controller.close()
