"""
ui/headless.py — Run loop for the Raspberry Pi, with no video window.

The wearer controls Basira by voice commands, the Omi device button, or an
optional GPIO push button (press = describe, hold = ask by voice, and with
the SOS service on: hold for Config.SOS_LONG_PRESS_MS = SOS). When run
from a terminal (e.g. over SSH) the same single-letter keys as the display
window work: type a letter and press Enter.
"""

import signal
import sys
import threading
import time

from ..config import Config
from ..sos.triggers import LongPressDetector

ASK_HOLD_MS = 800   # the existing "hold = ask" threshold (gpiozero hold_time=0.8)


class HeadlessLoop:
    def __init__(self, streamer, detector, voice, assistant=None, sos=None):
        self.streamer  = streamer
        self.detector  = detector
        self.voice     = voice
        self.assistant = assistant
        self.sos       = sos
        self._stop     = threading.Event()
        self._button   = None
        self._presses  = None   # LongPressDetector when SOS is on

    def run(self):
        signal.signal(signal.SIGINT, lambda *_: self._stop.set())
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, lambda *_: self._stop.set())

        # Before waiting for the camera: SOS must work even when the camera is down
        self._setup_button()

        # Terminal controls must also work while the camera is disconnected.
        if sys.stdin and sys.stdin.isatty():
            threading.Thread(target=self._stdin_loop, daemon=True, name="stdin-keys").start()

        print("[Headless] Waiting for first frame...")
        started = time.monotonic()
        unavailable_announced = False
        while self.streamer.get_frame() is None and not self._stop.is_set():
            if (not unavailable_announced and
                    time.monotonic() - started >= Config.CAMERA_FIRST_FRAME_TIMEOUT):
                print("[Headless] Camera unavailable — retrying; controls and SOS remain active")
                self.voice.say("Camera unavailable. Retrying.",
                               "الكاميرا غير متاحة. أحاول مرة أخرى.", "high")
                unavailable_announced = True
            self._stop.wait(0.1)
        if not self._stop.is_set():
            print("[Headless] Camera active!")
            self.voice.say("Smart glasses are ready", "النظارة الذكية جاهزة", "low")

        while not self._stop.is_set():
            self._stop.wait(0.5)
        self._close_button()

    def handle_key(self, key):
        """Same keys as ui/display.py. Returns False for quit."""
        key = key.lower()
        a = self.assistant
        if key == "q":
            self._stop.set()
            return False
        if key == "s":
            self.detector.request_scene_summary()
        elif key == "m":
            self.voice.toggle_mute()
        elif key == "l":
            cycle = ["both", "en", "ar"]
            Config.LANGUAGE = cycle[(cycle.index(Config.LANGUAGE) + 1) % len(cycle)]
            print(f"[Key] Language: {Config.LANGUAGE}")
        elif a and key == "d":
            a.describe()
        elif a and key == "r":
            a.read_text()
        elif a and key == "x":
            a.stop_reading()
        elif a and key == "a":
            a.ask_by_voice()
        elif a and key == "t":
            a.recap()
        return True

    def _stdin_loop(self):
        for line in sys.stdin:
            for ch in line.strip()[:1]:
                if not self.handle_key(ch):
                    return

    def button_detector(self, **kw):
        """
        Press/release logic for the GPIO button when SOS is on (None otherwise):
        short press = describe, release after 0.8 s = ask by voice,
        held for SOS_LONG_PRESS_MS = SOS (fires while held, once).
        "Ask" moves from 0.8 s-while-held to the release, so a press on its way to
        an SOS never starts recording a question first.
        """
        if not (self.sos and self.sos.enabled):
            return None
        a = self.assistant
        return LongPressDetector(
            on_long=lambda: self.sos.trigger("gpio_button"),
            on_short=self._short_press if a else None,
            on_hold=a.ask_by_voice if a else None,
            hold_ms=ASK_HOLD_MS, name="GPIO button", **kw)

    def _short_press(self):
        """Short press: stop reading aloud if text is being read, otherwise describe."""
        a = self.assistant
        reading = getattr(a, "reading_active", None)
        if reading and reading():
            a.stop_reading()
        else:
            a.describe()

    def _close_button(self):
        if self._presses:
            self._presses.cancel()
        if self._button is not None:
            try:
                self._button.close()
            except Exception:
                pass

    def _setup_button(self):
        if Config.BUTTON_GPIO is None or not (self.assistant or self.sos):
            return
        try:
            from gpiozero import Button  # preinstalled on Raspberry Pi OS
        except ImportError:
            print("[Headless] gpiozero not installed — GPIO button disabled")
            return

        self._presses = self.button_detector()
        if self._presses:
            self._button = Button(Config.BUTTON_GPIO)
            self._button.when_pressed  = self._presses.press
            self._button.when_released = self._presses.release
            print(f"[Headless] Button on GPIO{Config.BUTTON_GPIO}: press = describe, hold = ask, "
                  f"hold {Config.SOS_LONG_PRESS_MS / 1000:g}s = SOS")
            return

        if not self.assistant:
            return
        held = {"flag": False}

        def on_held():
            held["flag"] = True
            self.assistant.ask_by_voice()

        def on_released():
            if not held["flag"]:
                self._short_press()
            held["flag"] = False

        self._button = Button(Config.BUTTON_GPIO, hold_time=0.8)
        self._button.when_held     = on_held
        self._button.when_released = on_released
        print(f"[Headless] Button on GPIO{Config.BUTTON_GPIO}: press = describe, hold = ask")
