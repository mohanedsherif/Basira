"""Speech: priorities, expiry, reading aloud, offline engines and audio-device failures."""

import os
import threading
import time
import wave

import pytest

from basira.config import Config
from basira.speech import phrases, tts
from basira.speech import voice as voice_module


class ScriptedPlayer:
    """Plays instantly or for `duration` seconds, honouring interruption."""

    def __init__(self, duration=0.0, result="done"):
        self.duration, self.result = duration, result
        self.played, self.interrupted, self.ok = [], [], True

    def play(self, path, should_stop):
        self.played.append(path)
        end = time.monotonic() + self.duration
        while time.monotonic() < end:
            if should_stop():
                self.interrupted.append(path)
                return "interrupted"
            time.sleep(0.005)
        return self.result

    def close(self):
        pass


class WritingEngine:
    name = "fake"

    def __init__(self, can_speak=("en", "ar")):
        self.can_speak, self.calls = can_speak, []

    def synthesize(self, text, lang, path):
        self.calls.append((text, lang))
        if lang not in self.can_speak:
            return False
        with open(path, "wb") as fh:
            fh.write(b"RIFF" + b"0" * 200)
        return True


class SlowEngine(WritingEngine):
    """Synthesis takes `slow` seconds for texts containing a marker; the file carries the text,
    so a player can tell sentences apart."""

    def __init__(self, slow=None):
        super().__init__()
        self.slow = slow or {}

    def synthesize(self, text, lang, path):
        self.calls.append((text, lang))
        for marker, seconds in self.slow.items():
            if marker in text:
                time.sleep(seconds)
        with open(path, "wb") as fh:
            fh.write(b"RIFF" + text.encode("utf-8") + b"0" * 200)
        return True


class TextPlayer(ScriptedPlayer):
    """Records the sentence in each file and plays sentences containing 'long' for `long` s."""

    def __init__(self, long=0.0):
        super().__init__()
        self.long, self.order = long, []

    def play(self, path, should_stop):
        with open(path, "rb") as fh:
            text = fh.read()[4:].rstrip(b"0").decode("utf-8")
        self.order.append(text)
        self.duration = self.long if "long" in text else 0.0
        return super().play(path, should_stop)


