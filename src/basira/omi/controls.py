"""
omi/controls.py — Omi device button and battery → Basira actions.

Button (Omi pendant / DevKit; Omi Glass has only a power button):
    single tap → describe the scene (while text is read aloud: stop reading)
    double tap → read text
    long press → who is in front of me
    long press held for Config.SOS_LONG_PRESS_MS → SOS (when the SOS service is on)
Battery: spoken warning once it drops to Config.OMI_BATTERY_WARN %.

The Omi firmware reports a long press as two events: BUTTON_LONG_START once its
own hold threshold has passed, then BUTTON_RELEASE. With SOS on, the hold is
timed from LONG_START with a monotonic clock (so the physical press is always
at least SOS_LONG_PRESS_MS): releasing earlier runs "who is this" as before;
holding on sends the SOS once, and the release after it does nothing else.
Omi Glass sends no button events over BLE (no button characteristic), and its
firmware powers the glasses off after a 2 s hold (hardware/omi_glass/src/app.cpp,
handleButton), so it cannot trigger SOS and Basira never maps SOS onto that
gesture. On connecting to a device without button events, Basira says so once
in the log instead of advertising a long press it can't receive.
"""

import time

from ..config import Config
from ..sos.triggers import LongPressDetector
from . import protocol as P

TAP_DEBOUNCE = 0.3   # seconds: a repeated identical tap notification this soon is a duplicate


class OmiControls:
    def __init__(self, device, assistant, voice, sos=None, clock=time.monotonic, timer_factory=None):
        self.voice   = voice
        self.device  = device
        self.clock   = clock
        self._no_button_logged = False
        self._warned = False
        self._actions = {}
        self._last_tap = (None, float("-inf"))
        identify = assistant.identify if assistant else None
        if assistant:
            def single_tap():
                """Describe — or, while text is being read aloud, stop reading."""
                reading = getattr(assistant, "reading_active", None)
                if reading and reading():
                    assistant.stop_reading()
                else:
                    assistant.describe()
            self._actions = {
                P.BUTTON_SINGLE_TAP: single_tap,
                P.BUTTON_DOUBLE_TAP: assistant.read_text,
                P.BUTTON_LONG_START: identify,
            }
        self.long_press = None
        if sos is not None and sos.enabled:
            extra = {"timer_factory": timer_factory} if timer_factory else {}
            self.long_press = LongPressDetector(
                on_long=lambda: sos.trigger("omi_button"), on_short=identify,
                clock=clock, name="Omi button", **extra)
        device.on_button(self._on_button)
        device.on_battery(self._on_battery)
        if hasattr(device, "on_connection"):
            device.on_connection(self._on_connection)

    def close(self):
        """Shutdown: drop a long press in progress."""
        if self.long_press:
            self.long_press.cancel()

    def _on_button(self, state):
        if self.long_press and state in (P.BUTTON_LONG_START, P.BUTTON_RELEASE):
            print(f"[Omi] Button state {state} -> long-press timer")
            if state == P.BUTTON_LONG_START:
                self.long_press.press()
            else:
                self.long_press.release()
            return
        if state in (P.BUTTON_SINGLE_TAP, P.BUTTON_DOUBLE_TAP):
            now = self.clock()
            last_state, last_time = self._last_tap
            self._last_tap = (state, now)
            if state == last_state and now - last_time < TAP_DEBOUNCE:
                return
        action = self._actions.get(state)
        print(f"[Omi] Button state {state}" + (f" -> {action.__name__}" if action else ""))
        if action:
            action()

    def _on_connection(self, connected):
        if not connected and self.long_press:
            self.long_press.cancel()
        if connected and self.long_press and getattr(self.device, "has_button", True) is False \
                and not self._no_button_logged:
            self._no_button_logged = True
            print("[Omi] This device sends no button events (e.g. Omi Glass): SOS by Omi long press "
                  "is not available. Use voice, the GPIO button or the mobile app.")

    def _on_battery(self, percent):
        if percent <= Config.OMI_BATTERY_WARN and not self._warned:
            self._warned = True
            self.voice.say(f"Glasses battery low, {percent} percent",
                           f"بطارية النظارة ضعيفة، {percent} في المية", "high")
        elif percent > Config.OMI_BATTERY_WARN + 5:
            self._warned = False
