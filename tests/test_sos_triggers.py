"""SOS triggers: voice phrases, the long-press detector, Omi and GPIO buttons, the voice pipeline."""

import pytest

from basira.omi import protocol as P
from basira.omi.controls import OmiControls
from basira.sos.messages import COOLDOWN_SPOKEN, SPOKEN
from basira.sos.triggers import LongPressDetector, match_sos_phrase, normalize
from sos_fakes import FakeClock, FakeTimer

# ── Voice phrases ─────────────────────────────────────


@pytest.mark.parametrize("text", [
    "Basira, help", "Basira help", "basira help.", "BASIRA, HELP!", "  Basira ,  help  ",
    "Hey Basira, help", "Basira, help me", "Baseera help", "Basira, help, help",
])
def test_english_phrases(text):
    assert match_sos_phrase(text) == "en"


@pytest.mark.parametrize("text", [
    "يا بصيرة، إلحقني", "يا بصيرة الحقني", "بصيرة الحقني", "يا بصيره الحقني!",
    "يَا بَصِيرَةُ، إِلْحَقْنِي",          # full diacritics
    "يا بصيرة، ألحقني", "يابصيرة الحقني",   # hamza variant, joined يا
    "يا بصيرة الحقيني",                    # said by a woman
])
def test_arabic_phrases(text):
    assert match_sos_phrase(text) == "ar"


@pytest.mark.parametrize("text", [
    "help", "help me", "Basira", "بصيرة", "الحقني",
    "Basira, help me read this sign", "can you help me Basira",
    "Basira, don't help", "don't say Basira help", "I said Basira help yesterday",
    "if you say 'Basira, help' it sends an alert", "Basira, what's in front of me",
    "Can you help me understand this?", "How do I say Basira help?", "Do not call Basira help.",
    "Basira helped me", "Basira, helpful", "يا بصيرة الحقني بالقهوة", "مش لازم تقول يا بصيرة الحقني",
    "", None,
])
def test_unrelated_negated_or_quoted_do_not_trigger(text):
    assert match_sos_phrase(text) is None


def test_normalize():
    assert normalize("  Basira,   HELP!! ") == "basira help"
    assert normalize("يَا بَصِيرَةُ، إِلْحَقْنِي") == "يا بصيره الحقني"
    assert normalize("بـــصيرة") == "بصيره"            # tatweel


def test_basira_never_triggers_itself():
    for texts in [*SPOKEN.values(), COOLDOWN_SPOKEN]:
        for text in texts.values():
            assert match_sos_phrase(text.format(seconds=35)) is None, text


# ── Long-press detector ───────────────────────────────


@pytest.fixture
def buttons():
    FakeTimer.created.clear()
    clock = FakeClock(100.0)
    calls = []
    det = LongPressDetector(on_long=lambda: calls.append("long"), on_short=lambda: calls.append("short"),
                            on_hold=lambda: calls.append("hold"), long_ms=2000, hold_ms=800,
                            clock=clock, timer_factory=FakeTimer)
    return det, clock, calls


def test_short_press_keeps_short_action(buttons):
    det, clock, calls = buttons
    det.press(); clock.advance(0.3); det.release()
    assert calls == ["short"] and FakeTimer.created[0].cancelled


def test_medium_hold_runs_hold_action_on_release(buttons):
    det, clock, calls = buttons
    det.press(); clock.advance(1.2); det.release()
    assert calls == ["hold"]


def test_long_press_fires_once_while_held_and_release_does_nothing(buttons):
    det, clock, calls = buttons
    det.press()
    assert FakeTimer.created[0].interval == 2.0
    clock.advance(2.0)
    FakeTimer.created[0].fire()
    assert calls == ["long"]
    FakeTimer.created[0].fire()            # a stray second timer callback
    det.press()                            # duplicate press notification while held
    clock.advance(5); det.release()
    assert calls == ["long"]


def test_long_press_detected_on_release_if_timer_was_late(buttons):
    det, clock, calls = buttons
    det.press(); clock.advance(2.5); det.release()
    FakeTimer.created[0].fire()            # cancelled: no second trigger
    assert calls == ["long"]


def test_timer_never_fires_early(buttons):
    det, clock, calls = buttons
    det.press(); clock.advance(1.9)
    FakeTimer.created[0].fire()
    assert calls == [] and FakeTimer.created[1].interval == pytest.approx(0.1)
    clock.advance(0.1); FakeTimer.created[1].fire()
    assert calls == ["long"]


