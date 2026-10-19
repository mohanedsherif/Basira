"""
Text reading wired into the real command path: router (English + Egyptian Arabic,
collisions with existing commands), the real Assistant worker thread + ReadingSession
(chunks, voices per script, stop / pause / continue / again / slowly / next paragraph,
alerts cutting in), the real VoiceEngine queue (Utterance, cancel, priority), the voice
pipeline while reading aloud (barge-in), and SOS preemption through the real SosService.
Camera, OCR engine and audio are fakes.
"""

import threading
import time

import numpy as np
import pytest

from basira.assistant import commands as C
from basira.assistant.reading_session import ReadingSession, make_chunks, script_runs
from basira.config import Config
from basira.speech.phrases import ASSISTANT_PHRASES
from basira.speech.tts import Utterance
from basira.vision.ocr_engines import EngineOutput
from basira.vision.ocr_service import OcrResult, OcrService, TextBlock
from basira.vision.text_layout import Word

# ── Router ────────────────────────────────────────────

ROUTES = {
    "Read text": "read", "Read this": "read", "What does this say?": "read", "Read the sign": "read",
    "what's written here": "read", "اقرأ النص": "read", "اقرأ الكلام": "read",
    "اقرئي الكلام اللي قدامي": "read", "اقرئي": "read", "اقرا اليافطة": "read",
    "Stop reading": "read_stop", "stop": "read_stop", "وقف القراءة": "read_stop", "خلاص": "read_stop",
    "Pause reading": "read_pause", "Continue reading": "read_resume", "كمل قراءة": "read_resume",
    "Read again": "read_again", "عيد الكلام": "read_again", "Read slowly": "read_slow",
    "اقرأ ببطء": "read_slow", "Read next paragraph": "read_next", "الفقرة اللي بعدها": "read_next",
    "save this text": "save_text", "احفظ الكلام ده": "save_text",
    # existing commands are unchanged
    "Stop translating": "translate_off", "وقف الترجمة": "translate_off", "what's in front of me": "describe",
    "who is this": "identify", "remember this is Ahmed": "remember", "recap my day": "recap",
    "bread is good": "ask", "what did I read": "ask", "عيد ميلاد سعيد": "ask",
}


@pytest.mark.parametrize("text,command", ROUTES.items())
def test_routes(text, command):
    assert C.route_command(text) == command


def test_read_modes():
    assert C.read_mode("Read the sign") == "sign"
    assert C.read_mode("اقرأ اليافطة") == "sign"
    assert C.read_mode("read this page") == "document"
    assert C.read_mode("اقرأ الورقة دي") == "document"
    assert C.read_mode("read this") == "text"


def test_wake_word_forms():
    from basira.voice_command.module import parse_utterance
    assert parse_utterance("بصيرة اقرئي") == ("read", "اقرئي")
    assert parse_utterance("يا بصيرة، اقرأ الكلام")[0] == "read"
    assert parse_utterance("Basira, save this text")[0] == "save_text"
    assert parse_utterance("save this text")[0] is None          # saving needs the wake word
    assert parse_utterance("read this")[0] == "read"              # like before: no wake word needed


# ── Fakes ─────────────────────────────────────────────


class FakeVoice:
    """VoiceEngine stand-in: speak() returns real Utterances; tests decide when they finish."""

    def __init__(self, auto=True):
        self.auto, self.spoken, self.said, self.pending = auto, [], [], []
        self.lock = threading.Lock()

    def speak(self, text, voice, slow=False, local_only=False, priority="high"):
        utt = Utterance(text, voice, slow, local_only)
        with self.lock:
            self.spoken.append((text, voice, slow))
            if self.auto:
                utt.finish("played")
            else:
                self.pending.append(utt)
        return utt

    def finish_next(self, reason="played"):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            with self.lock:
                live = [u for u in self.pending if not u.done.is_set()]
                if live:
                    live[0].finish(reason)
                    return live[0]
            time.sleep(0.01)
        raise AssertionError("nothing was spoken")

    def cancel(self, utt):
        utt.cancelled = True
        utt.finish("cancelled")

    def say(self, en, ar=None, priority="medium"):
        self.said.append(en)

    def say_text(self, en, ar=None, priority="high"):
        self.said.append(en)

    def say_raw(self, text, voice, priority="high"):
        self.said.append(text)

    def say_lang(self, text, lang, priority="high", fallback=None, keep=False):
        self.said.append(text)

    def wait_until_idle(self, timeout=10):
        return True

    def is_busy(self):
        return False

    @staticmethod
    def local_tts_available():
        return True


