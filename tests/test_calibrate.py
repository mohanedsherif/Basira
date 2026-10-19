"""
tools/calibrate.py: --help without hardware, the configured camera abstraction (picamera
and MJPEG, mocked), input / result validation, and safe saving + loading of calibration.
No real camera or Raspberry Pi is used.
"""

import json
import os

import numpy as np
import pytest

from basira import camera as camera_pkg
from basira import config as config_mod
from basira.config import Config
from basira.tools import calibrate as cal


class FakeCamera:
    """Frame source with the PiCameraSource / StreamerThread interface."""

    def __init__(self, frames=None, h=480):
        self.frames, self.h, self.served = frames, h, 0      # frames None = a live stream
        self.started = self.stopped = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def get_frame_with_id(self):
        if self.frames is not None and self.served >= self.frames:
            return None, -1
        self.served += 1
        return np.zeros((self.h, 640, 3), np.uint8), self.served


def no_camera(*_a, **_k):
    raise AssertionError("camera opened")


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "CALIBRATION_PATH", str(tmp_path / "calibration.json"))
    monkeypatch.setattr(Config, "FRAME_SOURCE", Config.FRAME_SOURCE)
    monkeypatch.setattr(Config, "STREAM_URL", Config.STREAM_URL)
    monkeypatch.setattr(Config, "FOCAL_LENGTH", Config.FOCAL_LENGTH)
    monkeypatch.setattr(Config, "DEPTH_SCALE", Config.DEPTH_SCALE)
    monkeypatch.setattr(Config, "DISTANCE_CALIBRATED", False)
    return tmp_path


# â”€â”€ CLI without hardware â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def test_help_works_without_any_camera(capsys):
    with pytest.raises(SystemExit) as e:
        cal.main(["--help"], camera_factory=no_camera)
    assert e.value.code == 0
    out = capsys.readouterr().out
    assert "--source" in out and "picamera" in out and "--save" in out


