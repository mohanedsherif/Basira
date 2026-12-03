"""Whole-system runs in simulation (Mode B): recorded video through the real model and logic.
Nothing here touches hardware, so none of it says anything about the Raspberry Pi itself."""

import gc
import os
import subprocess
import sys
import time

import cv2
import numpy as np
import psutil
import pytest
import requests

from basira.api.server import ApiServer
from basira.config import Config
from basira.camera.sources import OpenCVCamera
from basira.control.controller import Controller
from basira.perception.detector import DetectorThread
from basira.speech import phrases
from basira.speech.voice import VoiceEngine
from basira.services import sos as S

TOKEN = "e2e-token"


def write_video(path, image, seconds=4, fps=15):
    """A shaky hand-held clip of one still image."""
    frame_h, frame_w = 480, 640
    base = cv2.resize(image, (frame_w + 40, frame_h + 40))
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), fps, (frame_w, frame_h))
    assert writer.isOpened()
    rng = np.random.default_rng(0)
    for _ in range(seconds * fps):
        dx, dy = rng.integers(0, 40, 2)
        writer.write(base[dy:dy + frame_h, dx:dx + frame_w])
    writer.release()
    return path


@pytest.fixture
def clip(tmp_path, bus_image, pt_model):
    return write_video(tmp_path / "street.avi", bus_image)


def wait_for(cond, timeout=30.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def pipeline(clip, tmp_path, monkeypatch, pt_model):
    monkeypatch.setattr(Config, "MODEL_PATH", str(pt_model))
    monkeypatch.setattr(Config, "ENABLE_MODEL_FALLBACK", False)
    monkeypatch.setattr(Config, "CONFIDENCE", 0.4)
    monkeypatch.setattr(Config, "INPUT_SIZE", 320)
    monkeypatch.setattr(Config, "DEVICE", "cpu")
    monkeypatch.setattr(Config, "LANGUAGE", "en")
    monkeypatch.setattr(Config, "TTS_ENGINE", "null")
    monkeypatch.setattr(Config, "AUDIO_OUTPUT", "null")
    monkeypatch.setattr(Config, "AUDIO_CACHE_DIR", str(tmp_path / "audio"))
    voice = VoiceEngine()
    camera = OpenCVCamera(clip, loop=True)
    detector = DetectorThread(camera, voice)
    sos = S.SosService(S.SosStore(tmp_path / "db.sqlite3"), None)
    controller = Controller(camera, detector, voice, sos)
    api = ApiServer(controller, host="127.0.0.1", port=0, token=TOKEN)
    voice.start()
    sos.start()
    camera.start()
    detector.start()
    api.start()
    yield camera, detector, voice, api
    api.stop()
    detector.stop()
    camera.stop()
    controller.close()
    sos.stop()
    voice.stop()


def test_camera_to_announcement(pipeline):
    _, _, voice, _ = pipeline
    assert wait_for(lambda: any("Someone" in t or "bus" in t.lower() for t in voice.spoken_log)), list(voice.spoken_log)
    assert not [t for t in voice.spoken_log if "meters" in t], "no calibration, so no metres"


def test_status_over_the_api_while_running(pipeline):
    _, detector, _, api = pipeline
    assert wait_for(lambda: detector.get_boxes())
    session = requests.Session()
    session.headers["Authorization"] = f"Bearer {TOKEN}"
    base = f"http://127.0.0.1:{api.port}"
    status = session.get(f"{base}/status").json()
    assert status["detector"]["detection_state"] == "ACTIVE"
    assert status["detector"]["distance_mode"] == "direction only"
    labels = {b["label"] for b in session.get(f"{base}/detections").json()["boxes"]}
    assert labels & {"person", "bus"}


def test_scene_summary_on_request(pipeline):
    _, detector, voice, _ = pipeline
    assert wait_for(lambda: detector.get_boxes())
    detector.request_scene_summary()
    # Confirmed objects only ("I can detect a person and a bus."), or the honest "nothing".
    assert wait_for(lambda: any(t.startswith("I can detect") or t == phrases.NOTHING_AHEAD[0]
                                for t in voice.spoken_log))


def test_slow_voice_does_not_slow_detection(pipeline):
    _, detector, voice, _ = pipeline
    assert wait_for(lambda: detector.get_boxes())
    before = detector._monitor.frames_processed
    for i in range(200):
        voice.read_aloud(f"a very long text line {i}")
    time.sleep(1.5)
    assert detector._monitor.frames_processed > before


def test_real_entry_point_runs_headless_and_exits_cleanly(clip, root, tmp_path, pt_model):
    env = {k: v for k, v in os.environ.items() if not k.startswith("BASIRA_")}
    env.update(BASIRA_PROFILE="simulation", BASIRA_ENV_FILE="none", PYTHONPATH=str(root / "src"),
               BASIRA_CAMERA_BACKEND="opencv", BASIRA_CAMERA_SOURCE=str(clip), BASIRA_CAMERA_LOOP="false",
               BASIRA_MODEL_PATH=str(pt_model), BASIRA_RUNTIME_DIR=str(tmp_path / "runtime"),
               BASIRA_DEVICE="cpu", BASIRA_CONFIDENCE="0.4", PYTHONIOENCODING="utf-8")
    done = subprocess.run([sys.executable, "-m", "basira"], env=env, cwd=root, capture_output=True,
                          text=True, encoding="utf-8", timeout=120)
    assert done.returncode == 0, done.stdout[-2000:] + done.stderr[-2000:]
    assert "Mode   : headless" in done.stdout
    assert "Recording finished" in done.stdout and "Stopped." in done.stdout
    assert (tmp_path / "runtime" / "basira.sqlite3").exists()


def test_entry_point_reports_a_broken_configuration(root, tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith("BASIRA_")}
    env.update(BASIRA_PROFILE="simulation", BASIRA_ENV_FILE="none", PYTHONPATH=str(root / "src"),
               BASIRA_CAMERA_BACKEND="kinect", PYTHONIOENCODING="utf-8")
    done = subprocess.run([sys.executable, "-m", "basira"], env=env, cwd=root, capture_output=True,
                          text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 2 and "BASIRA_CAMERA_BACKEND" in done.stdout


def test_entry_point_fails_loudly_without_a_model(root, tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith("BASIRA_")}
    env.update(BASIRA_PROFILE="simulation", BASIRA_ENV_FILE="none", PYTHONPATH=str(root / "src"),
               BASIRA_MODEL_PATH=str(tmp_path / "gone.pt"), BASIRA_ENABLE_MODEL_FALLBACK="false",
               BASIRA_RUNTIME_DIR=str(tmp_path / "runtime"), PYTHONIOENCODING="utf-8")
    done = subprocess.run([sys.executable, "-m", "basira"], env=env, cwd=root, capture_output=True,
                          text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 1 and "OBSTACLE DETECTION UNAVAILABLE" in done.stdout


@pytest.mark.slow
def test_memory_stays_flat_over_many_frames(pipeline):
    _, detector, voice, _ = pipeline
    process = psutil.Process()
    assert wait_for(lambda: detector._monitor.frames_processed >= 30, 60)
    gc.collect()
    start_rss, start_frames = process.memory_info().rss, detector._monitor.frames_processed
    assert wait_for(lambda: detector._monitor.frames_processed >= start_frames + 300, 120)
    gc.collect()
    growth_mb = (process.memory_info().rss - start_rss) / 2**20
    assert growth_mb < 30, f"grew {growth_mb:.1f} MB over 300 frames"