def test_bounce_and_stray_release_are_ignored(buttons):
    det, clock, calls = buttons
    det.release()                          # release without press
    det.press(); clock.advance(0.2); det.release()
    clock.advance(0.01); det.press()       # bounce 10 ms after release
    assert calls == ["short"] and not det.pressed


def test_cancel_drops_pending_long_press(buttons):
    det, clock, calls = buttons
    det.press(); det.cancel()
    clock.advance(3); FakeTimer.created[0].fire(); det.release()
    assert calls == [] and FakeTimer.created[0].cancelled


def test_failing_action_does_not_break_detector(buttons):
    det, clock, _ = buttons
    det.on_short = lambda: 1 / 0
    det.press(); clock.advance(0.1); det.release()
    clock.advance(1); det.press()
    assert det.pressed


# ── Omi button ────────────────────────────────────────


class FakeDevice:
    def __init__(self):
        self.button = self.battery = self.connection = None

    def on_button(self, cb): self.button = cb
    def on_battery(self, cb): self.battery = cb
    def on_connection(self, cb): self.connection = cb


class FakeAssistant:
    def __init__(self):
        self.calls = []

    def describe(self): self.calls.append("describe")
    def read_text(self): self.calls.append("read")
    def identify(self): self.calls.append("identify")
    def ask_by_voice(self): self.calls.append("ask")


class FakeSos:
    enabled = True

    def __init__(self):
        self.triggers = []

    def trigger(self, source, language=None, request_id=None, owner=None):
        self.triggers.append(source)


@pytest.fixture
def omi():
    FakeTimer.created.clear()
    device, assistant, sos, clock = FakeDevice(), FakeAssistant(), FakeSos(), FakeClock(50.0)
    controls = OmiControls(device, assistant, voice=None, sos=sos, clock=clock, timer_factory=FakeTimer)
    return device, assistant, sos, clock, controls


def test_omi_taps_keep_existing_actions(omi):
    device, assistant, sos, clock, _ = omi
    device.button(P.BUTTON_SINGLE_TAP)
    clock.advance(1); device.button(P.BUTTON_DOUBLE_TAP)
    assert assistant.calls == ["describe", "read"] and sos.triggers == []


def test_omi_duplicate_tap_notification_is_debounced(omi):
    device, assistant, _, clock, _ = omi
    device.button(P.BUTTON_SINGLE_TAP); clock.advance(0.05); device.button(P.BUTTON_SINGLE_TAP)
    clock.advance(1); device.button(P.BUTTON_SINGLE_TAP)
    assert assistant.calls == ["describe", "describe"]


def test_omi_short_long_press_still_identifies(omi):
    device, assistant, sos, clock, _ = omi
    device.button(P.BUTTON_LONG_START); clock.advance(0.7); device.button(P.BUTTON_RELEASE)
    assert assistant.calls == ["identify"] and sos.triggers == []


def test_omi_long_hold_triggers_sos_once_without_identify(omi):
    device, assistant, sos, clock, _ = omi
    device.button(P.BUTTON_LONG_START)
    clock.advance(2); FakeTimer.created[0].fire()
    device.button(P.BUTTON_LONG_START)                  # repeated notification while held
    clock.advance(3); device.button(P.BUTTON_RELEASE)
    assert sos.triggers == ["omi_button"] and assistant.calls == []


def test_omi_disconnect_cancels_pending_press(omi):
    device, _, sos, clock, controls = omi
    device.button(P.BUTTON_LONG_START)
    device.connection(False)
    clock.advance(3); FakeTimer.created[0].fire(); device.button(P.BUTTON_RELEASE)
    assert sos.triggers == []
    device.button(P.BUTTON_LONG_START); controls.close()
    clock.advance(3); FakeTimer.created[1].fire()
    assert sos.triggers == []


def test_omi_without_sos_keeps_old_long_press():
    device, assistant = FakeDevice(), FakeAssistant()
    OmiControls(device, assistant, voice=None)
    device.button(P.BUTTON_LONG_START)
    assert assistant.calls == ["identify"]


# ── GPIO button (headless) ────────────────────────────


def test_gpio_button_mapping():
    from basira.ui.headless import HeadlessLoop
    FakeTimer.created.clear()
    clock, assistant, sos = FakeClock(10.0), FakeAssistant(), FakeSos()
    loop = HeadlessLoop(streamer=None, detector=None, voice=None, assistant=assistant, sos=sos)
    det = loop.button_detector(clock=clock, timer_factory=FakeTimer)
    det.press(); clock.advance(0.2); det.release()             # short → describe
    clock.advance(1); det.press(); clock.advance(1.0); det.release()   # 1 s → ask
    clock.advance(1); det.press(); clock.advance(2.0)
    FakeTimer.created[-1].fire(); clock.advance(1); det.release()       # 2 s → SOS only
    assert assistant.calls == ["describe", "ask"] and sos.triggers == ["gpio_button"]