def phrase(key):
    return ASSISTANT_PHRASES[key][0]


def result_of(*paragraphs, warnings=()):
    blocks = [TextBlock(p, None, 90.0, "latin", "ltr") for p in paragraphs]
    return OcrResult(text="\n".join(paragraphs), blocks=blocks, confidence=90.0, warnings=list(warnings))


def wait_for(pred, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.01)
    return False


# ── Chunking and voices ───────────────────────────────


def test_chunks_split_on_sentences_and_never_inside_words():
    para = "First sentence here. Second one is a bit longer; third? " + "word " * 80
    chunks = make_chunks([para, "صيدلية النور. مفتوحة ٢٤ ساعة؟"], max_chars=60)
    assert all(len(c.text) <= 60 for c in chunks)
    assert chunks[0].text.startswith("First sentence here.")
    assert {c.paragraph for c in chunks} == {0, 1}
    rebuilt = " ".join(c.text for c in chunks if c.paragraph == 0).split()
    assert rebuilt == para.split()                       # nothing added, nothing lost


def test_mixed_line_is_spoken_with_both_voices():
    assert script_runs("Pharmacy صيدلية النور 24 hours") == [
        ("Pharmacy", "en"), ("صيدلية النور 24", "ar"), ("hours", "en")]
    assert script_runs("٣٠ جنيه") == [("٣٠ جنيه", "ar")]
    assert script_runs("2024") == [("2024", "en")] or script_runs("2024")[0][0] == "2024"


# ── ReadingSession ────────────────────────────────────


def test_session_reads_chunks_in_order_with_language_voices():
    voice = FakeVoice()
    s = ReadingSession(voice)
    s.load(result_of("EXIT here.", "خروج من هنا."), intro=["ocr_unsure"], outro=["ocr_partial"])
    assert s.finished.wait(3)
    assert [t for t, _v, _s in voice.spoken] == ["EXIT here.", "خروج من هنا."]
    assert voice.spoken[0][1] == Config.VOICE_EN and voice.spoken[1][1] == Config.VOICE_AR
    assert voice.said == [phrase("ocr_unsure"), phrase("ocr_partial")]
    assert not s.active and s.has_text()


def test_stop_pause_resume_again_next_and_slow():
    voice = FakeVoice(auto=False)
    s = ReadingSession(voice)
    s.load(result_of("One. Two.", "Three."))
    voice.finish_next()                                  # "One. Two." (one chunk)
    assert wait_for(lambda: len(voice.spoken) == 2)      # now reading "Three."
    assert s.stop() is True and not s.active             # stop mid-chunk
    assert voice.pending[-1].reason == "cancelled"
    assert s.resume() is True                            # continues at "Three.", not from the start
    assert wait_for(lambda: len(voice.spoken) == 3) and voice.spoken[-1][0] == "Three."
    voice.finish_next()
    assert s.finished.wait(3) and not s.resume()        # finished: nothing to continue
    assert s.again() is True
    assert wait_for(lambda: voice.spoken[-1][0] == "One. Two.")
    assert s.next_paragraph() is True
    assert wait_for(lambda: voice.spoken[-1][0] == "Three.")
    assert s.slower() is True
    assert wait_for(lambda: voice.spoken[-1] == ("Three.", Config.VOICE_EN, True))
    assert s.next_paragraph() is False                   # already in the last paragraph
    s.clear()
    assert not s.has_text() and not s.again()


def test_alert_cutting_in_repeats_the_chunk_then_continues():
    voice = FakeVoice(auto=False)
    s = ReadingSession(voice)
    s.load(result_of("Keep left.", "Exit."))
    voice.finish_next("interrupted")                     # "Stop! Obstacle ahead" cut in
    assert wait_for(lambda: len(voice.spoken) == 2)
    assert voice.spoken[1][0] == "Keep left."            # the same chunk again, not skipped
    voice.finish_next(); voice.finish_next()
    assert s.finished.wait(3)
    assert [t for t, _v, _s in voice.spoken] == ["Keep left.", "Keep left.", "Exit."]


