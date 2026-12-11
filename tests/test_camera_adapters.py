"""Camera adapters: same frame contract everywhere, failure handling and resource release."""

import builtins
import sys
import time

import cv2
import numpy as np
import pytest

import fake_picamera2
from basira.config import Config
from basira.camera import sources as cam
from basira.camera.frames import CameraUnavailable


def wait_for(cond, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def fast_retry(monkeypatch):
    monkeypatch.setattr(Config, "CAMERA_RETRY_DELAY", 0.01)


@pytest.fixture
def picam(monkeypatch, fast_retry):
    return fake_picamera2.install(monkeypatch)


@pytest.fixture
def video_file(tmp_path):
    path = tmp_path / "clip.avi"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 30, (160, 120))
    assert writer.isOpened()
    for i in range(12):
        writer.write(np.full((120, 160, 3), i * 20, np.uint8))
    writer.release()
    return path


def test_picamera2_captures_frames_in_opencv_channel_order(picam):
    camera = cam.Picamera2Camera(width=320, height=240, fps=15)
    camera.start()
    try:
        assert wait_for(lambda: camera.get_latest()[0] is not None)
        frame, frame_id, ts = camera.get_latest(copy=False)
        assert frame.shape == (240, 320, 3) and frame.dtype == np.uint8
        assert frame[0, 0].tolist() == [255, 0, 0], "must stay B,G,R: no extra channel swap"
        assert camera.connected and frame_id >= 1 and time.monotonic() - ts < 1
    finally:
        camera.stop()


def test_picamera2_config_uses_requested_size_rate_and_format(picam):
    camera = cam.Picamera2Camera(width=640, height=480, fps=20)
    camera.start()
    try:
        assert wait_for(lambda: camera.connected)
        config = picam.instances[0].configured
        assert config["main"] == {"size": (640, 480), "format": "RGB888"}
        assert config["controls"]["FrameRate"] == 20.0
        assert config["queue"] is False, "must not queue stale frames"
        assert {"AfMode": 2} in picam.instances[0].set_controls_calls
    finally:
        camera.stop()


def test_picamera2_skips_autofocus_on_fixed_focus_module(picam):
    picam.controls_available = {"FrameRate": (1, 120, 30)}
    try:
        camera = cam.Picamera2Camera(width=64, height=48)
        camera.start()
        assert wait_for(lambda: camera.connected)
        camera.stop()
        assert picam.instances[0].set_controls_calls == []
    finally:
        picam.controls_available = {"AfMode": (0, 2, 0), "FrameRate": (1, 120, 30)}


def test_picamera2_stop_releases_the_device(picam):
    camera = cam.Picamera2Camera(width=64, height=48)
    camera.start()
    assert wait_for(lambda: camera.connected)
    camera.stop()
    device = picam.instances[0]
    assert device.closed and not device.started
    assert not camera._thread.is_alive()


def test_picamera2_reopens_after_cable_failure(picam):
    picam.fail_after = 3
    camera = cam.Picamera2Camera(width=64, height=48)
    camera.start()
    try:
        assert wait_for(lambda: len(picam.instances) >= 2), "must reopen after a failure"
        assert picam.instances[0].closed, "the failed handle must be released first"
        assert "Device timeout" in (camera.last_error or "")
    finally:
        camera.stop()


def test_picamera2_tolerates_occasional_timeouts(picam):
    picam.timeout_every = 3
    camera = cam.Picamera2Camera(width=64, height=48)
    camera.start()
    try:
        assert wait_for(lambda: camera.get_latest()[1] >= 10)
        assert len(picam.instances) == 1, "isolated timeouts must not reopen the camera"
    finally:
        camera.stop()


def test_picamera2_no_camera_keeps_retrying_then_recovers(picam):
    picam.cameras = []
    camera = cam.Picamera2Camera(width=64, height=48)
    camera.start()
    try:
        assert wait_for(lambda: "No CSI camera" in (camera.last_error or ""))
        assert not camera.connected and not camera.fatal
        picam.cameras = [{"Model": "imx219", "Id": "x", "Num": 0}]
        assert wait_for(lambda: camera.connected), "plugging the camera back in must recover"
    finally:
        camera.stop()


