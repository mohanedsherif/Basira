"""
control/buttons.py — Optional GPIO push buttons, wired between a pin and ground.

Pins are off until configured, because the wiring differs per build. SOS needs a hold so
brushing the button cannot call for help.
"""

from ..config import Config


class ButtonPanel:
    def __init__(self, controller):
        self.controller = controller
        self._buttons = []

    def start(self):
        if not Config.GPIO_ENABLED:
            return False
        try:
            from gpiozero import Button
        except ImportError as e:
            print(f"[GPIO] gpiozero is not available, buttons are off: {e}")
            return False

        press = {
            Config.GPIO_PIN_READ: self.controller.request_read,
            Config.GPIO_PIN_SUMMARY: self.controller.request_description,
            Config.GPIO_PIN_MUTE: self.controller.toggle_mute,
        }
        try:
            for pin, action in press.items():
                if pin:
                    button = Button(pin, bounce_time=0.05)
                    button.when_pressed = action
                    self._buttons.append(button)
            if Config.GPIO_PIN_SOS:
                button = Button(Config.GPIO_PIN_SOS, bounce_time=0.05, hold_time=Config.GPIO_SOS_HOLD)
                button.when_held = lambda: self.controller.trigger_sos("button")
                self._buttons.append(button)
        except Exception as e:
            print(f"[GPIO] Could not claim the button pins: {e}")
            self.stop()
            return False
        print(f"[GPIO] {len(self._buttons)} button(s) active")
        return True

    def stop(self):
        for button in self._buttons:
            button.close()
        self._buttons = []
