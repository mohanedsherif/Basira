"""
omi/controls.py — Omi device button and battery → Basira actions.

Button (Omi pendant / DevKit; Omi Glass has only a power button):
    single tap → describe the scene
    double tap → read text
    long press → who is in front of me
Battery: spoken warning once it drops to Config.OMI_BATTERY_WARN %.
"""

from ..config import Config
from . import protocol as P


class OmiControls:
    def __init__(self, device, assistant, voice):
        self.voice   = voice
        self._warned = False
        self._actions = {}
        if assistant:
            self._actions = {
                P.BUTTON_SINGLE_TAP: assistant.describe,
                P.BUTTON_DOUBLE_TAP: assistant.read_text,
                P.BUTTON_LONG_START: assistant.identify,
            }
        device.on_button(self._on_button)
        device.on_battery(self._on_battery)

    def _on_button(self, state):
        action = self._actions.get(state)
        print(f"[Omi] Button state {state}" + (f" -> {action.__name__}" if action else ""))
        if action:
            action()

    def _on_battery(self, percent):
        if percent <= Config.OMI_BATTERY_WARN and not self._warned:
            self._warned = True
            self.voice.say(f"Glasses battery low, {percent} percent",
                           f"بطارية النظارة ضعيفة، {percent} في المية", "high")
        elif percent > Config.OMI_BATTERY_WARN + 5:
            self._warned = False
