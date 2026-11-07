"""MJPEG streaming against a local fake ESP32 camera: frames, freshness, reconnect."""

import time

import numpy as np
import pytest

from fake_mjpeg_server import FakeCamera
from basira.camera.streamer import StreamerThread


@pytest.fixture
def camera_frames(tmp_path):
    import cv2
    paths = []
    for i in range(5):
        img = np.full((240, 320, 3), i * 40, np.uint8)
        cv2.putText(img, str(i), (100, 150), cv2.FONT_HERSHEY_SIMPLEX, 3, (255, 255, 255), 5)
        p = tmp_path / f"{i}.jpg"
        cv2.imwrite(str(p), img)
        paths.append(p)
    return paths


def wait_for(cond, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_stream_delivers_fresh_frames(camera_frames, monkeypatch):
    from basira.config import Config
    monkeypatch.setattr(Config, "AUTO_CONFIGURE_CAMERA", False)
    cam = FakeCamera.from_images(camera_frames, fps=30)
    stream = StreamerThread(cam.start())
    stream.start()
    try:
        assert wait_for(lambda: stream.get_latest()[1] >= 10)
        frame, fid, ts = stream.get_latest(copy=False)
        assert frame.shape == (240, 320, 3)
        assert time.monotonic() - ts < 1.0, "latest frame should be fresh"
        assert stream.connected
        a, _, _ = stream.get_latest(copy=True)
        a[:] = 0                                       # a copy must not alias the live frame
        assert stream.get_latest(copy=False)[0] is not a
    finally:
        stream.stop()
        cam.stop()


def test_stream_reconnects_after_drop(camera_frames, monkeypatch):
    from basira.config import Config
    monkeypatch.setattr(Config, "AUTO_CONFIGURE_CAMERA", False)
    monkeypatch.setattr(Config, "STREAM_RETRY_DELAY", 0.05)
    cam = FakeCamera.from_images(camera_frames, fps=60, drop_every=15)
    stream = StreamerThread(cam.start())
    stream.start()
    try:
        assert wait_for(lambda: cam.connections >= 3, timeout=15)
        assert wait_for(lambda: stream.get_latest()[1] >= 40, timeout=15)
    finally:
        stream.stop()
        cam.stop()


def test_frames_stop_advancing_when_camera_disappears(camera_frames, monkeypatch):
    """After a disconnect the detector sees no new frame id, so it pauses instead of
    re-announcing the last frame."""
    from basira.config import Config
    monkeypatch.setattr(Config, "AUTO_CONFIGURE_CAMERA", False)
    monkeypatch.setattr(Config, "STREAM_READ_TIMEOUT", 0.5)
    cam = FakeCamera.from_images(camera_frames, fps=30)
    stream = StreamerThread(cam.start())
    stream.start()
    try:
        assert wait_for(lambda: stream.get_latest()[1] >= 5)
        cam.stop()
        time.sleep(1.5)
        _, fid1, ts = stream.get_latest()
        time.sleep(0.5)
        assert stream.get_latest()[1] == fid1
        assert time.monotonic() - ts > 1.0, "frame age grows, so alerts are suppressed"
    finally:
        stream.stop()
