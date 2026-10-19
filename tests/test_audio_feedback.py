"""
Mute / unmute feedback and stop-reading through the real VoiceEngine queue and voice
thread (playback mocked: no speakers), the real Assistant + ReadingSession, and the
voice pipeline. Danger alerts and SOS feedback must survive mute.
"""

import os
import threading
import time
import wave

import pytest

from basira.config import Config
from basira.speech.phrases import ASSISTANT_PHRASES
from basira.speech.tts import CUE_MUTE, CUE_UNMUTE, Utterance, VoiceEngine


@pytest.fixture
def engine(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "AUDIO_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(Config, "RUNTIME_DIR", tmp_path)
    monkeypatch.setattr(Config, "LANGUAGE", "en")
    return VoiceEngine()


def queued(engine):
    return sorted(engine._queue.queue)


@pytest.fixture
def running(engine, monkeypatch):
    """The real voice thread; _play / local TTS only record what would be heard."""
    heard = []
    monkeypatch.setattr(type(engine), "local_tts_available", staticmethod(lambda: True))

    def play(path, priority_level, utt=None):
        heard.append(os.path.basename(path))
        return True
    engine._play = play
    engine._speak_local = lambda text, slow=False, utt=None: heard.append(text) or True
    engine._generate_background = lambda *a: None
    engine._running = True
    t = threading.Thread(target=engine._run, daemon=True)
    t.start()
    yield engine, heard
    engine._running = False
    t.join(3)


def idle(engine):
    assert engine.wait_until_idle(3)


# ── Mute ──────────────────────────────────────────────

def test_mute_queues_only_a_tone_and_drops_pending_speech(engine):
    engine.say("Chair, ahead", None, "medium")
    utt = engine.speak("reading chunk", Config.VOICE_EN)
    engine.mute(cue=True)
    assert engine.muted
    assert [(item[2], item[4]) for item in queued(engine)] == [(CUE_MUTE, "cue")]
    assert utt.reason == "muted"


def test_nothing_is_spoken_after_muting(engine):
    engine.mute(cue=True)
    engine.say("Person, ahead", None, "high")
    engine.say_text("A long answer", None)
    engine.say_raw("raw", Config.VOICE_EN)
    assert engine.speak("chunk", Config.VOICE_EN).reason == "muted"
    assert [item[2] for item in queued(engine)] == [CUE_MUTE]


def test_danger_alerts_and_sos_feedback_still_play_while_muted(engine):
    engine.mute()
    engine.say("Stop! Obstacle ahead", None, "danger")
    engine.say_lang("Sending help", "en", "high")
    assert {item[2] for item in queued(engine)} == {"Stop! Obstacle ahead", "Sending help"}


def test_mute_can_silence_danger_too_when_configured(engine, monkeypatch):
    monkeypatch.setattr(Config, "MUTE_ALLOWS_DANGER", False)
    engine.mute()
    engine.say("Stop! Obstacle ahead", None, "danger")
    assert queued(engine) == []


def test_mute_keeps_queued_sos_feedback(engine):
    engine.say_lang("Sending help", "en", "high")
    engine.say("Chair, ahead", None, "medium")
    engine.mute(cue=True)
    assert [item[2] for item in queued(engine)] == [CUE_MUTE, "Sending help"]


def test_unmute_confirms_with_tone_and_words(engine):
    engine.mute()
    engine.unmute(announce=True)
    assert not engine.muted
    assert [item[2] for item in queued(engine)] == [CUE_UNMUTE, ASSISTANT_PHRASES["sound_on"][0]]


def test_toggle_returns_the_one_state_and_repeats_are_harmless(engine):
    assert engine.toggle_mute() is True and engine.muted
    engine.mute(cue=True)                                    # already muted: no second tone
    assert [item[2] for item in queued(engine)] == [CUE_MUTE]
    assert engine.toggle_mute() is False and not engine.muted


def test_voice_thread_plays_the_tone_but_not_speech_queued_before_mute(running):
    engine, heard = running
    engine._queue.put((2, time.time(), "stale chatter", Config.VOICE_EN, False))   # already dequeued race
    engine.mute(cue=True)
    idle(engine)
    assert heard == [f"{CUE_MUTE}.wav"]
    engine.unmute(announce=True)
    idle(engine)
    assert heard[1:] == [f"{CUE_UNMUTE}.wav", ASSISTANT_PHRASES["sound_on"][0]]


def test_item_dequeued_just_as_mute_lands_is_skipped(running, monkeypatch):
    engine, heard = running
    engine._muted = True                                     # muted after say() queued it
    engine._queue.put((1, time.time(), "Person, ahead", Config.VOICE_EN, False))
    idle(engine)
    assert heard == []


def test_cue_file_is_a_short_valid_wav(engine, tmp_path):
    from basira.speech.tts import write_cue
    path = tmp_path / "c.wav"
    write_cue(str(path), rising=True)
    with wave.open(str(path)) as w:
        assert w.getnchannels() == 1 and 0.1 < w.getnframes() / w.getframerate() < 0.5


def test_muting_while_a_chunk_plays_ends_reading_as_muted(engine):
    utt = Utterance("chunk", Config.VOICE_EN)
    engine._current = utt
    engine._speak_dynamic = lambda *a, **k: (engine.mute(), False)[1]    # mute lands mid-playback
    assert engine._speak_utterance(utt, 1) == "muted"                   # not "interrupted": no retry


# ── Stop reading ──────────────────────────────────────

class FakeVoice:
    def __init__(self):
        self.said, self.pending = [], []

    def speak(self, text, voice, slow=False, local_only=False, priority="high"):
        utt = Utterance(text, voice, slow, local_only)
        self.pending.append(utt)
        return utt

    def cancel(self, utt):
        utt.cancelled = True
        utt.finish("cancelled")

    def say(self, en, ar=None, priority="medium"):
        self.said.append(en)

    say_text = say

    def wait_until_idle(self, timeout=10):
        return True

    @staticmethod
    def local_tts_available():
        return True


@pytest.fixture
def assistant(monkeypatch):
    from basira.assistant.assistant import Assistant
    monkeypatch.setattr(Config, "MEMORY_ENABLED", False)
    a = Assistant(streamer=None, detector=None, voice=FakeVoice())
    yield a
    a.stop()


def result_of(text):
    from basira.vision.ocr_service import OcrResult, TextBlock
    return OcrResult(text=text, blocks=[TextBlock(text, None, 90.0, "latin", "ltr")], confidence=90.0)


def wait_for(pred, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.01)
    return False


def test_spoken_stop_cuts_the_chunk_at_once_and_confirms(assistant):
    a = assistant
    a.reading.load(result_of("A long paragraph being read."))
    assert wait_for(lambda: a.voice.pending)
    a.run_command("read_stop", "stop reading")
    assert a.voice.pending[0].reason == "cancelled" and not a.reading_active()
    assert a.voice.said == [ASSISTANT_PHRASES["ocr_stopped"][0]]


def test_stop_with_nothing_playing_says_nothing(assistant):
    assistant.run_command("read_stop", "stop")
    assert assistant.voice.said == []


def test_button_stop_is_silent(assistant):
    a = assistant
    a.reading.load(result_of("Text."))
    assert wait_for(lambda: a.voice.pending)
    assert a.stop_reading() is True and a.voice.said == []      # the press itself is the feedback


def test_stop_while_ocr_is_still_running_cancels_it(assistant):
    """Regression: "stop" right after "read this" was ignored and the text was read anyway."""
    a = assistant
    a._ocr_cancel = cancel = threading.Event()                    # _do_read in progress
    assert a.ocr_in_progress()
    a.run_command("read_stop", "stop")
    assert cancel.is_set() and a.voice.said == [ASSISTANT_PHRASES["ocr_stopped"][0]]


def test_voice_pipeline_routes_stop_during_ocr():
    from basira.voice_command.module import VoiceCommandModule
    m = VoiceCommandModule.__new__(VoiceCommandModule)
    reading = type("R", (), {"active": False, "has_text": lambda self: False})()
    m.assistant = type("A", (), {"reading": reading, "ocr_in_progress": lambda self: True})()
    assert m._has_reading()


def test_new_request_while_busy_still_stops_reading(assistant):
    a = assistant
    a.reading.load(result_of("Text."))
    assert wait_for(lambda: a.voice.pending)
    a._user_pending = True                                        # the read job hasn't finished yet
    a.describe()
    assert not a.reading_active() and a.voice.said == [ASSISTANT_PHRASES["busy"][0]]


# ── Display / keys share the engine's state ───────────

def test_display_hud_reads_the_engine_mute_state(engine):
    from basira.ui.display import DisplayLoop
    d = DisplayLoop(None, None, engine)
    assert not hasattr(d, "_muted")
    engine.mute()
    assert d.voice.muted


def test_headless_m_key_toggles_with_feedback(engine):
    from basira.ui.headless import HeadlessLoop
    loop = HeadlessLoop(None, None, engine)
    loop.handle_key("m")
    assert engine.muted and [i[2] for i in queued(engine)] == [CUE_MUTE]
    loop.handle_key("m")
    assert not engine.muted