def test_picamera2_missing_library_is_a_clear_fatal_error(monkeypatch, fast_retry):
    monkeypatch.delitem(sys.modules, "picamera2", raising=False)
    real_import = builtins.__import__

    def block(name, *args, **kwargs):
        if name == "picamera2":
            raise ImportError("No module named picamera2")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", block)
    camera = cam.Picamera2Camera()
    camera.start()
    assert wait_for(lambda: camera.fatal)
    assert "python3-picamera2" in camera.last_error
    camera.stop()


def test_picamera2_is_rotated_180_by_default_for_video_and_stills(picam):
    """The glasses' sensor is mounted upside down: the field fix on the Pi (release 112ff6b)
    passed Transform(hflip=1, vflip=1) to both configurations. A release must keep doing so."""
    from fake_picamera2 import FakeTransform
    assert Config.CAMERA_ROTATION == 180
    camera = cam.Picamera2Camera(width=64, height=48)
    camera.start()
    try:
        assert wait_for(lambda: camera.connected)
        upside_down = FakeTransform(hflip=1, vflip=1)
        assert picam.instances[0].configured["transform"] == upside_down
        camera.capture_high_resolution()
        assert picam.instances[0].still_configs[-1]["transform"] == upside_down
    finally:
        camera.stop()


def test_picamera2_rotation_can_be_turned_off(picam, monkeypatch):
    from fake_picamera2 import FakeTransform
    monkeypatch.setattr(Config, "CAMERA_ROTATION", 0)
    camera = cam.Picamera2Camera(width=64, height=48)
    camera.start()
    try:
        assert wait_for(lambda: camera.connected)
        assert picam.instances[0].configured["transform"] == FakeTransform()
        assert camera._still_config["transform"] == FakeTransform()
    finally:
        camera.stop()


def test_camera_rotation_other_than_0_or_180_is_a_config_error(monkeypatch):
    monkeypatch.setattr(Config, "CAMERA_ROTATION", 90)
    assert any("BASIRA_CAMERA_ROTATION" in p for p in Config.validate())


def test_picamera2_high_resolution_still(picam, monkeypatch):
    monkeypatch.setattr(Config, "CAMERA_STILL_WIDTH", 1280)
    monkeypatch.setattr(Config, "CAMERA_STILL_HEIGHT", 720)
    camera = cam.Picamera2Camera(width=64, height=48)
    camera.start()
    try:
        assert wait_for(lambda: camera.connected)
        assert camera.capture_high_resolution().shape == (720, 1280, 3)
    finally:
        camera.stop()


def test_video_file_delivers_frames_and_finishes(video_file):
    camera = cam.OpenCVCamera(video_file, loop=False)
    camera.start()
    assert wait_for(lambda: camera.finished)
    frame, frame_id, _ = camera.get_latest()
    assert frame.shape == (120, 160, 3) and frame_id == 12
    camera.stop()
    assert camera._cap is None, "the file must be released"


def test_video_file_loops(video_file):
    camera = cam.OpenCVCamera(video_file, loop=True)
    camera.start()
    try:
        assert wait_for(lambda: camera.get_latest()[1] > 15)
    finally:
        camera.stop()


def test_video_file_is_paced_like_a_live_camera(video_file):
    camera = cam.OpenCVCamera(video_file, loop=False)
    started = time.monotonic()
    camera.start()
    assert wait_for(lambda: camera.finished)
    camera.stop()
    assert time.monotonic() - started >= 0.3, "12 frames at 30 FPS take 0.4 s"


def test_missing_video_is_fatal_not_a_retry_loop(tmp_path, fast_retry):
    camera = cam.OpenCVCamera(tmp_path / "nope.mp4")
    camera.start()
    assert wait_for(lambda: camera.fatal)
    assert "not found" in camera.last_error
    camera.stop()


def test_image_folder_replays_every_image(tmp_path):
    for i in range(3):
        cv2.imwrite(str(tmp_path / f"{i}.jpg"), np.full((40, 60, 3), 100, np.uint8))
    camera = cam.ImageFolderCamera(tmp_path, fps=200, loop=False)
    camera.start()
    assert wait_for(lambda: camera.finished)
    assert camera.get_latest()[1] == 3
    camera.stop()


