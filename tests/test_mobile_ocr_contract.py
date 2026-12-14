"""The app's OCR worker and Read Text flow (mobile/src/ocr.js, run by Node) against the real API
server in mobile mode. The phone's OCR engine is a scripted stand-in: this proves the wire
protocol and the job lifecycle end to end, not the accuracy of any real OCR engine."""

import shutil
import subprocess
from pathlib import Path

import pytest

from basira.api.server import ApiServer
from basira.config import Config
from basira.control.controller import Controller
from test_mobile_ocr import NeverOcr, RecordingVoice, StubCamera, StubDetector

NODE = shutil.which("node")
MOBILE = Path(__file__).resolve().parents[1] / "mobile"
pytestmark = pytest.mark.skipif(NODE is None or not MOBILE.is_dir(), reason="Node.js or mobile/ is not here")


def test_mobile_ocr_worker_against_the_real_server(monkeypatch):
    monkeypatch.setattr(Config, "OCR_ENABLED", True)
    monkeypatch.setattr(Config, "OCR_PROVIDER", "mobile")
    monkeypatch.setattr(Config, "OCR_ALLOW_CLOUD", False)
    voice = RecordingVoice()
    controller = Controller(StubCamera(), StubDetector(), voice, None, ocr_reader=NeverOcr())
    server = ApiServer(controller, host="127.0.0.1", port=0, token="ocr-contract")
    server.start()
    try:
        done = subprocess.run([NODE, "tests/ocr_contract.mjs", f"http://127.0.0.1:{server.port}", "ocr-contract"],
                              cwd=MOBILE, capture_output=True, text=True, encoding="utf-8", timeout=90)
    finally:
        server.stop()
        controller.close()
    assert done.returncode == 0, done.stdout + done.stderr
    assert "OCR CONTRACT OK" in done.stdout
    # Spoken once automatically, once more on the explicit repeat request; never otherwise.
    assert voice.read == [("Platform 3", "en"), ("رصيف ٣", "ar")] * 2