def test_muted_voice_ends_reading_quietly():
    voice = FakeVoice(auto=False)
    s = ReadingSession(voice)
    s.load(result_of("Hello."))
    voice.finish_next("muted")
    assert s.finished.wait(3) and not s.active and voice.said == []


def test_tts_failure_says_a_short_message_not_the_error():
    voice = FakeVoice(auto=False)
    s = ReadingSession(voice)
    s.load(result_of("Hello."))
    voice.finish_next("failed")
    assert s.finished.wait(3)
    assert voice.said == [phrase("ocr_failed")]


def test_result_expires_for_privacy(monkeypatch):
    now = [100.0]
    s = ReadingSession(FakeVoice(), clock=lambda: now[0])
    s.load(result_of("Secret."))
    assert s.finished.wait(3)
    now[0] += Config.OCR_KEEP_RESULT_S + 1
    assert not s.has_text() and s.again() is False


# ── Real Assistant worker ─────────────────────────────


class FakeEngine:
    name = "fake"

    def __init__(self, words):
        self.words, self.started, self.release = words, threading.Event(), None

    def recognize(self, image, psm=3, cancel=None, timeout=None):
        self.started.set()
        if self.release is not None:                     # block like a long Tesseract pass
            while not self.release.is_set():
                if cancel is not None and cancel.is_set():
                    from basira.vision.ocr_engines import OcrCancelled
                    raise OcrCancelled()
                time.sleep(0.01)
        return EngineOutput(list(self.words), ["ara", "eng"], [], 0.01)


class Stream:
    def __init__(self, frame=None):
        img = np.full((900, 1200, 3), 255, np.uint8)
        import cv2
        cv2.putText(img, "EXIT", (100, 300), cv2.FONT_HERSHEY_SIMPLEX, 3, (0, 0, 0), 6)
        self.frame = img if frame is None else frame

    def get_frame(self):
        return self.frame

    def get_frame_with_time(self):
        return self.frame.copy(), time.monotonic()


@pytest.fixture
def make_assistant(monkeypatch):
    from basira.assistant.assistant import Assistant
    monkeypatch.setattr(Config, "MEMORY_ENABLED", False)
    made = []

    def make(words, voice=None):
        voice = voice or FakeVoice()
        a = Assistant(Stream(), detector=None, voice=voice)
        a.ocr = OcrService(FakeEngine(words), sleep=lambda s: None)
        a.start()
        made.append(a)
        return a, voice
    yield make
    for a in made:
        a.stop()


def exit_words():
    return [Word("Emergency", (100, 100, 300, 60), 93.0, 1, 1, 1), Word("exit", (420, 100, 120, 60), 91.0, 1, 1, 1),
            Word("مخرج", (300, 200, 200, 60), 90.0, 2, 1, 1), Word("طوارئ", (80, 200, 200, 60), 89.0, 2, 1, 1)]


def test_voice_read_command_acknowledges_then_speaks_the_text(make_assistant):
    a, voice = make_assistant(exit_words())
    a.run_command("read", "read the sign")
    assert voice.said[0] == phrase("reading")            # immediate acknowledgement
    assert wait_for(lambda: len(voice.spoken) >= 2)
    texts = [t for t, _v, _s in voice.spoken]
    assert texts == ["Emergency exit", "مخرج طوارئ"]
    assert a.reading.result.mode == "sign"


def test_no_text_gives_a_short_useful_message(make_assistant):
    a, voice = make_assistant([])
    a.stream = None
    a.run_command("read", "read this")
    assert wait_for(lambda: phrase("ocr_no_text") in voice.said or phrase("ocr_closer") in voice.said)
    assert voice.spoken == []                            # nothing invented


def test_reading_controls_through_run_command(make_assistant):
    a, voice = make_assistant(exit_words())
    a.run_command("read_again", "read again")
    assert wait_for(lambda: phrase("ocr_nothing") in voice.said)     # nothing read yet
    a.run_command("read", "read this")
    assert wait_for(lambda: len(voice.spoken) == 2)
    a.run_command("read_again", "read again")                        # replay from memory: no new photo
    assert wait_for(lambda: len(voice.spoken) == 4)
    a.run_command("read_next", "read next paragraph")
    a.run_command("read_stop", "stop reading")
    assert not a.reading_active()


