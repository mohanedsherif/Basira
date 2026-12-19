"""
A stand-in for picamera2 with the real library's method signatures (checked against
raspberrypi/picamera2 main, picamera2/picamera2.py). A wrong keyword therefore fails here the
way it would on the device. It proves the adapter's logic, not that a real sensor works.
"""

import sys
import types

import numpy as np


class FakePicamera2:
    cameras = [{"Model": "imx708_wide", "Id": "/base/axi/csi", "Num": 0, "Location": 2, "Rotation": 0}]
    instances = []
    fail_after = None          # raise on the Nth capture, like a dropped ribbon cable
    timeout_every = 0
    controls_available = {"AfMode": (0, 2, 0), "AfTrigger": (0, 1, 0), "LensPosition": (0.0, 32.0, 1.0),
                          "FrameRate": (1, 120, 30)}

    # Operations that never complete, like a sensor that stopped delivering. The real library then
    # waits for ever without `wait`, and with it leaves the job in its queue, where it blocks every
    # later one (also stop()) until cancel_all_and_flush(). Both are failures here.
    hang = frozenset()

    def _job(self, operation, wait):
        assert wait is not None and wait is not True, f"{operation} without a time limit can hang for ever"
        assert not self.stuck_jobs, f"{operation} would wait for ever behind {self.stuck_jobs}"
        if operation in self.hang:
            self.stuck_jobs.append(operation)
            raise TimeoutError

    def cancel_all_and_flush(self):
        self.flushes += 1
        self.stuck_jobs.clear()

    @staticmethod
    def global_camera_info():
        return list(FakePicamera2.cameras)

    def __init__(self, camera_num=0):
        self.camera_num = camera_num
        self.configured = None
        self.started = False
        self.closed = False
        self.captures = 0
        self.stuck_jobs, self.flushes = [], 0
        self.set_controls_calls = []
        self.camera_controls = dict(self.controls_available)
        self.af_frames = None          # metadata frames since the last AfTrigger
        self.af_never_settles = False
        FakePicamera2.instances.append(self)

    def create_video_configuration(self, main={}, lores=None, raw={}, transform=None, colour_space=None,
                                   buffer_count=6, controls={}, display="main", encode="main",
                                   queue=True, sensor={}, use_case="video"):
        return {"kind": "video", "main": main, "controls": controls, "queue": queue, "sensor": dict(sensor),
                "transform": transform}

    def create_still_configuration(self, main={}, lores=None, raw={}, transform=None, colour_space=None,
                                   buffer_count=1, controls={}, display=None, encode=None, queue=True,
                                   sensor={}, use_case="still"):
        return {"kind": "still", "main": main, "transform": transform, "controls": dict(controls),
                "buffer_count": buffer_count, "queue": queue}

    def configure(self, camera_config=None):
        self.configured = camera_config

    def start(self, config=None, show_preview=False):
        assert self.configured is not None, "start() before configure()"
        self.started = True

    # IMX708 modes as `rpicam-hello --list-cameras` reports them on a Pi 5:
    # 1536x864 is a centre crop of the sensor, 2304x1296 the whole sensor binned.
    SENSOR_MODES = {(1536, 864): (768, 432, 3072, 1728), (2304, 1296): (0, 0, 4608, 2592)}

    def _sensor_mode(self):
        requested = (self.configured or {}).get("sensor", {}).get("output_size")
        return tuple(requested) if requested in self.SENSOR_MODES else (1536, 864)

    def camera_configuration(self):
        return {**(self.configured or {}), "sensor": {"output_size": self._sensor_mode(), "bit_depth": 10}}

    def capture_metadata(self, wait=None, signal_function=None):
        assert self.started and not self.closed, "metadata from a stopped camera"
        self._job("capture_metadata", wait)
        x, y, w, h = self.SENSOR_MODES[self._sensor_mode()]
        out_w, out_h = self.configured["main"]["size"]
        crop_w = min(w, round(h * out_w / out_h))      # the ISP keeps the output aspect ratio
        metadata = {"ScalerCrop": (x + (w - crop_w) // 2, y, crop_w, h)}
        if self.af_frames is not None:
            # After AfTrigger, like libcamera: a stale "focused" frame, then scanning, then focused.
            self.af_frames += 1
            state = 2 if self.af_frames == 1 else (1 if self.af_never_settles or self.af_frames < 4 else 2)
            metadata.update(AfState=state, LensPosition=3.5)
        return metadata

    def set_controls(self, controls):
        self.set_controls_calls.append(controls)
        if controls.get("AfTrigger") == 0:
            self.af_frames = 0
        elif controls.get("AfMode") == 2:
            self.af_frames = None

    def capture_array(self, name="main", wait=None, signal_function=None):
        assert self.started and not self.closed, "capture on a stopped camera"
        self._job("capture_array", wait)
        self.captures += 1
        if self.fail_after is not None and self.captures > self.fail_after:
            raise RuntimeError("Device timeout detected")
        if self.timeout_every and self.captures % self.timeout_every == 0:
            raise TimeoutError
        w, h = self.configured["main"]["size"]
        frame = np.zeros((h, w, 3), np.uint8)
        frame[:, :, 0] = 255          # RGB888 in Picamera2 terms: byte 0 is blue
        return frame

    def switch_mode_and_capture_array(self, camera_config, name="main", wait=None,
                                      signal_function=None, delay=0):
        self._job("switch_mode_and_capture", wait)
        self.still_configs = getattr(self, "still_configs", []) + [camera_config]
        w, h = camera_config["main"]["size"]
        return np.zeros((h, w, 3), np.uint8)

    def switch_mode_and_capture_request(self, camera_config, wait=None, signal_function=None, delay=0):
        frame = self.switch_mode_and_capture_array(camera_config, "main", wait=wait)
        controls = camera_config.get("controls") or {}
        return FakeRequest(frame, {"AfState": 2, "LensPosition": controls.get("LensPosition", 1.0),
                                   "ExposureTime": 20000, "AnalogueGain": 2.0, "SensorTimestamp": 123})

    # Burst stills: switch_mode once, capture_request per photograph, switch_mode back.
    restore_fails = False
    repeat_timestamp = False

    def switch_mode(self, camera_config, wait=None, signal_function=None):
        assert self.started and not self.closed, "switch_mode on a stopped camera"
        self._job(f"switch_mode:{camera_config.get('kind')}", wait)
        if camera_config.get("kind") == "video" and self.restore_fails:
            raise RuntimeError("Failed to start camera")
        self.mode_switches = getattr(self, "mode_switches", []) + [camera_config]
        self.configured = camera_config

    def capture_request(self, wait=None, signal_function=None, flush=None):
        assert self.started and not self.closed, "capture on a stopped camera"
        self._job("capture_request", wait)
        self.requests = getattr(self, "requests", 0) + 1
        w, h = self.configured["main"]["size"]
        frame = np.full((h, w, 3), 40 + 20 * self.requests % 200, np.uint8)   # each frame differs
        controls = self.configured.get("controls") or {}
        stamp = 1_000_000 if self.repeat_timestamp else 1_000_000 * self.requests
        return FakeRequest(frame, {"AfState": 2, "LensPosition": controls.get("LensPosition", 1.0),
                                   "ExposureTime": 20000, "AnalogueGain": 2.0, "SensorTimestamp": stamp})

    def stop(self):
        assert not self.stuck_jobs, f"stop() would wait for ever behind {self.stuck_jobs}"
        self.started = False

    def close(self):
        self.closed = True


class FakeRequest:
    """picamera2.request.CompletedRequest: make_array / get_metadata, then release() is required."""
    def __init__(self, frame, metadata):
        self.frame, self.metadata, self.released = frame, metadata, False

    def make_array(self, name):
        assert not self.released, "array from a released request"
        return self.frame

    def get_metadata(self):
        return dict(self.metadata)

    def release(self):
        self.released = True


class FakeTransform:
    """libcamera.Transform(hflip=0, vflip=0, transpose=0, rotation=0) as the real binding takes it."""
    def __init__(self, hflip=0, vflip=0, transpose=0, rotation=0):
        if rotation:          # the binding folds rotation into flips; only 0/180 are used here
            hflip, vflip = hflip ^ 1, vflip ^ 1
        self.hflip, self.vflip, self.transpose = int(bool(hflip)), int(bool(vflip)), int(bool(transpose))

    def __eq__(self, other):
        return isinstance(other, FakeTransform) and vars(self) == vars(other)

    def __repr__(self):
        return f"<Transform hflip={self.hflip} vflip={self.vflip} transpose={self.transpose}>"


def install(monkeypatch):
    FakePicamera2.instances = []
    FakePicamera2.fail_after = None
    FakePicamera2.timeout_every = 0
    FakePicamera2.restore_fails = False
    FakePicamera2.repeat_timestamp = False
    FakePicamera2.hang = frozenset()
    FakePicamera2.cameras = [{"Model": "imx708_wide", "Id": "/base/axi/csi", "Num": 0}]
    module = types.ModuleType("picamera2")
    module.Picamera2 = FakePicamera2
    monkeypatch.setitem(sys.modules, "picamera2", module)
    libcamera = types.ModuleType("libcamera")
    libcamera.Transform = FakeTransform
    monkeypatch.setitem(sys.modules, "libcamera", libcamera)
    return FakePicamera2
