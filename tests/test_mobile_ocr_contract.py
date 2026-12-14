"""The app's OCR worker and Read Text flow (mobile/src/ocr.js, run by Node) against the real API
server in mobile_cloud mode, with a reading service:

* a minimal stand-in service started by the Node script (always), and
* the REAL backend (cloud/ocr_backend) with only OpenAI replaced by a stand-in, when that
  backend's own venv exists (cloud/ocr_backend/.venv): glasses -> phone -> backend -> phone ->
  glasses -> speech, every hop real except the model.

This proves the wire protocol and the job lifecycle end to end; it says nothing about the accuracy
of any real OCR model, and the camera is a stub (no IMX708, no Pi).
"""

import shutil
import socket
import subprocess
import time
from pathlib import Path

import pytest

from basira.api.server import ApiServer
from basira.config import Config
from basira.control.controller import Controller
from test_cloud_ocr import BurstStub
from test_mobile_ocr import NeverOcr, RecordingVoice, StubDetector

NODE = shutil.which("node")
ROOT = Path(__file__).resolve().parents[1]
MOBILE = ROOT / "mobile"
BACKEND = ROOT / "cloud" / "ocr_backend"
BACKEND_PYTHON = next((p for p in (BACKEND / ".venv" / "Scripts" / "python.exe", BACKEND / ".venv" / "bin" / "python")
                       if p.exists()), None)
pytestmark = pytest.mark.skipif(NODE is None or not MOBILE.is_dir(), reason="Node.js or mobile/ is not here")


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _run_contract(monkeypatch, extra_args=()):
    monkeypatch.setattr(Config, "OCR_ENABLED", True)
    monkeypatch.setattr(Config, "OCR_PROVIDER", "mobile_cloud")
    monkeypatch.setattr(Config, "OCR_CAPTURE_INTERVAL_MS", 100)
    voice = RecordingVoice()
    controller = Controller(BurstStub(), StubDetector(), voice, None, ocr_reader=NeverOcr())
    server = ApiServer(controller, host="127.0.0.1", port=0, token="ocr-contract")
    server.start()
    try:
        done = subprocess.run([NODE, "tests/ocr_contract.mjs", f"http://127.0.0.1:{server.port}", "ocr-contract",
                               *extra_args], cwd=MOBILE, capture_output=True, text=True, encoding="utf-8", timeout=120)
    finally:
        server.stop()
        controller.close()
    assert done.returncode == 0, done.stdout + done.stderr
    assert "OCR CONTRACT OK" in done.stdout
    # Spoken once automatically, once more on the explicit repeat request; never otherwise.
    assert voice.read == [("Platform 3", "en"), ("رصيف ٣", "ar")] * 2
    return voice


def test_mobile_worker_with_a_stand_in_service(monkeypatch):
    _run_contract(monkeypatch)


@pytest.mark.skipif(BACKEND_PYTHON is None, reason="cloud/ocr_backend/.venv is not installed")
def test_glasses_phone_and_real_backend_end_to_end(monkeypatch):
    port, token = _free_port(), "e2e-phone-token-0123456789abcdef"
    backend = subprocess.Popen([str(BACKEND_PYTHON), "tests/serve_with_fake_openai.py", str(port), token],
                               cwd=BACKEND, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        voice = _run_contract(monkeypatch, (f"http://127.0.0.1:{port}", token))
        # The failed second reading (wrong service token) was announced, never read out.
        assert not [t for t, _ in voice.read if "Platform" not in t and "رصيف" not in t]
    finally:
        backend.terminate()
        backend.wait(timeout=10)