def test_save_text_goes_to_local_memory_only_on_request(make_assistant):
    a, voice = make_assistant(exit_words())
    saved = []
    a.memory = type("M", (), {"add": lambda self, kind, text, *x: saved.append((kind, text)),
                              "close": lambda self: None})()
    a.run_command("read", "read this")
    assert wait_for(lambda: a.reading.has_text())
    assert saved == []                                   # OCR_REMEMBER_TEXT is off by default
    a.run_command("save_text", "save this text")
    assert saved == [("read", "Emergency exit\nمخرج طوارئ")]


def test_medication_label_with_low_confidence_asks_to_double_check(make_assistant):
    words = [Word(t, (60 + 140 * i, 100, 120, 50), c, 1, 1, 1) for i, (t, c) in
             enumerate([("Take", 50.0), ("2", 45.0), ("tablets", 55.0), ("daily", 52.0)])]
    a, voice = make_assistant(words)
    a.run_command("read", "read this")
    assert wait_for(lambda: len(voice.spoken) >= 1)
    assert phrase("ocr_verify") in voice.said


def test_new_request_stops_reading(make_assistant):
    a, voice = make_assistant(exit_words(), FakeVoice(auto=False))
    a.run_command("read", "read this")
    assert wait_for(lambda: a.reading_active())
    a.describe()                                         # any new request replaces the reading
    assert not a.reading_active()


def test_sos_cancels_ocr_in_progress_and_stops_reading(make_assistant):
    from basira.sos.service import SosService
    a, voice = make_assistant(exit_words())
    engine = a.ocr.engine
    engine.release = threading.Event()
    sos = SosService(store=_MemStore(), enabled=False, voice=voice)
    sos.add_trigger_listener(a.preempt_for_sos)
    a.run_command("read", "read this")
    assert engine.started.wait(3)
    t0 = time.monotonic()
    sos.trigger("voice", "en")                           # unavailable (no Telegram) but still preempts
    assert wait_for(lambda: not a._user_pending, 3)
    assert time.monotonic() - t0 < 2
    assert voice.spoken == []                            # the OCR result is never read out
    assert phrase("ocr_failed") not in voice.said        # cancelled silently


def test_sos_listener_errors_never_block_the_sos():
    from basira.sos.service import SosService
    sos = SosService(store=_MemStore(), enabled=False, voice=FakeVoice())
    sos.add_trigger_listener(lambda source: 1 / 0)
    assert sos.trigger("voice", "en").outcome == "unavailable"


class _MemStore:
    """Enough of SosStore for a disabled service."""
    def reconcile(self, *a): return []


# ── Voice pipeline while reading aloud ────────────────


class FakeSTT:
    name = "fake"

    def __init__(self, text):
        self.text = text

    def transcribe(self, pcm, sample_rate=16000, auto_detect=False):
        return self.text, "en"


def _module(text, reading_active, has_text=True, sos=None):
    from basira.voice_command.module import VoiceCommandModule
    m = VoiceCommandModule.__new__(VoiceCommandModule)
    calls, heard = [], []
    reading = type("R", (), {"active": reading_active, "has_text": lambda self: has_text})()
    m.assistant = type("A", (), {
        "translator": None, "reading": reading,
        "conversations": type("Conv", (), {"add": lambda self, t, label, ts: heard.append(t)})(),
        "reading_active": lambda self: reading_active,
        "run_command": lambda self, c, t: calls.append(c)})()
    m.voice, m.speakers, m.sos, m.stt, m._last_other = None, None, sos, FakeSTT(text), None
    m._over_reading = False
    return m, calls, heard


def test_while_reading_only_reading_controls_act():
    m, calls, heard = _module("stop reading", reading_active=True)
    m._handle(b"\0\0")
    assert calls == ["read_stop"]
    m, calls, heard = _module("Emergency exit what's in front of me", reading_active=True)
    m._handle(b"\0\0")                                   # the text being read, heard by the mic
    assert calls == [] and heard == []                   # not a command, not a conversation