def test_help_also_works_as_a_module_subprocess():
    import subprocess
    import sys
    r = subprocess.run([sys.executable, "-m", "basira.tools.calibrate", "--help"],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0 and "depth" in r.stdout


def test_box_px_needs_no_camera(capsys):
    assert cal.main(["--box-px", "340"], camera_factory=no_camera) == 0
    assert "FOCAL_LENGTH = 400" in capsys.readouterr().out           # 340 * 200 / 170


# â”€â”€ Camera selection reuses basira.camera â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def test_open_camera_picamera_uses_the_pi_camera_source(monkeypatch):
    made = []
    monkeypatch.setattr(camera_pkg, "PiCameraSource", lambda: made.append("pi") or FakeCamera())
    monkeypatch.setattr(camera_pkg, "StreamerThread", no_camera)
    assert isinstance(cal.open_camera("picamera"), FakeCamera) and made == ["pi"]


def test_open_camera_mjpeg_uses_the_stream_and_url(monkeypatch):
    urls = []
    monkeypatch.setattr(camera_pkg, "StreamerThread", lambda url: urls.append(url) or FakeCamera())
    monkeypatch.setattr(camera_pkg, "PiCameraSource", no_camera)
    cal.open_camera("mjpeg", "http://10.0.0.9:81/stream")
    assert urls == ["http://10.0.0.9:81/stream"]


def test_open_camera_defaults_to_the_configured_source(monkeypatch):
    monkeypatch.setattr(Config, "FRAME_SOURCE", "picamera")
    monkeypatch.setattr(camera_pkg, "PiCameraSource", FakeCamera)
    monkeypatch.setattr(camera_pkg, "StreamerThread", no_camera)
    assert isinstance(cal.open_camera(), FakeCamera)


def test_grab_frames_collects_distinct_frames_and_stops_the_camera():
    cam = FakeCamera(frames=5)
    frames = cal.grab_frames(cam, 3, interval=0, sleep=lambda s: None)
    assert len(frames) == 3 and cam.started and cam.stopped


def test_grab_frames_times_out_and_still_stops():
    cam, t = FakeCamera(frames=0), [0.0]
    def clock():
        t[0] += 1
        return t[0]
    assert cal.grab_frames(cam, 2, timeout=5, clock=clock, sleep=lambda s: None) == [] and cam.stopped


# â”€â”€ Focal / depth with the selected (mock) camera â”€â”€â”€â”€â”€

def test_auto_focal_with_mock_picamera(capsys, isolated):
    heights = iter([300, 310, 305])
    rc = cal.main(["--auto", "--samples", "3", "--source", "picamera", "--save"],
                  camera_factory=lambda s, u: FakeCamera(), measure=lambda f: next(heights))
    assert rc == 0
    saved = json.loads((isolated / "calibration.json").read_text())
    assert saved["FOCAL_LENGTH"] == round(305 * 200 / 170) and saved["frame_source"] == "picamera"


def test_depth_with_mock_camera_and_estimator(isolated):
    class Est:
        def infer(self, frame):
            return np.full((256, 256), 1000.0, np.float32)     # 1 / value at scale 1
    assert cal.main(["depth", "1.5", "--samples", "3", "--save"],
                    camera_factory=lambda s, u: FakeCamera(), estimator=Est()) == 0
    assert json.loads((isolated / "calibration.json").read_text())["DEPTH_SCALE"] == 1500


def test_no_frames_fails_cleanly_and_saves_nothing(capsys, isolated):
    rc = cal.main(["depth", "--save"], camera_factory=lambda s, u: FakeCamera(frames=0),
                  estimator=object())
    assert rc == 1 and "Nothing was saved" in capsys.readouterr().out
    assert not (isolated / "calibration.json").exists()


# â”€â”€ Validation â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

@pytest.mark.parametrize("box_px,dist,height,frame_h", [
    (5, 2.0, 170, None),            # too small to measure
    (500, 2.0, 170, 480),           # taller than the frame: person cut off
    (300, 0.0, 170, None),          # distance zero
    (300, -2.0, 170, None),
    (300, 50.0, 170, None),         # unrealistic distance
    (300, 2.0, 5, None),            # unrealistic height
    (300, float("nan"), 170, None),
    (25, 0.3, 250, None),           # result outside the focal range
])
def test_invalid_focal_inputs_are_rejected(box_px, dist, height, frame_h):
    with pytest.raises(cal.CalibrationError):
        cal.focal_from_box(box_px, dist, height, frame_h)


def test_invalid_depth_samples_are_rejected():
    for scales in ([1500, 1500], [1500, float("inf"), 1500], [1500, -3, 1500], [1000, 1500, 2000]):
        with pytest.raises(cal.CalibrationError):
            cal.depth_scale_from_samples(scales)
    assert cal.depth_scale_from_samples([1480, 1500, 1520]) == 1500


def test_invalid_cli_values_fail_without_saving(isolated):
    assert cal.main(["--box-px", "5", "--save"], camera_factory=no_camera) == 1
    assert cal.main(["--box-px", "300", "--height-cm", "0", "--save"], camera_factory=no_camera) == 1
    assert cal.main(["depth", "--samples", "0"], camera_factory=no_camera) == 1
    assert not (isolated / "calibration.json").exists()


# â”€â”€ Saving and loading â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def test_save_merges_atomically_and_refuses_bad_values(isolated):
    path = isolated / "calibration.json"
    cal.save_calibration({"FOCAL_LENGTH": 620})
    cal.save_calibration({"DEPTH_SCALE": 1400})
    data = json.loads(path.read_text())
    assert data["FOCAL_LENGTH"] == 620 and data["DEPTH_SCALE"] == 1400
    assert not os.path.exists(f"{path}.tmp")
    with pytest.raises(cal.CalibrationError):
        cal.save_calibration({"FOCAL_LENGTH": -1})
    with pytest.raises(cal.CalibrationError):
        cal.save_calibration({"EVIL": 1})
    assert json.loads(path.read_text())["FOCAL_LENGTH"] == 620       # untouched by the refusals


def test_load_applies_valid_values_and_marks_calibrated(isolated):
    path = isolated / "calibration.json"
    path.write_text(json.dumps({"FOCAL_LENGTH": 640, "DEPTH_SCALE": 1300}))
    assert config_mod.load_calibration(str(path)) == {"FOCAL_LENGTH": 640, "DEPTH_SCALE": 1300}
    assert Config.FOCAL_LENGTH == 640 and Config.DEPTH_SCALE == 1300 and Config.DISTANCE_CALIBRATED


def test_load_ignores_corrupt_or_out_of_range_files(isolated, capsys):
    path = isolated / "calibration.json"
    before = Config.FOCAL_LENGTH
    path.write_text("{not json")
    assert config_mod.load_calibration(str(path)) == {}
    path.write_text(json.dumps({"FOCAL_LENGTH": 99999, "DEPTH_SCALE": "big"}))
    assert config_mod.load_calibration(str(path)) == {}
    assert Config.FOCAL_LENGTH == before and not Config.DISTANCE_CALIBRATED
    assert "Ignoring" in capsys.readouterr().out
    assert config_mod.load_calibration(str(isolated / "missing.json")) == {}