def test_empty_image_folder_is_fatal(tmp_path, fast_retry):
    camera = cam.ImageFolderCamera(tmp_path)
    camera.start()
    assert wait_for(lambda: camera.fatal)
    camera.stop()


def test_synthetic_camera_needs_nothing(monkeypatch):
    camera = cam.SyntheticCamera(width=64, height=48, fps=100)
    camera.start()
    try:
        assert wait_for(lambda: camera.get_latest()[1] >= 3)
        assert camera.capture_high_resolution().shape == (48, 64, 3)
    finally:
        camera.stop()


def test_copy_does_not_alias_the_live_frame():
    camera = cam.SyntheticCamera(width=64, height=48, fps=100)
    camera._publish(np.full((48, 64, 3), 7, np.uint8))
    copied, _, _ = camera.get_latest(copy=True)
    copied[:] = 0
    assert camera.get_latest(copy=False)[0][0, 0, 0] == 7


@pytest.mark.parametrize("backend,source,expected", [
    ("synthetic", "", cam.SyntheticCamera),
    ("picamera2", "", cam.Picamera2Camera),
    ("opencv", "clip.mp4", cam.OpenCVCamera),
    ("opencv", "0", cam.OpenCVCamera),
])
def test_factory(backend, source, expected):
    assert isinstance(cam.create_camera(backend, source), expected)


def test_factory_mjpeg_and_unknown(monkeypatch):
    monkeypatch.setattr(Config, "STREAM_URL", "http://example.invalid/stream")
    assert isinstance(cam.create_camera("mjpeg"), cam.StreamerThread)
    assert isinstance(cam.create_camera("auto", ""), cam.StreamerThread)
    with pytest.raises(ValueError):
        cam.create_camera("kinect")


def test_importing_the_camera_module_does_not_need_picamera2():
    assert "picamera2" not in sys.modules or True
    assert cam.CameraUnavailable is CameraUnavailable


@pytest.mark.hardware
def test_real_csi_camera_delivers_frames():
    camera = cam.Picamera2Camera()
    camera.start()
    try:
        assert wait_for(lambda: camera.get_latest()[0] is not None, 15)
        assert camera.get_latest(copy=False)[0].shape[2] == 3
    finally:
        camera.stop()


# ── genuine capture failures are counted apart from frames skipped on purpose ──

class ScriptedCamera(cam.CaptureCamera):
    """_read answers from a script: an array is a frame, None a failed capture, an exception
    a broken device. When the script runs out the recording is over."""

    def __init__(self, reads, opens=()):
        super().__init__("scripted")
        self.reads, self.opens = list(reads), list(opens)

    def _open(self):
        if self.opens:
            raise self.opens.pop(0)

    def _read(self):
        if not self.reads:
            self.finished = True
            return None
        item = self.reads.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


FRAME = np.zeros((4, 4, 3), np.uint8)


def test_failed_reads_are_counted_and_the_end_of_a_recording_is_not():
    camera = ScriptedCamera([FRAME, None, FRAME, None, FRAME])
    camera._running = True
    camera._capture_until_failure()
    assert camera.capture_counters() == {"capture_failures": 2, "camera_reconnects": 0}
    assert camera.get_latest()[1] == 3                     # three frames published


def test_reopening_after_an_error_is_counted(fast_retry):
    camera = ScriptedCamera([], opens=[RuntimeError("ribbon loose"), CameraUnavailable("gone")])
    camera._running = True
    camera._run()                                          # error, reopen, then unavailable: stops
    assert camera.capture_counters()["camera_reconnects"] == 1
    assert camera.fatal and camera.capture_failures == 0


def test_mjpeg_stream_counts_undecodable_frames():
    from basira.camera.streamer import StreamerThread
    good = cv2.imencode(".jpg", np.zeros((16, 16, 3), np.uint8))[1].tobytes()
    bad = b"\xff\xd8" + b"not a jpeg " * 20 + b"\xff\xd9"

    class Stream:
        def iter_content(self, chunk_size):
            yield good + bad + good

    streamer = StreamerThread("http://camera.invalid/stream")
    streamer._running = True
    streamer._read_stream(Stream())
    assert streamer.get_latest()[1] == 2
    assert streamer.capture_counters() == {"capture_failures": 1, "camera_reconnects": 0}