def test_sos_still_works_while_reading():
    class Sos:
        enabled, triggers = True, []

        def trigger(self, source, language=None, **kw):
            self.triggers.append(source)
    sos = Sos()
    m, calls, _ = _module("Basira, help", reading_active=True, sos=sos)
    m._handle(b"\0\0")
    assert sos.triggers == ["voice"] and calls == []


def test_stop_with_nothing_to_read_is_ordinary_speech():
    m, calls, heard = _module("stop", reading_active=False, has_text=False)
    m._handle(b"\0\0")
    assert calls == [] and heard == ["stop"]
    m, calls, heard = _module("read this", reading_active=False, has_text=False)
    m._handle(b"\0\0")
    assert calls == ["read"]


# ── Real VoiceEngine queue ────────────────────────────


@pytest.fixture
def engine(tmp_path, monkeypatch):
    from basira.speech.tts import VoiceEngine
    monkeypatch.setattr(Config, "AUDIO_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(Config, "RUNTIME_DIR", tmp_path)
    return VoiceEngine()


def test_speak_returns_an_utterance_that_can_be_cancelled_while_queued(engine):
    utt = engine.speak("hello", Config.VOICE_EN)
    assert isinstance(utt, Utterance) and not utt.done.is_set()
    engine.cancel(utt)
    assert utt.reason == "cancelled"


def test_danger_alert_drops_queued_reading_as_interrupted(engine):
    utt = engine.speak("chunk", Config.VOICE_EN, priority="high")
    engine._playing_priority = 1                         # a reading chunk is playing
    engine.say("Danger! car is very close, stop immediately", None, "danger")
    assert utt.reason == "interrupted" and engine._interrupt_flag


def test_muted_engine_finishes_utterances_immediately(engine):
    engine.mute()
    assert engine.speak("hello", Config.VOICE_EN).reason == "muted"


def test_voice_thread_plays_utterance_locally_and_reports_played(engine, monkeypatch):
    monkeypatch.setattr(type(engine), "local_tts_available", staticmethod(lambda: True))
    spoken = []
    engine._speak_local = lambda text, slow=False, utt=None: spoken.append((text, slow)) or True
    engine._running = True
    t = threading.Thread(target=engine._run, daemon=True)
    t.start()
    utt = engine.speak("نص", Config.VOICE_AR, slow=True, local_only=True)
    assert utt.done.wait(3) and utt.reason == "played"
    assert spoken == [("نص", True)]                       # never sent to cloud TTS
    engine._running = False
    t.join(3)


def test_local_only_without_offline_voice_fails_instead_of_using_the_cloud(engine, monkeypatch):
    monkeypatch.setattr(type(engine), "local_tts_available", staticmethod(lambda: False))
    engine._speak_dynamic = lambda *a, **k: pytest.fail("cloud TTS used for OCR text")
    engine._running = True
    t = threading.Thread(target=engine._run, daemon=True)
    t.start()
    utt = engine.speak("private", Config.VOICE_EN, local_only=True)
    assert utt.done.wait(3) and utt.reason == "failed"
    engine._running = False
    t.join(3)


# ── Buttons ───────────────────────────────────────────


def test_short_press_stops_reading_instead_of_describing():
    from basira.ui.headless import HeadlessLoop

    class A:
        calls, reading = [], True
        def reading_active(self): return self.reading
        def stop_reading(self): self.calls.append("stop"); self.reading = False
        def describe(self): self.calls.append("describe")

    a = A()
    loop = HeadlessLoop(None, None, None, a)
    loop._short_press(); loop._short_press()
    assert a.calls == ["stop", "describe"]
    assert loop.handle_key("x") and a.calls[-1] == "stop"


def test_omi_single_tap_stops_reading():
    from basira.omi import protocol as P
    from basira.omi.controls import OmiControls

    class Dev:
        def on_button(self, cb): self.button = cb
        def on_battery(self, cb): pass

    class A:
        calls = []
        def reading_active(self): return True
        def stop_reading(self): self.calls.append("stop")
        def describe(self): self.calls.append("describe")
        def read_text(self): pass
        def identify(self): pass

    d, a = Dev(), A()
    OmiControls(d, a, voice=None)
    d.button(P.BUTTON_SINGLE_TAP)
    assert a.calls == ["stop"]
