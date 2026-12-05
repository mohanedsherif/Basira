"""Omi Glass camera over Bluetooth LE, against a fake pair of glasses.

The fake sends photos exactly as the Omi Glass firmware 2.3.2 does (app.cpp, loop_app):
first piece [0, 0, orientation, 199 bytes], then [index lo, index hi, 200 bytes], then FF FF.
No Bluetooth hardware is used; the real link (bleak) is only checked for its import error.
"""

import builtins
import struct
import threading
import time

import cv2
import numpy as np
import pytest

from basira.camera import omi
from basira.camera import sources as cam
from basira.camera.frames import CameraUnavailable
from basira.config import Config


def wait_for(cond, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_photo(width=160, height=120):
    """Top half white, bottom half black: survives JPEG and shows the rotation."""
    img = np.zeros((height, width, 3), np.uint8)
    img[: height // 2] = 255
    ok, jpg = cv2.imencode(".jpg", img)
    assert ok
    return jpg.tobytes()


test_photo.__test__ = False


def firmware_packets(jpeg, orientation=2):
    """Pieces as the firmware notifies them."""
    packets = [bytes([0, 0, orientation]) + jpeg[:199]]
    sent, index = 199, 1
    while sent < len(jpeg):
        packets.append(bytes([index & 0xFF, (index >> 8) & 0xFF]) + jpeg[sent:sent + 200])
        sent += 200
        index += 1
    packets.append(b"\xff\xff")
    return packets


class FakeGlasses:
    """Answers each 'one photo' request (-1) with a photo, on its own thread like BLE notifies."""

    def __init__(self, jpeg=None, orientation=2, piece_delay=0.0, answer=True, battery=81):
        self.jpeg = jpeg or test_photo()
        self.orientation = orientation
        self.piece_delay = piece_delay
        self.answer = answer
        self.battery = battery
        self.writes = []
        self.connects = 0
        self.disconnects = 0
        self.is_connected = False
        self.on_photo_packet = None
        self.on_battery = None
        self.device_label = "OMI Glass (AA:BB:CC:DD:EE:FF)"
        self.outstanding = 0
        self.max_outstanding = 0
        self._lock = threading.Lock()

    def connect(self):
        self.connects += 1
        self.is_connected = True
        if self.on_battery:
            self.on_battery(self.battery)

    def disconnect(self):
        self.disconnects += 1
        if self.is_connected:
            self.writes.append(omi.CMD_STOP)
        self.is_connected = False

    def write_control(self, value):
        assert self.is_connected, "write after disconnect"
        self.writes.append(value)
        if value == omi.CMD_SINGLE_PHOTO and self.answer:
            with self._lock:
                self.outstanding += 1
                self.max_outstanding = max(self.max_outstanding, self.outstanding)
            threading.Thread(target=self._send, daemon=True).start()

    def _send(self):
        for packet in firmware_packets(self.jpeg, self.orientation):
            if not self.is_connected:
                return
            if self.piece_delay:
                time.sleep(self.piece_delay)
            if packet == b"\xff\xff":
                with self._lock:
                    self.outstanding -= 1
            self.on_photo_packet(packet)

    def drop_link(self):
        self.is_connected = False


@pytest.fixture
def fast_retry(monkeypatch):
    monkeypatch.setattr(Config, "CAMERA_RETRY_DELAY", 0.01)


def start_camera(glasses, **kw):
    camera = omi.OmiGlassCamera(transport_factory=lambda: glasses, **kw)
    camera.start()
    return camera


# ── assembling pieces ─────────────────────────────────

def test_assembler_rebuilds_the_exact_jpeg_with_its_orientation():
    jpeg = test_photo()
    clock = iter([10.0, 99.0])
    asm = omi.OmiPhotoAssembler(clock=lambda: next(clock))
    results = [asm.feed(p) for p in firmware_packets(jpeg, orientation=3)]
    assert results[:-1] == [None] * (len(results) - 1)
    data, orientation, started_at = results[-1]
    assert data == jpeg and orientation == 3 and started_at == 10.0
    assert asm.completed == 1 and asm.dropped == 0 and not asm.receiving


def test_missing_piece_drops_the_photo_and_the_next_photo_still_works():
    jpeg = test_photo()
    packets = firmware_packets(jpeg)
    asm = omi.OmiPhotoAssembler()
    for p in packets[:2] + packets[3:]:            # piece 2 lost
        assert asm.feed(p) is None
    assert asm.dropped == 1
    out = [asm.feed(p) for p in packets]
    assert out[-1][0] == jpeg


def test_pieces_before_a_photo_starts_are_ignored():
    jpeg = test_photo()
    packets = firmware_packets(jpeg)
    asm = omi.OmiPhotoAssembler()
    for p in packets[3:]:                          # joined mid-photo, including its end marker
        assert asm.feed(p) is None
    assert asm.completed == 0 and asm.dropped == 0
    assert [asm.feed(p) for p in packets][-1][0] == jpeg


def test_new_photo_before_the_end_marker_counts_the_old_one_dropped():
    packets = firmware_packets(test_photo())
    asm = omi.OmiPhotoAssembler()
    for p in packets[:3]:
        asm.feed(p)
    out = [asm.feed(p) for p in packets]
    assert asm.dropped == 1 and out[-1] is not None


def test_oversized_photo_is_dropped(monkeypatch):
    monkeypatch.setattr(omi, "MAX_PHOTO_BYTES", 500)
    asm = omi.OmiPhotoAssembler()
    assert all(asm.feed(p) is None for p in firmware_packets(test_photo() + bytes(2000)))
    assert asm.dropped == 1 and asm.completed == 0


@pytest.mark.parametrize("orientation,top_is_white,shape", [
    (0, True, (120, 160)), (2, False, (120, 160)), (1, None, (160, 120)), (3, None, (160, 120)),
])
def test_decode_applies_the_orientation_byte(orientation, top_is_white, shape):
    frame = omi.decode_photo(test_photo(), orientation)
    assert frame.shape[:2] == shape and frame.dtype == np.uint8
    if top_is_white is not None:
        top, bottom = frame[5].mean(), frame[-5].mean()
        assert (top > bottom) == top_is_white


def test_corrupt_jpeg_does_not_decode():
    assert omi.decode_photo(b"\xff\xd8not a jpeg", 0) is None


# ── the camera adapter ────────────────────────────────

def test_photos_become_upright_frames(fast_retry):
    glasses = FakeGlasses(orientation=2)               # mounted upside down, as shipped
    camera = start_camera(glasses)
    try:
        assert wait_for(lambda: camera.photos_received >= 3)
        frame, frame_id, _ = camera.get_latest(copy=False)
        assert frame.shape == (120, 160, 3) and frame_id >= 1
        assert frame[5].mean() < frame[-5].mean(), "the 180 degree turn must be undone"
        assert camera.connected and camera.battery_percent == 81
    finally:
        camera.stop()


def test_asks_for_one_photo_at_a_time_and_stops_capture_on_close(fast_retry):
    glasses = FakeGlasses(piece_delay=0.001)
    camera = start_camera(glasses)
    assert wait_for(lambda: camera.photos_received >= 3)
    camera.stop()
    assert glasses.max_outstanding == 1
    assert set(glasses.writes[:-1]) == {omi.CMD_SINGLE_PHOTO}
    assert glasses.writes[-1] == omi.CMD_STOP and glasses.disconnects == 1


def test_frame_time_is_when_the_photo_started_not_when_it_finished(fast_retry):
    glasses = FakeGlasses(piece_delay=0.004)           # a slow link: transfer takes a while
    camera = start_camera(glasses)
    try:
        assert wait_for(lambda: camera.photos_received >= 1)
        published = time.monotonic()
        _, _, frame_ts = camera.get_latest(copy=False)
        transfer = camera.last_transfer_ms
        assert transfer > 0
        assert published - frame_ts >= transfer / 1000 * 0.9, "the age must include the transfer"
    finally:
        camera.stop()


def test_slow_transfer_is_flagged_as_too_old_for_alerts(fast_retry, monkeypatch):
    monkeypatch.setattr(Config, "MAX_FRAME_AGE", 0.01)
    glasses = FakeGlasses(piece_delay=0.002)
    camera = start_camera(glasses)
    try:
        assert wait_for(lambda: camera.photos_received >= 2)
        info = camera.describe()
        assert info["frames_too_old_for_alerts"] is True
        assert info["photos_per_second"] > 0 and info["battery_percent"] == 81
        assert info["device"] == glasses.device_label
    finally:
        camera.stop()


def test_no_answer_counts_failed_captures_and_asks_again(fast_retry):
    glasses = FakeGlasses(answer=False)
    camera = start_camera(glasses, photo_timeout=0.05)
    try:
        assert wait_for(lambda: camera.capture_counters()["capture_failures"] >= 2)
        assert glasses.writes.count(omi.CMD_SINGLE_PHOTO) >= 2
        assert camera.get_latest()[0] is None
    finally:
        camera.stop()


def test_lost_link_reconnects_and_frames_resume(fast_retry):
    glasses = FakeGlasses()
    camera = start_camera(glasses, photo_timeout=0.2)
    try:
        assert wait_for(lambda: camera.photos_received >= 1)
        glasses.drop_link()
        assert wait_for(lambda: glasses.connects >= 2)
        before = camera.photos_received
        assert wait_for(lambda: camera.photos_received > before)
        assert camera.capture_counters()["camera_reconnects"] >= 1
    finally:
        camera.stop()


def test_missing_bleak_is_a_clear_permanent_error(monkeypatch, fast_retry):
    real_import = builtins.__import__

    def no_bleak(name, *args, **kwargs):
        if name == "bleak" or name.startswith("bleak."):
            raise ImportError("No module named 'bleak'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_bleak)
    camera = omi.OmiGlassCamera()
    camera.start()
    try:
        assert wait_for(lambda: camera.fatal)
        assert "pip install bleak" in camera.last_error
    finally:
        camera.stop()


def test_control_byte_is_a_signed_single_byte():
    assert struct.pack("b", omi.CMD_SINGLE_PHOTO) == b"\xff"
    assert struct.pack("b", omi.CMD_STOP) == b"\x00"


# ── wiring ────────────────────────────────────────────

def test_factory_and_source_mode(monkeypatch):
    camera = cam.create_camera("omi")
    assert isinstance(camera, omi.OmiGlassCamera)
    mode = cam.source_mode(camera)
    assert mode["mode"] == "LIVE" and mode["backend"] == "omi-glass"


def test_config_accepts_the_omi_backend(monkeypatch):
    monkeypatch.setattr(Config, "CAMERA_BACKEND", "omi")
    assert not [p for p in Config.validate() if "CAMERA_BACKEND" in p or "OMI" in p]
    monkeypatch.setattr(Config, "OMI_PHOTO_TIMEOUT", 0)
    assert any("OMI_PHOTO_TIMEOUT" in p for p in Config.validate())


# ── the check tool ────────────────────────────────────

def test_check_tool_passes_with_photos_and_saves_one(monkeypatch, fast_retry, tmp_path, capsys):
    from basira.tools import omi_check
    glasses = FakeGlasses()
    monkeypatch.setattr(omi, "_default_transport", lambda: glasses)
    out = tmp_path / "last.jpg"
    assert omi_check.main(["--photos", "3", "--timeout", "10", "--save", str(out)]) == 0
    text = capsys.readouterr().out
    assert "RESULT: PASS" in text and "Battery:           81 %" in text
    assert cv2.imread(str(out)) is not None


def test_check_tool_fails_without_photos(monkeypatch, fast_retry, capsys):
    from basira.tools import omi_check
    glasses = FakeGlasses(answer=False)
    monkeypatch.setattr(omi, "_default_transport", lambda: glasses)
    monkeypatch.setattr(Config, "OMI_PHOTO_TIMEOUT", 0.05)
    assert omi_check.main(["--photos", "1", "--timeout", "0.5"]) == 1
    assert "RESULT: FAIL" in capsys.readouterr().out