def test_gpio_without_sos_uses_old_handlers():
    from basira.ui.headless import HeadlessLoop
    assert HeadlessLoop(None, None, None, FakeAssistant(), sos=None).button_detector() is None


# ── Voice pipeline ────────────────────────────────────


class FakeSTT:
    name = "fake"

    def __init__(self, text):
        self.text = text

    def transcribe(self, pcm, sample_rate=16000, auto_detect=False):
        return self.text, "en"


def _voice_module(text, sos):
    from basira.voice_command.module import VoiceCommandModule
    m = VoiceCommandModule.__new__(VoiceCommandModule)   # no mic / VAD / Whisper needed
    m.assistant = type("A", (), {"translator": None, "conversations": None,
                                 "run_command": lambda self, c, t: commands.append(c)})()
    m.voice, m.speakers, m.sos, m.stt, m._last_other = None, None, sos, FakeSTT(text), None
    return m


commands = []


def test_voice_pipeline_routes_sos_before_commands():
    commands.clear()
    sos = FakeSos()
    _voice_module("Basira, help!", sos)._handle(b"\0\0")
    _voice_module("يا بصيرة، إلحقني", sos)._handle(b"\0\0")
    _voice_module("Basira, help me read this", sos)._handle(b"\0\0")
    assert sos.triggers == ["voice", "voice"]
    assert commands == ["read"]                      # an ordinary command still routes normally


def test_voice_pipeline_without_sos_service():
    commands.clear()
    _voice_module("Basira, help", None)._handle(b"\0\0")   # falls through to normal routing, no crash


# ── Explicit hardware capability (simulated BLE events; not physical verification) ──


def test_omi_device_without_button_events_is_reported_not_advertised(capsys):
    device = FakeDevice()
    device.has_button = False                                      # Omi Glass: no button characteristic
    OmiControls(device, FakeAssistant(), voice=None, sos=FakeSos(), timer_factory=FakeTimer)
    device.connection(True)
    device.connection(False)
    device.connection(True)
    out = capsys.readouterr().out
    assert out.count("sends no button events") == 1                # said once, clearly


def test_omi_pendant_with_button_events_is_not_flagged(capsys):
    device = FakeDevice()
    device.has_button = True
    OmiControls(device, FakeAssistant(), voice=None, sos=FakeSos(), timer_factory=FakeTimer)
    device.connection(True)
    assert "no button events" not in capsys.readouterr().out


def test_omi_device_subscribes_to_buttons_only_when_the_characteristic_exists():
    import asyncio

    from basira.omi.device import OmiDevice

    class Services:
        def __init__(self, uuids):
            self.uuids = uuids

        def get_characteristic(self, uuid):
            return object() if uuid in self.uuids else None

    class Client:
        def __init__(self, uuids):
            self.services, self.notified = Services(uuids), []

        async def start_notify(self, uuid, cb):
            self.notified.append(uuid)

        async def read_gatt_char(self, uuid):
            return bytes([P.CODEC_PCM16]) if uuid == P.AUDIO_CODEC else bytes([80])

        async def write_gatt_char(self, *a, **kw):
            pass

    for uuids, expected in (({P.BUTTON_TRIGGER}, True), (set(), False)):   # pendant vs Omi Glass
        device, client = OmiDevice(address="x"), Client(uuids)
        asyncio.run(device._subscribe(client))
        assert device.has_button is expected
        assert (P.BUTTON_TRIGGER in client.notified) is expected


def test_omi_glass_firmware_hold_is_power_off_not_a_basira_event():
    """Evidence from the bundled firmware source (not a hardware test)."""
    from pathlib import Path
    src = Path(__file__).resolve().parents[1] / "hardware" / "omi_glass" / "src"
    app_cpp = (src / "app.cpp").read_text(encoding="utf-8", errors="replace")
    import re
    start = re.search(r"void handleButton\(\)\s*\{", app_cpp).start()    # the definition, not the prototype
    handler = app_cpp[start:re.search(r"void enterPowerSave\(\)\s*\{", app_cpp).start()]
    assert "pressDuration >= 2000" in handler and "LED_POWER_OFF_SEQUENCE" in handler
    firmware = "".join(p.read_text(encoding="utf-8", errors="replace") for p in src.glob("*.[ch]*"))
    assert "23ba7925" not in firmware.lower()                      # no BLE button characteristic
