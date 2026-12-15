"""The real mobile client (mobile/src/api.js, run by Node) against the real API server."""

import shutil
import subprocess
import time
from pathlib import Path

import pytest

from basira.api.server import ApiServer
from basira.config import Config
from basira.control.controller import Controller
from basira.perception.detector import DetectorThread
from basira.services import sos as S
from test_api import StubCamera, StubDetector, StubOcr, StubVoice

NODE = shutil.which("node")


class FullBoxDetector(StubDetector):
    """Boxes exactly as DetectorThread._process_frame builds them."""

    def get_boxes(self):
        return [{"label": "car", "conf": 0.9, "priority": "danger", "coords": (1, 2, 3, 4), "dist": None,
                 "direction": "ahead", "color_en": None, "emotion_en": None, "name_en": None}]

    def preview_source(self):
        """A real frame and the boxes of that frame, as DetectorThread.preview_source gives them."""
        import numpy as np
        frame = np.full((480, 640, 3), 90, np.uint8)
        objects = [DetectorThread.object_view(b) for b in self.get_boxes()]
        return frame, 5, objects, {"frame_id": 5, "width": 640, "height": 480, "processed_at": time.time()}


MOBILE = Path(__file__).resolve().parents[1] / "mobile"


def real_voice(tmp_path, monkeypatch):
    """The real VoiceEngine (not started), so the status fields the app reads are the real ones."""
    from basira.speech.voice import VoiceEngine
    monkeypatch.setattr(Config, "AUDIO_CACHE_DIR", str(tmp_path / "audio"))
    return VoiceEngine()


pytestmark = pytest.mark.skipif(NODE is None or not MOBILE.is_dir(), reason="Node.js or mobile/ is not here")


def test_mobile_unit_tests(root):
    done = subprocess.run([NODE, "--test", "tests/api.test.mjs", "tests/connection.test.mjs", "tests/credentials.test.mjs", "tests/voice.test.mjs", "tests/ocr.test.mjs", "tests/preview.test.mjs"], cwd=root / "mobile",
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr


def test_mobile_client_against_the_real_server(root, tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "LANGUAGE", "en")
    monkeypatch.setattr(Config, "FACE_DATABASE_DIR", tmp_path)
    monkeypatch.setattr(Config, "PREVIEW_ENABLED", True)     # opt-in on the glasses
    sos = S.SosService(S.SosStore(tmp_path / "db.sqlite3"), None)
    sos.start()
    controller = Controller(StubCamera(), FullBoxDetector(), real_voice(tmp_path, monkeypatch), sos, ocr_reader=StubOcr())
    server = ApiServer(controller, host="127.0.0.1", port=0, token="contract-token")
    server.start()
    try:
        done = subprocess.run(
            [NODE, "tests/contract.mjs", f"http://127.0.0.1:{server.port}", "contract-token"],
            cwd=root / "mobile", capture_output=True, text=True, encoding="utf-8", timeout=60)
    finally:
        server.stop()
        controller.close()
        sos.stop()
    assert done.returncode == 0, done.stdout + done.stderr
    assert "CONTRACT OK" in done.stdout
