"""
control/headless.py — Main loop without a window, for the Raspberry Pi and simulation runs.

Control comes from GPIO buttons and the local API. Unlike the debug window it survives a
missing camera: the detector's watchdog tells the user, and the loop keeps waiting for
frames, so reseating a cable does not need a restart.
"""

import os
import signal
import socket
import threading
import time

from ..config import Config
from ..speech import phrases


def notify_systemd(state):
    """sd_notify without a dependency. Does nothing outside a Type=notify service."""
    address = os.environ.get("NOTIFY_SOCKET")
    if not address:
        return
    if address.startswith("@"):
        address = "\0" + address[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.sendto(state.encode(), address)


class HeadlessLoop:
    def __init__(self, camera, detector, voice, stop_event=None, max_seconds=None, health_checks=()):
        self.camera   = camera
        self.detector = detector
        self.voice    = voice
        self.stop_event  = stop_event or threading.Event()
        self.max_seconds = max_seconds
        # More callables that must all be true for the watchdog ping (e.g. the API thread alive).
        self.health_checks = tuple(health_checks)

    def _install_signal_handlers(self):
        if threading.current_thread() is not threading.main_thread():
            return
        for name in ("SIGINT", "SIGTERM"):
            signal.signal(getattr(signal, name), lambda *_: self.stop_event.set())

    def run(self):
        self._install_signal_handlers()
        print("[Headless] Running. Stop with SIGTERM or Ctrl+C.")
        started = time.monotonic()
        announced = False
        notify_systemd("READY=1")
        while not self.stop_event.wait(1.0):
            if getattr(self.camera, "fatal", False):
                raise RuntimeError(f"Camera unavailable: {self.camera.last_error}")
            if not announced and self.camera.get_latest(copy=False)[0] is not None:
                print("[Headless] Camera active")
                self.voice.say(*phrases.READY, "low")
                announced = True
            # Only report healthy while the detector thread (and every other check, such as the
            # phone API's thread) is alive, so a hang or a dead API gets a restart from systemd.
            if self.detector.alive and all(check() for check in self.health_checks):
                notify_systemd("WATCHDOG=1")
            if getattr(self.camera, "finished", False):
                print("[Headless] Recording finished")
                return
            if self.max_seconds and time.monotonic() - started >= self.max_seconds:
                return
