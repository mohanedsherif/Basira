"""
core/headless.py — Run loop for the Raspberry Pi, with no video window.

The wearer controls Basira by voice commands, the Omi device button, or an
optional GPIO push button (press = describe, hold = ask by voice). When run
from a terminal (e.g. over SSH) the same single-letter keys as the display
window work: type a letter and press Enter.
"""

import signal
import sys
import threading
import time

from ..config import Config


class HeadlessLoop:
    def __init__(self, streamer, detector, voice, assistant=None):
        self.streamer  = streamer
        self.detector  = detector
        self.voice     = voice
        self.assistant = assistant
        self._stop     = threading.Event()
        self._button   = None

    def run(self):
        signal.signal(signal.SIGINT, lambda *_: self._stop.set())
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, lambda *_: self._stop.set())

        print("[Headless] Waiting for first frame...")
        while self.streamer.get_frame() is None and not self._stop.is_set():
            time.sleep(0.1)
        print("[Headless] Camera active!")
        self.voice.say("Smart glasses are ready", "النظارة الذكية جاهزة", "low")

        self._setup_button()
        if sys.stdin and sys.stdin.isatty():
            threading.Thread(target=self._stdin_loop, daemon=True, name="stdin-keys").start()

        while not self._stop.is_set():
            self._stop.wait(0.5)

    def handle_key(self, key):
        """Same keys as core/display.py. Returns False for quit."""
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

    def _setup_button(self):
        if Config.BUTTON_GPIO is None or not self.assistant:
            return
        try:
            from gpiozero import Button   # preinstalled on Raspberry Pi OS
        except ImportError:
            print("[Headless] gpiozero not installed — GPIO button disabled")
            return
        held = {"flag": False}

        def on_held():
            held["flag"] = True
            self.assistant.ask_by_voice()

        def on_released():
            if not held["flag"]:
                self.assistant.describe()
            held["flag"] = False

        self._button = Button(Config.BUTTON_GPIO, hold_time=0.8)
        self._button.when_held     = on_held
        self._button.when_released = on_released
        print(f"[Headless] Button on GPIO{Config.BUTTON_GPIO}: press = describe, hold = ask")