@pytest.fixture
def engine(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "AUDIO_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(Config, "LANGUAGE", "en")
    monkeypatch.setattr(Config, "TTS_ENGINE", "null")
    monkeypatch.setattr(Config, "AUDIO_OUTPUT", "null")
    v = voice_module.VoiceEngine()
    v._engines = [WritingEngine()]
    v._player = ScriptedPlayer()
    yield v
    v.stop()


def spoken_files(v):
    return len(v._player.played)


def wait_for(cond, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.005)
    return False


def test_say_never_blocks_the_caller(engine):
    engine._player = ScriptedPlayer(duration=1.0)
    engine.start()
    started = time.monotonic()
    for i in range(50):
        engine.say(f"object {i}", None, "medium")
    assert time.monotonic() - started < 0.2


def test_danger_interrupts_lower_priority_playback(engine):
    engine._player = ScriptedPlayer(duration=2.0)
    engine.start()
    engine.say("Chair ahead", None, "medium")
    assert wait_for(lambda: engine._playing_priority == 2)
    engine.say("Danger! Car is very close", None, "danger")
    assert wait_for(lambda: len(engine._player.interrupted) == 1)
    assert wait_for(lambda: len(engine._player.played) == 2), "the danger message must follow"


def test_lower_priority_does_not_interrupt(engine):
    engine._player = ScriptedPlayer(duration=0.3)
    engine.start()
    engine.say("Car ahead", None, "danger")
    assert wait_for(lambda: engine._playing_priority == 0)
    engine.say("Cup", None, "low")
    time.sleep(0.5)
    assert engine._player.interrupted == []


def test_identical_message_is_not_queued_twice(engine):
    for _ in range(5):
        engine.say("Person ahead", None, "high")
    assert engine._queue.qsize() == 1


def test_alert_queue_stays_bounded_but_danger_always_gets_in(engine):
    for i in range(10):
        engine.say(f"medium {i}", None, "medium")
    assert engine._queue.qsize() == voice_module.MAX_QUEUE_SIZE
    engine.say("danger", None, "danger")
    assert any(item.text == "danger" for _, _, item in engine._queue.queue)


def test_expired_alert_is_dropped_not_spoken_late(engine, monkeypatch):
    monkeypatch.setattr(Config, "SPEECH_TTL", 0.01)
    engine.say("Car on your left", None, "high")
    time.sleep(0.05)
    engine.start()
    time.sleep(0.2)
    assert spoken_files(engine) == 0


def test_long_text_is_read_to_the_end(engine):
    """Regression: the queue used to expire everything after 2 s, cutting off OCR at line 3."""
    engine._player = ScriptedPlayer(duration=0.05)
    engine.start()
    lines = [f"line {i}" for i in range(60)]
    for line in lines:
        engine.read_aloud(line)
    assert wait_for(lambda: engine.spoken_count == 60, 10)
    assert list(engine.spoken_log) == lines, "reading must stay in order"


def test_alert_interrupts_reading_and_reading_resumes(engine):
    engine._player = ScriptedPlayer(duration=0.2)
    engine.start()
    for line in ("first", "second"):
        engine.read_aloud(line)
    assert wait_for(lambda: engine._playing_priority == 2.5)
    engine.say("Car ahead", None, "danger")
    assert wait_for(lambda: engine.spoken_count >= 3, 5)
    log = list(engine.spoken_log)
    assert "Car ahead" in log and "second" in log
    assert wait_for(lambda: list(engine.spoken_log).count("first") == 2), "the interrupted line repeats"


def test_alerts_are_not_blocked_by_a_long_reading_queue(engine):
    for i in range(20):
        engine.read_aloud(f"line {i}")
    engine.say("Chair ahead", None, "medium")
    assert any(item.text == "Chair ahead" for _, _, item in engine._queue.queue)


def test_arabic_goes_to_the_arabic_voice(engine, monkeypatch):
    monkeypatch.setattr(Config, "LANGUAGE", "ar")
    engine.start()
    engine.say("Person", "شخص", "high")
    assert wait_for(lambda: engine.spoken_count == 1)
    assert engine._engines[0].calls == [("شخص", "ar")]


def test_both_languages_speak_both(engine, monkeypatch):
    monkeypatch.setattr(Config, "LANGUAGE", "both")
    engine.start()
    engine.say("Person", "شخص", "high")
    assert wait_for(lambda: engine.spoken_count == 2)


def test_falls_back_to_english_when_no_arabic_voice_exists(engine, monkeypatch):
    monkeypatch.setattr(Config, "LANGUAGE", "ar")
    engine._engines = [WritingEngine(can_speak=("en",))]
    engine.start()
    engine.say("Person ahead", "شخص أمامك", "danger")
    assert wait_for(lambda: engine.spoken_count == 1), "silence is worse than the wrong language"
    assert ("Person ahead", "en") in engine._engines[0].calls


def test_failed_synthesis_is_reported_and_the_thread_survives(engine):
    class Broken:
        name = "broken"

        def synthesize(self, text, lang, path):
            raise RuntimeError("boom")

    engine._engines = [Broken()]
    engine.start()
    engine.say("first", None, "high")
    assert wait_for(lambda: engine.failed_count == 1)
    engine._engines = [WritingEngine()]
    engine.say("second", None, "high")
    assert wait_for(lambda: engine.spoken_count == 1)
    assert engine.status()["last_error"]


def test_failed_one_off_text_is_never_logged(engine, capsys):
    """Read text (OCR) is private: a synthesis failure names its length, not its words."""
    engine._engines = [WritingEngine(can_speak=())]
    engine.start()
    engine.say("Account number 1234 5678", None, "high")
    assert wait_for(lambda: engine.failed_count == 1)
    assert "1234" not in engine.status()["last_error"]
    assert "1234" not in capsys.readouterr().out


def test_next_engine_is_used_when_the_first_cannot_speak(engine):
    first, second = WritingEngine(can_speak=()), WritingEngine()
    engine._engines = [first, second]
    engine.start()
    engine.say("hello", None, "high")
    assert wait_for(lambda: engine.spoken_count == 1)
    assert first.calls and second.calls


def test_missing_audio_device_keeps_the_cache(engine):
    """Regression: every failed play used to delete the cached audio file."""
    engine._player = ScriptedPlayer(result="no_device")
    engine.start()
    engine.say(*phrases.READY, "high")
    assert wait_for(lambda: engine.failed_count == 1)
    assert [f for f in os.listdir(Config.AUDIO_CACHE_DIR) if f.endswith(".wav")]


def test_corrupt_cache_file_is_removed(engine):
    engine._player = ScriptedPlayer(result="corrupt")
    path = os.path.join(Config.AUDIO_CACHE_DIR, "bad.wav")
    open(path, "wb").write(b"x")
    engine._play(path, 2)
    assert not os.path.exists(path)


def test_fixed_phrase_is_cached_and_dynamic_text_is_not(engine):
    engine.start()
    engine.say(*phrases.READY, "high")
    assert wait_for(lambda: engine.spoken_count == 1)
    engine.say_en_only("EXIT 12 on the sign", "high")
    assert wait_for(lambda: engine.spoken_count == 2)
    assert len([f for f in os.listdir(Config.AUDIO_CACHE_DIR) if f.endswith(".wav")]) == 1


def test_second_use_of_a_phrase_needs_no_synthesis(engine):
    engine.start()
    engine.say(*phrases.READY, "high")
    assert wait_for(lambda: engine.spoken_count == 1)
    engine.say(*phrases.READY, "high")
    assert wait_for(lambda: engine.spoken_count == 2)
    assert len(engine._engines[0].calls) == 1


class FailingPlayer(ScriptedPlayer):
    def __init__(self):
        super().__init__(result="no_device")
        self.ok = False


@pytest.mark.parametrize("player, expected", [(ScriptedPlayer, 0), (FailingPlayer, 1)])
def test_say_command_exit_status_reports_playback(tmp_path, monkeypatch, player, expected):
    """BUG-005 regression: `python -m basira.speech.voice --say` (verify_pi.sh's speaker check)
    always exited 0, so a Pi with no working audio output passed."""
    monkeypatch.setattr(Config, "AUDIO_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(Config, "LANGUAGE", "en")
    monkeypatch.setattr(voice_module, "build_engines", lambda: [WritingEngine()])
    monkeypatch.setattr(voice_module, "build_player", lambda: player())
    monkeypatch.setattr("sys.argv", ["voice", "--say", "Basira audio test"])
    with pytest.raises(SystemExit) as stopped:
        voice_module.main()
    assert stopped.value.code == expected


def test_say_command_fails_without_any_speech_engine(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "AUDIO_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(voice_module, "build_engines", lambda: [])
    monkeypatch.setattr(voice_module, "build_player", lambda: ScriptedPlayer())
    monkeypatch.setattr("sys.argv", ["voice", "--say", "Basira audio test"])
    with pytest.raises(SystemExit) as stopped:
        voice_module.main()
    assert stopped.value.code == 1


def test_urgent_phrases_are_in_the_prewarm_set(engine, monkeypatch):
    """Regression: 'Danger! ...' and all person phrases used to miss the cache every time."""
    cacheable = engine._cacheable_phrases()
    for en, _ in (phrases.danger_phrase("car"), phrases.danger_phrase("person"), phrases.danger_phrase("chair"),
                  phrases.MUTED,
                  phrases.person_phrase(phrases.DIRECTIONS[1]), phrases.DETECTION_DOWN, phrases.CAMERA_DOWN):
        assert (en, Config.VOICE_EN) in cacheable


def test_no_distance_phrases_without_calibration_or_distance_model(engine, monkeypatch, tmp_path):
    monkeypatch.setattr(Config, "DISTANCE_MODEL_FILE", str(tmp_path / "missing.json"))
    assert not [t for t, _ in engine._cacheable_phrases() if "meters" in t]


def test_shipped_distance_model_alone_gives_no_metre_phrases(engine, monkeypatch, tmp_path):
    """models/distance/distance_model.json ships with the release, but it has never passed a
    check on the glasses (the Pi's tape check gave 127 % error): by default no metres."""
    from basira.perception import distance as dist
    monkeypatch.setattr(Config, "DISTANCE_MODE", "auto")
    monkeypatch.setattr(Config, "CALIBRATION_FILE", str(tmp_path / "no-calibration.json"))
    dist._cache["key"] = None
    assert dist.load_distance_model(), "the shipped model is still loadable for evaluation"
    assert not [t for t, _ in engine._cacheable_phrases() if "meters" in t]


def test_distance_phrases_are_cached_when_the_model_is_opted_in(engine, monkeypatch, tmp_path):
    from basira.perception import distance as dist
    monkeypatch.setattr(Config, "DISTANCE_MODE", "model")
    monkeypatch.setattr(Config, "CALIBRATION_FILE", str(tmp_path / "no-calibration.json"))
    dist._cache["key"] = None
    assert "Someone is 3 meters ahead of you" in {t for t, _ in engine._cacheable_phrases()}


def wav_files():
    return {f for f in os.listdir(Config.AUDIO_CACHE_DIR) if f.endswith(".wav")}


def test_arabic_alerts_stay_cached_after_a_language_switch(engine, monkeypatch):
    """Roadmap 2.2 / BUG-010: the cacheable set was fixed at start for the start language,
    so after switching to Arabic every Arabic alert was synthesised again and deleted."""
    engine.start()                                     # started in English
    monkeypatch.setattr(Config, "LANGUAGE", "ar")
    danger_en, danger_ar = phrases.danger_phrase("car")
    engine.say(danger_en, danger_ar, "danger")
    assert wait_for(lambda: engine.spoken_count == 1)
    engine.say(danger_en, danger_ar, "danger")
    assert wait_for(lambda: engine.spoken_count == 2)
    assert engine._engines[0].calls == [(danger_ar, "ar")]           # synthesised once, then cached
    assert engine._offline_cache_path(danger_ar, "ar").rsplit(os.sep, 1)[-1] in wav_files()


def test_language_change_prewarms_the_new_language_in_the_background(engine, monkeypatch):
    engine.start()
    monkeypatch.setattr(Config, "LANGUAGE", "ar")
    engine.language_changed()
    danger_ar = phrases.danger_phrase("car")[1]
    assert wait_for(lambda: os.path.exists(engine._offline_cache_path(danger_ar, "ar")), timeout=10)
    assert not any(lang == "en" for _, lang in engine._engines[0].calls)   # only the new language


def test_prewarm_covers_only_the_languages_in_use(engine, monkeypatch):
    monkeypatch.setattr(Config, "LANGUAGE", "en")
    engine.prewarm_offline()
    assert {lang for _, lang in engine._engines[0].calls} == {"en"}


def test_prewarm_synthesises_each_phrase_once(engine):
    new, total = engine.prewarm_offline()
    assert new == total > 100
    assert engine.prewarm_offline()[0] == 0


def test_prune_removes_leftover_tmp_files_and_caps_the_cache(engine, monkeypatch):
    monkeypatch.setattr(Config, "AUDIO_CACHE_MAX_FILES", 2)
    for name in ("a.mp3", "b.wav", "c.wav", "d.mp3.tmp"):
        open(os.path.join(Config.AUDIO_CACHE_DIR, name), "wb").write(b"x")
    engine._prune_cache()
    remaining = os.listdir(Config.AUDIO_CACHE_DIR)
    assert len(remaining) == 2 and not any(n.endswith(".tmp") for n in remaining)


def queued_texts(v):
    return [item.text for _, _, item in list(v._queue.queue)]


def test_mute_silences_ordinary_speech(engine):
    engine.mute()
    before = engine._queue.qsize()           # the "voice muted" notice itself
    engine.say("Chair, ahead", None, "medium")
    engine.say("Someone is ahead of you", None, "high")
    engine.say("It's red", None, "low")
    engine.read_aloud("a long sign")
    assert engine._queue.qsize() == before
    engine.unmute()
    with engine._lock:                       # the engine is not running: drop the two notices
        engine._queue.queue.clear()
        engine._in_queue.clear()
    engine.say("Chair, ahead", None, "medium")
    assert "Chair, ahead" in queued_texts(engine)


def test_mute_never_silences_danger_warnings(engine):
    """BUG-001 regression: mute used to drop "Danger! ... stop immediately" as well."""
    engine.mute()
    engine.say("Danger! Car is very close, stop immediately", "خطر!", "danger")
    assert "Danger! Car is very close, stop immediately" in queued_texts(engine)


@pytest.mark.parametrize("phrase", [phrases.CAMERA_DOWN, phrases.DETECTION_DOWN, phrases.SOS_FAILED,
                                    phrases.CAMERA_UP, phrases.DETECTION_UP, phrases.SOS_SENT,
                                    phrases.SOS_QUEUED, phrases.SOS_NOT_CONFIGURED])
def test_mute_never_silences_system_and_sos_messages(engine, phrase):
    """BUG-001 regression: a muted user must still hear that warnings stopped or resumed, and
    what happened to an SOS. These are said at "high" or "danger"; neither may be muted."""
    engine.mute()
    engine.say(*phrase, "high")
    assert phrase[0] in queued_texts(engine)


def test_danger_is_not_delayed_by_a_slow_synthesis(engine):
    """Roadmap 2.1 / BUG-011: one thread used to synthesise and play, so a danger alert waited
    for a long OCR line to be synthesised first."""
    engine._engines = [SlowEngine(slow={"long sign": 1.5})]
    engine._player = TextPlayer()
    engine.start()
    engine.read_aloud("a long sign with many words")
    time.sleep(0.1)                                   # the long text is being synthesised now
    engine.say("Danger! Car is very close, stop immediately", None, "danger")
    assert wait_for(lambda: "Danger! Car is very close, stop immediately" in engine.spoken_log, timeout=0.8)
    assert "a long sign with many words" not in engine.spoken_log
    assert wait_for(lambda: "a long sign with many words" in engine.spoken_log, timeout=3)


def test_ordinary_speech_waits_while_a_critical_alert_is_synthesised(engine):
    engine._engines = [SlowEngine(slow={"Danger": 0.4})]
    engine._player = TextPlayer()
    engine.start()
    engine.say("Danger! Bus is very close, stop immediately", None, "danger")
    time.sleep(0.05)
    engine.say("Chair, ahead", None, "medium")        # ready long before the danger alert
    assert wait_for(lambda: len(engine._player.order) == 2, timeout=3)
    assert engine._player.order == ["Danger! Bus is very close, stop immediately", "Chair, ahead"]


def test_critical_alert_interrupts_reading_once_it_is_ready(engine):
    engine._engines = [SlowEngine(slow={"Danger": 0.3})]
    engine._player = TextPlayer(long=2.0)
    engine.start()
    engine.read_aloud("a long page of text")
    assert wait_for(lambda: engine._playing_priority == 2.5)
    engine.say("Danger! Car is very close, stop immediately", None, "danger")
    assert wait_for(lambda: "Danger! Car is very close, stop immediately" in engine._player.order, timeout=1.5)
    assert engine._player.interrupted                 # the reading was cut, not finished first
    assert wait_for(lambda: engine._player.order.count("a long page of text") == 2, timeout=3)


def test_synthesis_lanes_keep_working_after_an_engine_error(engine):
    class Exploding(WritingEngine):
        def synthesize(self, text, lang, path):
            if "boom" in text:
                raise RuntimeError("engine crashed")
            return super().synthesize(text, lang, path)
    engine._engines = [Exploding()]
    engine.start()
    engine.say("boom", None, "danger")
    engine.read_aloud("boom page")
    assert wait_for(lambda: engine.failed_count == 2)
    engine.say("Danger! Car is very close, stop immediately", None, "danger")
    engine.read_aloud("a calm page")
    assert wait_for(lambda: {"Danger! Car is very close, stop immediately", "a calm page"} <= set(engine.spoken_log))


def test_queue_cap_counts_alerts_still_being_synthesised(engine):
    engine._engines = [SlowEngine(slow={"ahead": 0.5})]
    engine._player = TextPlayer()
    engine.start()
    engine.say("Someone is ahead of you", None, "high")
    engine.say("Dog nearby, ahead", None, "high")
    time.sleep(0.1)                                   # both are now in synthesis, not queued
    engine.say("Stop sign, ahead", None, "high")      # over the cap: must still be refused
    assert wait_for(lambda: len(engine.spoken_log) == 2, timeout=3)
    time.sleep(0.6)
    assert "Stop sign, ahead" not in engine.spoken_log


def test_sos_confirmation_outlives_a_long_danger_alert(engine, monkeypatch):
    """Phase 1 review: SOS and system messages used the 2 s alert expiry, so "Emergency alert
    sent" queued behind a long danger warning expired and was never heard."""
    monkeypatch.setattr(Config, "SPEECH_TTL", 0.1)
    engine._player = ScriptedPlayer(duration=0.4)
    engine.start()
    engine.say("Danger! Car is very close, stop immediately", None, "danger")
    assert wait_for(lambda: engine._playing_priority == 0)
    engine.say(*phrases.SOS_SENT, "high")
    engine.say("Someone is ahead of you", None, "high")      # ordinary alert: may expire
    assert wait_for(lambda: phrases.SOS_SENT[0] in engine.spoken_log, timeout=3)
    assert "Someone is ahead of you" not in engine.spoken_log


def test_system_messages_are_not_dropped_by_the_queue_cap(engine):
    engine.say("Someone is ahead of you", None, "high")
    engine.say("Dog nearby, on your left", None, "high")
    assert engine._queue.qsize() == voice_module.MAX_QUEUE_SIZE
    engine.say("Stop sign, ahead", None, "high")              # ordinary alert: dropped, queue full
    engine.say(*phrases.CAMERA_UP, "high")
    engine.say(*phrases.SOS_QUEUED, "high")
    texts = queued_texts(engine)
    assert "Stop sign, ahead" not in texts
    assert phrases.CAMERA_UP[0] in texts and phrases.SOS_QUEUED[0] in texts


def test_muting_and_unmuting_are_announced(engine):
    engine.mute()
    assert phrases.MUTED[0] in queued_texts(engine)
    assert "Danger warnings stay on" in phrases.MUTED[0]
    engine.toggle_mute()
    assert not engine.muted and phrases.UNMUTED[0] in queued_texts(engine)


def test_concurrent_callers_do_not_corrupt_state(engine):
    engine.start()
    workers = [threading.Thread(target=lambda n=n: [engine.say(f"w{n} {i}", None, "medium") for i in range(200)])
               for n in range(6)]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    assert engine._thread.is_alive()


@pytest.mark.parametrize("rate,factor", [("+10%", 1.1), ("-20%", 0.8), ("0%", 1.0), ("fast", 1.0), ("+500%", 2.0)])
def test_rate_factor(rate, factor):
    assert tts.rate_factor(rate) == pytest.approx(factor)


def test_rate_is_part_of_the_cache_key(engine, monkeypatch):
    first = engine._offline_cache_path("hello", "en")
    monkeypatch.setattr(Config, "VOICE_RATE", "+30%")
    assert engine._offline_cache_path("hello", "en") != first


def test_engine_selection():
    assert tts.build_engines("null") == []
    assert [e.name for e in tts.build_engines("auto")] == ["piper", "espeak", "sapi"]
    with pytest.raises(ValueError):
        tts.build_engines("alexa")


def test_pygame_player_reports_no_device_instead_of_raising(monkeypatch, tmp_path):
    pygame = pytest.importorskip("pygame")
    monkeypatch.setattr(pygame.mixer, "get_init", lambda: None)

    def no_device(*a, **k):
        raise pygame.error("ALSA: Couldn't open audio device")

    monkeypatch.setattr(pygame.mixer, "init", no_device)
    player = tts.PygamePlayer()
    assert player.play(str(tmp_path / "a.wav"), lambda: False) == "no_device"
    assert player.ok is False


def test_pygame_player_retries_the_device_after_a_delay(monkeypatch, tmp_path):
    pygame = pytest.importorskip("pygame")
    monkeypatch.setattr(pygame.mixer, "get_init", lambda: None)
    attempts = []

    def no_device(*a, **k):
        attempts.append(1)
        raise pygame.error("no device")

    monkeypatch.setattr(pygame.mixer, "init", no_device)
    monkeypatch.setattr(Config, "AUDIO_RETRY_SECONDS", 0.05)
    player = tts.PygamePlayer()
    player.play("x", lambda: False)
    player.play("x", lambda: False)
    assert len(attempts) == 1, "must not hammer a missing device on every sentence"
    time.sleep(0.08)
    player.play("x", lambda: False)
    assert len(attempts) == 2


def _piper_ready(lang):
    return tts.PiperEngine().available(lang)


@pytest.mark.parametrize("lang,text", [("en", "Person ahead"), ("ar", "شخص أمامك")])
def test_piper_really_synthesises(lang, text, tmp_path):
    if not _piper_ready(lang):
        pytest.skip("piper-tts or the voice model is not installed")
    path = tmp_path / "out.wav"
    assert tts.PiperEngine().synthesize(text, lang, path)
    with wave.open(str(path)) as wav:
        assert wav.getnframes() / wav.getframerate() > 0.3


def test_sapi_text_cannot_inject_powershell(tmp_path):
    if os.name != "nt":
        pytest.skip("Windows only")
    marker = tmp_path / "pwned.txt"
    path = tmp_path / "out.wav"
    evil = f"'; New-Item '{marker}'; '"
    assert tts.SapiEngine().synthesize(evil, "en", path)
    assert not marker.exists()
    assert path.stat().st_size > 100


def test_sapi_reports_a_missing_language(tmp_path):
    if os.name != "nt":
        pytest.skip("Windows only")
    assert tts.SapiEngine().synthesize("x", "zz", tmp_path / "o.wav") is False


def test_the_start_of_each_reading_is_recorded_and_alerts_do_not_overwrite_it(engine):
    # Per-reading speech latency for the OCR validation (status()["last_reading_start"]).
    engine.start()
    assert engine.status()["last_reading_start"] is None
    engine.read_aloud("Exit, floor two")
    assert wait_for(lambda: engine.status()["last_reading_start"] is not None)
    first = dict(engine.status()["last_reading_start"])
    assert first["latency_ms"] >= 0 and first["at"] >= first["queued_at"]
    engine.say("Chair ahead", priority="high")
    assert wait_for(lambda: engine.spoken_count == 2)
    assert engine.status()["last_reading_start"] == first


# ── on_done: what really became of a sentence ────────────────────────────

NAME = "Mohanad is in front of you"


def test_on_done_reports_spoken_only_after_playback(engine):
    engine._player = ScriptedPlayer(duration=0.2)
    engine.start()
    outcomes = []
    engine.say(NAME, None, "medium", on_done=outcomes.append)
    assert wait_for(lambda: engine._playing_priority == 2)
    assert outcomes == [], "playing is not yet heard"
    assert wait_for(lambda: outcomes == ["spoken"])


def test_on_done_reports_an_interruption_by_danger(engine):
    engine._player = ScriptedPlayer(duration=1.0)
    engine.start()
    outcomes = []
    engine.say(NAME, None, "medium", on_done=outcomes.append)
    assert wait_for(lambda: engine._playing_priority == 2)
    engine.say("Danger! Car is very close", None, "danger")
    assert wait_for(lambda: outcomes == ["interrupted"])
    assert wait_for(lambda: len(engine._player.played) == 2), "the danger message is played"


def test_on_done_reports_every_way_a_sentence_is_dropped(engine, monkeypatch):
    got = {}

    def say(key, text, priority="medium", **kw):
        engine.say(text, None, priority, on_done=lambda outcome: got.setdefault(key, []).append(outcome), **kw)
    say("first", "one")
    say("duplicate", "one")
    say("second", "two")
    say("full", "three")
    say("danger", "Danger!", "danger")                  # drains what waits below it
    engine._muted = True
    say("muted", "four")
    engine._muted = False
    assert got == {"duplicate": ["duplicate"], "full": ["queue_full"], "first": ["superseded"],
                   "second": ["superseded"], "muted": ["muted"]}


def test_on_done_reports_slow_synthesis_and_dead_audio(engine, monkeypatch):
    monkeypatch.setattr(Config, "SPEECH_TTL", 0.1)
    engine._engines = [SlowEngine({"slow": 0.3})]
    engine.start()
    outcomes = []
    engine.say("slow name", None, "medium", on_done=outcomes.append)
    assert wait_for(lambda: outcomes == ["expired"])
    monkeypatch.setattr(Config, "SPEECH_TTL", 5.0)
    engine._player = ScriptedPlayer(result="failed")
    engine.say("no speaker", None, "medium", on_done=outcomes.append)
    assert wait_for(lambda: outcomes == ["expired", "failed"])


def test_a_sentence_that_is_no_longer_true_is_not_played(engine):
    engine._engines = [SlowEngine({"Mohanad": 0.2})]
    engine.start()
    true, outcomes = [True], []
    engine.say(NAME, None, "medium", on_done=outcomes.append, valid=lambda: true[0])
    assert wait_for(lambda: engine._engines[0].calls)
    true[0] = False                                     # the person left during the synthesis
    assert wait_for(lambda: outcomes == ["invalid"])
    assert spoken_files(engine) == 0


def test_a_failing_callback_never_stops_the_voice(engine):
    engine.start()
    engine.say("one", None, "medium", on_done=lambda outcome: 1 / 0)
    engine.say("two", None, "medium")
    assert wait_for(lambda: engine.spoken_count == 2)


def test_names_of_enrolled_people_are_synthesised_before_they_are_needed(engine):
    """Regression: a name was synthesised when the person appeared; cold Piper took longer than the
    sentence stays valid, so it was dropped every time and never cached."""
    people = [("Mohanad", "مهند")]
    engine.prepare_names(people)
    assert wait_for(lambda: len(engine._engines[0].calls) == 3)
    assert (NAME, "en") in engine._engines[0].calls
    engine._engines[0].calls.clear()
    engine.start()
    outcomes = []
    engine.say(*phrases.person_phrase(("ahead", "أمامك"), None, *people[0]), "medium", on_done=outcomes.append)
    assert wait_for(lambda: outcomes == ["spoken"])
    assert engine._engines[0].calls == [], "played from the cache"
    files = set(os.listdir(Config.AUDIO_CACHE_DIR))
    engine.prepare_names([])                            # no longer enrolled: the audio goes too
    assert len(files) - len(os.listdir(Config.AUDIO_CACHE_DIR)) == 3


def test_both_languages_count_as_heard_when_one_was(engine):
    outcomes = []
    delivery = voice_module.Delivery(2, outcomes.append)
    delivery.settle("spoken")
    assert outcomes == []
    delivery.settle("expired")
    assert outcomes == ["spoken"]


def test_name_phrases_are_natural_and_strangers_stay_anonymous():
    ahead, left = phrases.DIRECTIONS[1], phrases.DIRECTIONS[0]
    assert phrases.person_phrase(ahead, None, "Mohanad", "مهند") == ("Mohanad is in front of you", "مهند أمامك")
    assert phrases.person_phrase(left, None, "Mohanad", None) == ("Mohanad is on your left", "Mohanad على يسارك")
    assert phrases.person_phrase(ahead)[0] == "Someone is ahead of you"
