import os
import sys
from pathlib import Path

import pytest

# Mode B for every test: no camera, no speaker, and no real alert can ever leave this machine.
os.environ["BASIRA_PROFILE"] = "simulation"
os.environ["BASIRA_ENV_FILE"] = "none"
os.environ["BASIRA_SOS_DRY_RUN"] = "true"
os.environ["BASIRA_TELEGRAM_BOT_TOKEN"] = ""
os.environ["BASIRA_TELEGRAM_CHAT_ID"] = ""

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts" / "benchmarks"))
sys.path.insert(0, str(ROOT / "scripts" / "deploy"))

from basira.inference.model_manager import prepare_ultralytics_environment  # noqa: E402

prepare_ultralytics_environment(ROOT / ".runtime")

def pytest_configure(config):
    # Keep pytest's tmp_path inside the (gitignored) project runtime dir; the system temp
    # dir is not writable in every sandbox this project is tested from.
    if not config.option.basetemp:
        config.option.basetemp = str(ROOT / ".runtime" / "pytest-tmp")


def pytest_collection_modifyitems(config, items):
    """hardware tests need a real Raspberry Pi; they are skipped, never counted as passed."""
    from basira.utils.performance_monitor import is_raspberry_pi
    if is_raspberry_pi():
        return
    skip = pytest.mark.skip(reason="needs Raspberry Pi hardware")
    for item in items:
        if "hardware" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(autouse=True)
def private_settings_file(tmp_path, monkeypatch):
    """Runtime setting changes are saved to disk; never let a test touch the real file."""
    from basira.config import Config
    monkeypatch.setattr(Config, "SETTINGS_FILE", str(tmp_path / "settings.json"))


@pytest.fixture(autouse=True)
def forbid_telegram(monkeypatch):
    """Tripwire: any test that reaches for the real Telegram API fails loudly."""
    import requests
    real = requests.sessions.Session.request

    def guarded(self, method, url, *args, **kwargs):
        assert "api.telegram.org" not in str(url), "a test tried to send a real Telegram message"
        return real(self, method, url, *args, **kwargs)

    monkeypatch.setattr(requests.sessions.Session, "request", guarded)


PT_MODEL = ROOT / "models" / "yolo11n.pt"
EXPORT_DIR = ROOT / "models" / "exported" / "yolo11n"


@pytest.fixture(scope="session")
def root():
    return ROOT


@pytest.fixture(scope="session")
def pt_model():
    if not PT_MODEL.is_file():
        pytest.skip("models/yolo11n.pt not present")
    return PT_MODEL


@pytest.fixture(scope="session")
def bus_image():
    """Ultralytics' bundled street photo (people + bus): stable, licence-cleared test input."""
    import cv2
    from ultralytics.utils import ASSETS
    img = cv2.imread(str(ASSETS / "bus.jpg"))
    assert img is not None
    return img


def exported_artifacts():
    if not EXPORT_DIR.is_dir():
        return []
    found = sorted(EXPORT_DIR.glob("*.onnx")) + sorted(EXPORT_DIR.glob("*_ncnn_model")) \
        + sorted(EXPORT_DIR.glob("*.tflite"))
    return found
