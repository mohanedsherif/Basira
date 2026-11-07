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
    controls_available = {"AfMode": (0, 2, 0), "FrameRate": (1, 120, 30)}

    @staticmethod
    def global_camera_info():
        return list(FakePicamera2.cameras)

    def __init__(self, camera_num=0):
        self.camera_num = camera_num
        self.configured = None
        self.started = False
        self.closed = False
        self.captures = 0
        self.set_controls_calls = []
        self.camera_controls = dict(self.controls_available)
        FakePicamera2.instances.append(self)

    def create_video_configuration(self, main={}, lores=None, raw={}, transform=None, colour_space=None,
                                   buffer_count=6, controls={}, display="main", encode="main",
                                   queue=True, sensor={}, use_case="video"):
        return {"kind": "video", "main": main, "controls": controls, "queue": queue}

    def create_still_configuration(self, main={}, lores=None, raw={}, transform=None, colour_space=None,
                                   buffer_count=1, controls={}, display=None, encode=None, queue=True,
                                   sensor={}, use_case="still"):
        return {"kind": "still", "main": main}

    def configure(self, camera_config=None):
        self.configured = camera_config

    def start(self, config=None, show_preview=False):
        assert self.configured is not None, "start() before configure()"
        self.started = True

    def set_controls(self, controls):
        self.set_controls_calls.append(controls)

    def capture_array(self, name="main", wait=None, signal_function=None):
        assert self.started and not self.closed, "capture on a stopped camera"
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
        w, h = camera_config["main"]["size"]
        return np.zeros((h, w, 3), np.uint8)

    def stop(self):
        self.started = False

    def close(self):
        self.closed = True


def install(monkeypatch):
    FakePicamera2.instances = []
    FakePicamera2.fail_after = None
    FakePicamera2.timeout_every = 0
    FakePicamera2.cameras = [{"Model": "imx708_wide", "Id": "/base/axi/csi", "Num": 0}]
    module = types.ModuleType("picamera2")
    module.Picamera2 = FakePicamera2
    monkeypatch.setitem(sys.modules, "picamera2", module)
    return FakePicamera2
