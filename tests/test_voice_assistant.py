"""Voice assistant: command matching, recording, offline transcription, sessions and the API.

Simulated audio throughout: the recorder's process is a fake that writes WAV files, and the
transcriber runs a stand-in script in a real child process. A real Vosk run is in
test_real_vosk_transcription, skipped unless a Vosk environment and model are given.
"""

import array
import os
import subprocess
import sys
import tempfile
import threading
import time
import wave

import pytest
import requests

from basira.api.server import ApiServer
from basira.config import Config
from basira.control.controller import Controller
from basira.services import sos as S
from basira.speech import phrases
from basira.voice_assistant import assistant as A
from basira.voice_assistant import intents, recorder as R
from basira.voice_assistant.recorder import Cancelled, PipeWireRecorder, Recording, VoiceError
from basira.voice_assistant.transcriber import Transcript, VoskTranscriber

TOKEN = "voice-token"


# ── Command matching ─────────────────────────────────

@pytest.mark.parametrize("text, action", [
    ("what can you see", intents.SUMMARY),
    ("what's in front of me", intents.SUMMARY),
    ("basira what can you see in front of me", intents.SUMMARY),
    ("the sierra what can you see in front of me", intents.SUMMARY),   # wake word misheard
    ("summarize the scene", intents.SUMMARY),
    ("summarise the scene", intents.SUMMARY),
    ("some reis the scene", intents.SUMMARY),          # "scene" still decides it
    ("describe my surroundings", intents.DESCRIBE),
    ("describes my surrounding", intents.DESCRIBE),
    ("the scribe my surroundings", intents.DESCRIBE),
    ("what is around me", intents.DESCRIBE),
    ("describe what you see", intents.DESCRIBE),        # more specific than "see"
    ("read this text", intents.READ),
    ("reed this text", intents.READ),
    ("what does this say", intents.READ),
    ("what does this sate", intents.READ),              # fuzzy phrase
    ("can you see any text", intents.READ),
    ("help me read this", intents.READ),                # an action wins over "help"
])
def test_supported_questions(text, action):
    assert intents.classify(text).action == action


@pytest.mark.parametrize("text", ["", "   ", "what time is it", "play some music", "hello", "uh"])
def test_unsupported_questions(text):
    intent = intents.classify(text)
    assert intent.action is None and not intent.emergency
    assert intent.label == "Not understood"


@pytest.mark.parametrize("text", ["help", "call an ambulance", "emergency", "send sos"])
def test_emergency_words_are_flagged_not_acted_on(text):
    intent = intents.classify(text)
    assert intent.action is None and intent.emergency


# ── WAV handling ─────────────────────────────────────

def _wav(path, samples, rate=16000, channels=1):
    data = array.array("h", samples)
    if sys.byteorder == "big":
        data.byteswap()
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(data.tobytes())


def test_reads_a_wav_whose_header_was_never_finished(tmp_path):
    path = tmp_path / "raw.wav"
    _wav(path, [100, -200, 300] * 1000)
    raw = bytearray(path.read_bytes())
    data_at = raw.index(b"data")
    raw[data_at + 4:data_at + 8] = (0).to_bytes(4, "little")     # killed recorder: size 0
    path.write_bytes(bytes(raw))
    samples, rate = R.read_pcm16_mono(str(path))
    assert rate == 16000 and len(samples) == 3000 and samples[1] == -200


def test_stereo_is_downmixed(tmp_path):
    path = tmp_path / "stereo.wav"
    _wav(path, [100, 300] * 10, channels=2)
    samples, _ = R.read_pcm16_mono(str(path))
    assert list(samples) == [200] * 10


def test_rejects_non_wav(tmp_path):
    path = tmp_path / "x.wav"
    path.write_bytes(b"not audio at all, definitely not")
    with pytest.raises(VoiceError) as e:
        R.read_pcm16_mono(str(path))
    assert e.value.code == "bad_audio"


def test_record_seconds_are_bounded():
    assert R.clamp_seconds(7) == 7
    assert R.clamp_seconds(0) == R.MIN_SECONDS
    assert R.clamp_seconds(600) == R.MAX_SECONDS
    assert R.clamp_seconds("nonsense") == 7.0


# ── Recorder (fake pw-record process) ────────────────

class FakePopen:
    """Stands in for pw-record: writes `samples` to the output path, then runs until signalled
    (or exits early with `exit_early`)."""
    instances = []
    samples = [500, -500] * 8000
    exit_early = None
    write = True

    def __init__(self, args, **kwargs):
        assert "shell" not in kwargs
        self.args, self.kwargs = args, kwargs
        self.returncode = None
        self.signals = []
        FakePopen.instances.append(self)
        if self.write:
            _wav(args[-1], self.samples)
        if self.exit_early is not None:
            self.returncode = self.exit_early

    def poll(self):
        return self.returncode

    def send_signal(self, sig):
        self.signals.append(sig)
        self.returncode = 0

    def terminate(self):
        self.signals.append("terminate")
        self.returncode = 0

    def kill(self):
        self.returncode = -9

    def wait(self, timeout=None):
        return self.returncode


@pytest.fixture
def fake_pw(monkeypatch):
    FakePopen.instances = []
    FakePopen.samples = [500, -500] * 8000
    FakePopen.exit_early = None
    FakePopen.write = True
    monkeypatch.setattr(R.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(R.subprocess, "Popen", FakePopen)
    return FakePopen


def _recorder(present=True, source="bluez_input.AA:BB:CC:DD:EE:FF"):
    rec = PipeWireRecorder(source)
    rec.source_present = lambda: present
    return rec


def test_records_from_the_named_source_without_a_shell(fake_pw, tmp_path):
    result = _recorder().record(str(tmp_path), 0.2, threading.Event())
    args = fake_pw.instances[0].args
    assert args[:2] == ["/usr/bin/pw-record", "--rate"]
    assert args[args.index("--target") + 1] == "bluez_input.AA:BB:CC:DD:EE:FF"
    assert fake_pw.instances[0].signals, "the recorder must be told to stop"
    assert isinstance(result, Recording) and result.peak == 500 and result.seconds == 1.0
    samples, rate = R.read_pcm16_mono(result.path)
    assert rate == 16000 and len(samples) == 16000


def test_disconnected_headset_is_reported_before_recording(fake_pw, tmp_path):
    with pytest.raises(VoiceError) as e:
        _recorder(present=False).record(str(tmp_path), 0.2, threading.Event())
    assert e.value.code == "mic_disconnected"
    assert not fake_pw.instances, "pw-record would silently use another microphone"


def test_recorder_that_dies_is_a_microphone_error(fake_pw, tmp_path):
    fake_pw.exit_early = 1
    fake_pw.write = False
    with pytest.raises(VoiceError) as e:
        _recorder().record(str(tmp_path), 5, threading.Event())
    assert e.value.code == "mic_failed"


def test_silent_microphone_is_reported(fake_pw, tmp_path):
    fake_pw.samples = [0] * 16000
    with pytest.raises(VoiceError) as e:
        _recorder().record(str(tmp_path), 0.2, threading.Event())
    assert e.value.code == "mic_silent"


def test_cancel_stops_recording_at_once(fake_pw, tmp_path):
    cancel = threading.Event()
    threading.Timer(0.1, cancel.set).start()
    started = time.monotonic()
    with pytest.raises(Cancelled):
        _recorder().record(str(tmp_path), 10, cancel)
    assert time.monotonic() - started < 2


def test_unsafe_source_name_is_refused(fake_pw, tmp_path):
    rec = _recorder(source="x; rm -rf ~")
    assert any("not a valid" in p for p in rec.problems())
    with pytest.raises(VoiceError):
        rec.record(str(tmp_path), 0.2, threading.Event())
    assert not fake_pw.instances


def test_source_lookup_reads_pw_dump(monkeypatch):
    dump = b'[{"info": {"props": {"node.name": "bluez_input.AA", "media.class": "Audio/Source"}}}]'
    monkeypatch.setattr(R.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(R.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, dump, b""))
    assert PipeWireRecorder("bluez_input.AA").source_present() is True
    assert PipeWireRecorder("bluez_input.BB").source_present() is False


# ── Transcriber (real child process, stand-in for Vosk) ─

STAND_IN = """
import json, sys, time
mode = open(sys.argv[1] + "/mode").read().strip()
if mode == "slow":
    time.sleep(30)
if mode == "error":
    print(json.dumps({"error": "stt_model", "message": "Could not load the Vosk model"})); sys.exit(4)
if mode == "garbage":
    print("Traceback: something"); sys.exit(1)
print(json.dumps({"text": mode, "confidence": 0.91, "words": len(mode.split())}))
"""


@pytest.fixture
def stand_in(tmp_path):
    model = tmp_path / "model"
    (model / "am").mkdir(parents=True)
    script = tmp_path / "stand_in.py"
    script.write_text(STAND_IN, encoding="utf-8")

    def make(mode, timeout=10.0):
        (model / "mode").write_text(mode, encoding="utf-8")
        return VoskTranscriber(sys.executable, model, timeout, script=script)
    return make


def test_transcribes_through_the_speech_environment(stand_in, tmp_path):
    result = stand_in("what can you see").transcribe(str(tmp_path / "q.wav"), threading.Event())
    assert result == Transcript("what can you see", 0.91)


def test_missing_model_is_reported(tmp_path):
    t = VoskTranscriber(sys.executable, tmp_path / "nope")
    assert any("model" in p for p in t.problems())
    with pytest.raises(VoiceError) as e:
        t.transcribe("x.wav", threading.Event())
    assert e.value.code == "stt_unavailable"


def test_missing_stt_python_is_reported(tmp_path):
    (tmp_path / "am").mkdir()
    assert any("Python" in p for p in VoskTranscriber(tmp_path / "python", tmp_path).problems())


def test_model_error_is_passed_on(stand_in):
    with pytest.raises(VoiceError) as e:
        stand_in("error").transcribe("x.wav", threading.Event())
    assert e.value.code == "stt_model"


def test_unparseable_output_is_a_failure(stand_in):
    with pytest.raises(VoiceError) as e:
        stand_in("garbage").transcribe("x.wav", threading.Event())
    assert e.value.code == "stt_failed"


def test_recognition_timeout_kills_the_process(stand_in):
    started = time.monotonic()
    with pytest.raises(VoiceError) as e:
        stand_in("slow", timeout=0.5).transcribe("x.wav", threading.Event())
    assert e.value.code == "stt_timeout" and time.monotonic() - started < 10


def test_recognition_can_be_cancelled(stand_in):
    cancel = threading.Event()
    threading.Timer(0.3, cancel.set).start()
    with pytest.raises(Cancelled):
        stand_in("slow").transcribe("x.wav", cancel)


@pytest.mark.skipif(not (os.getenv("BASIRA_TEST_VOSK_PYTHON") and os.getenv("BASIRA_TEST_VOSK_MODEL")
                         and os.getenv("BASIRA_TEST_VOSK_WAV")),
                    reason="set BASIRA_TEST_VOSK_PYTHON, _MODEL and _WAV (a spoken 'what can you see') to run")
def test_real_vosk_transcription():
    t = VoskTranscriber(os.environ["BASIRA_TEST_VOSK_PYTHON"], os.environ["BASIRA_TEST_VOSK_MODEL"], 120)
    result = t.transcribe(os.environ["BASIRA_TEST_VOSK_WAV"], threading.Event())
    print("Vosk heard:", result)
    assert intents.classify(result.text).action == intents.SUMMARY


# ── Sessions ─────────────────────────────────────────

class StubCamera:
    connected = True
    last_error = None

    def get_frame(self):
        import numpy as np
        return np.zeros((10, 10, 3), np.uint8)

    capture_high_resolution = get_frame


class SummaryDetector:
    """Answers a summary request the way DetectorThread does on its next fresh frame."""

    def __init__(self, answers=True, text="I can detect two chairs and a person."):
        self.answers, self.text = answers, text
        self.summary_count, self.last_summary, self.requests = 0, None, 0
        self.english_only = []
        self.recent_alerts = []

    def request_scene_summary(self, english_only=False):
        self.requests += 1
        self.english_only.append(english_only)
        if self.answers:
            def later():
                self.last_summary = {"time": time.time(), "text": self.text}
                self.summary_count += 1
            threading.Timer(0.05, later).start()

    def status(self):
        return {"detection_state": "ACTIVE"}

    def get_boxes(self):
        return []


class StubVoice:
    muted = False

    def __init__(self):
        self.said = []
        self.calls = []          # everything as passed: (method, text, arabic text or language)

    def say(self, en, ar=None, priority="medium"):
        self.said.append((en, priority))
        self.calls.append(("say", en, ar))

    def read_aloud(self, text, language="en"):
        self.said.append((text, "reading"))
        self.calls.append(("read_aloud", text, language))

    def status(self):
        return {"running": True}

    def toggle_mute(self):
        self.muted = not self.muted


class FakeRecorder:
    source = "bluez_input.test"

    def __init__(self, error=None, seconds_taken=0.0):
        self.error, self.seconds_taken, self.calls, self.dirs = error, seconds_taken, 0, []

    def problems(self):
        return []

    def record(self, directory, seconds, cancelled):
        self.calls += 1
        self.dirs.append(directory)
        (open(os.path.join(directory, "question.wav"), "wb")).close()
        if cancelled.wait(self.seconds_taken):
            raise Cancelled()
        if self.error:
            raise self.error
        return Recording(os.path.join(directory, "question.wav"), seconds, 1000)


class FakeTranscriber:
    def __init__(self, text="what can you see in front of me", error=None):
        self.text, self.error = text, error

    def problems(self):
        return []

    def transcribe(self, path, cancelled):
        assert os.path.exists(path)
        if self.error:
            raise self.error
        return Transcript(self.text, 0.9)


class OkOcr:
    def read(self, image):
        class Line:
            text, language = "EXIT", "en"
        return [Line()]


class Describer:
    def __init__(self, enabled=False, fails=False):
        self.enabled, self.fails = enabled, fails

    def describe(self, frame, language):
        if self.fails:
            raise RuntimeError("ollama down")
        return "A hallway with a door on the left."


def make(tmp_path, text="what can you see in front of me", recorder=None, transcriber=None,
         detector=None, describer=None, ocr=None, sos=None):
    controller = Controller(StubCamera(), detector or SummaryDetector(), StubVoice(), sos,
                            ocr_reader=ocr or OkOcr(), describer=describer or Describer())
    assistant = A.VoiceAssistant(controller, recorder or FakeRecorder(), transcriber or FakeTranscriber(text),
                                 enabled=True, record_seconds=7, cue=False)
    return assistant, controller


def finish(assistant, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        snap = assistant.snapshot()
        if not snap["active"]:
            return snap["session"]
        time.sleep(0.02)
    raise AssertionError(f"still running: {assistant.snapshot()}")


def test_question_runs_the_scene_summary_and_shows_what_was_said(tmp_path):
    assistant, controller = make(tmp_path)
    session = assistant.start()
    assert session["state"] == "starting" and session["record_seconds"] == 7
    done = finish(assistant)
    assert done["state"] == "done"
    assert done["transcript"] == "what can you see in front of me"
    assert done["action"] == "summary" and done["action_label"] == "Scene summary"
    assert done["response"] == "I can detect two chairs and a person."
    assert controller.detector.requests == 1
    assert not os.path.exists(assistant.recorder.dirs[0]), "temporary audio must be deleted"
    assert not assistant.snapshot()["active"]


def test_states_are_reported_in_order(tmp_path):
    assistant, _ = make(tmp_path, recorder=FakeRecorder(seconds_taken=0.3))
    seen = []
    assistant.start()
    while assistant.snapshot()["active"]:
        state = assistant.snapshot()["session"]["state"]
        if not seen or seen[-1] != state:
            seen.append(state)
        time.sleep(0.005)
    seen.append(assistant.snapshot()["session"]["state"])
    assert "recording" in seen and seen[-1] == "done"
    assert seen.index("recording") < len(seen) - 1


def test_cue_is_spoken_before_recording(tmp_path, monkeypatch):
    monkeypatch.setattr(A, "CUE_SECONDS", 0.01)
    assistant, controller = make(tmp_path)
    assistant.cue = True
    assistant.start()
    finish(assistant)
    assert controller.voice.said[0] == (phrases.LISTENING[0], "medium")


def test_describe_without_the_vision_model_says_so_and_gives_the_summary(tmp_path):
    assistant, _ = make(tmp_path, text="describe my surroundings")
    assistant.start()
    done = finish(assistant)
    assert done["action"] == "describe" and done["response"] == "I can detect two chairs and a person."
    assert any("vision-language model" in n for n in done["notes"])


def test_describe_with_the_vision_model(tmp_path):
    assistant, _ = make(tmp_path, text="describe my surroundings", describer=Describer(enabled=True))
    assistant.start()
    assert finish(assistant)["response"] == "A hallway with a door on the left."


def test_describe_falls_back_to_the_summary_when_the_model_fails(tmp_path):
    assistant, _ = make(tmp_path, text="describe my surroundings", describer=Describer(enabled=True, fails=True))
    assistant.start()
    done = finish(assistant)
    assert done["response"] == "I can detect two chairs and a person."
    assert any("description failed" in n for n in done["notes"])


def test_read_with_ocr(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "OCR_ENABLED", True)
    assistant, controller = make(tmp_path, text="read this text")
    assistant.start()
    done = finish(assistant)
    assert done["action"] == "read" and done["response"] == "EXIT"
    assert ("EXIT", "reading") in controller.voice.said


def test_read_when_ocr_is_not_installed(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "OCR_ENABLED", False)
    assistant, controller = make(tmp_path, text="what does this say")
    assistant.start()
    done = finish(assistant)
    assert done["state"] == "done" and done["response"] == "Text reading is disabled."
    assert (phrases.READING_OFF[0], "medium") in controller.voice.said


def test_unsupported_question_is_answered_honestly(tmp_path):
    assistant, controller = make(tmp_path, text="what time is it")
    assistant.start()
    done = finish(assistant)
    assert done["state"] == "done" and done["action"] is None and done["response"] is None
    assert any("not supported" in n for n in done["notes"])
    assert controller.voice.said[-1][0] == phrases.VOICE_UNKNOWN[0]
    assert controller.detector.requests == 0


def test_speech_never_raises_an_sos(tmp_path):
    sos = S.SosService(S.SosStore(tmp_path / "db.sqlite3"), None)
    sos.start()
    try:
        assistant, controller = make(tmp_path, text="help call an ambulance emergency sos", sos=sos)
        assistant.start()
        done = finish(assistant)
        assert sos.store.list() == []
        assert done["response"].startswith("Emergency alerts are not sent by voice")
    finally:
        sos.stop()


def test_nothing_heard(tmp_path):
    assistant, _ = make(tmp_path, text="")
    assistant.start()
    done = finish(assistant)
    assert done["state"] == "failed" and done["error_code"] == "no_speech"


def test_detector_that_never_answers(tmp_path, monkeypatch):
    monkeypatch.setattr(A, "SUMMARY_WAIT", 0.3)
    assistant, _ = make(tmp_path, detector=SummaryDetector(answers=False))
    assistant.start()
    done = finish(assistant)
    assert done["state"] == "done" and done["response"] is None
    assert any("detector produced none" in n for n in done["notes"])


def test_microphone_disconnect_fails_cleanly_and_allows_retry(tmp_path):
    rec = FakeRecorder(error=VoiceError("mic_disconnected", "The headset microphone is not connected"))
    assistant, controller = make(tmp_path, recorder=rec)
    assistant.start()
    done = finish(assistant)
    assert done["state"] == "failed" and done["error_code"] == "mic_disconnected"
    assert controller.voice.said[-1][0] == phrases.VOICE_MIC_FAILED[0]
    assert not os.path.exists(rec.dirs[0])
    rec.error = None
    assistant.start()
    assert finish(assistant)["state"] == "done"


def test_recognition_timeout_fails_cleanly(tmp_path):
    assistant, _ = make(tmp_path, transcriber=FakeTranscriber(error=VoiceError("stt_timeout", "too slow")))
    assistant.start()
    done = finish(assistant)
    assert done["state"] == "failed" and done["error_code"] == "stt_timeout"


def test_unexpected_error_leaves_the_assistant_usable(tmp_path):
    assistant, _ = make(tmp_path, transcriber=FakeTranscriber(error=KeyError("boom")))
    assistant.start()
    done = finish(assistant)
    assert done["state"] == "failed" and done["error_code"] == "internal"
    assistant.transcriber = FakeTranscriber()
    assistant.start()
    assert finish(assistant)["state"] == "done"


def test_one_question_at_a_time(tmp_path):
    rec = FakeRecorder(seconds_taken=0.5)
    assistant, _ = make(tmp_path, recorder=rec)
    first = assistant.start()
    with pytest.raises(A.Busy) as e:
        assistant.start()
    assert e.value.session["id"] == first["id"]
    finish(assistant)
    assert rec.calls == 1


def test_concurrent_starts_open_one_microphone(tmp_path):
    rec = FakeRecorder(seconds_taken=0.3)
    assistant, _ = make(tmp_path, recorder=rec)
    results = []

    def go():
        try:
            results.append(assistant.start()["id"])
        except A.Busy:
            results.append("busy")
    threads = [threading.Thread(target=go) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    finish(assistant)
    assert results.count("busy") == 7 and rec.calls == 1


def test_cancel_while_recording(tmp_path):
    rec = FakeRecorder(seconds_taken=5)
    assistant, _ = make(tmp_path, recorder=rec)
    assistant.start()
    time.sleep(0.1)
    assert assistant.cancel() is not None
    done = finish(assistant, timeout=3)
    assert done["state"] == "cancelled"
    assert not os.path.exists(rec.dirs[0])
    assert assistant.cancel() is None            # nothing left to cancel


def test_disabled_or_misconfigured_assistant_refuses_to_start(tmp_path):
    controller = Controller(StubCamera(), SummaryDetector(), StubVoice(), describer=Describer())
    off = A.VoiceAssistant(controller, FakeRecorder(), FakeTranscriber(), enabled=False)
    with pytest.raises(A.Unavailable):
        off.start()
    assert off.snapshot()["available"] is False
    broken = A.VoiceAssistant(controller, FakeRecorder(), VoskTranscriber(tmp_path / "py", tmp_path / "m"),
                              enabled=True)
    snap = broken.snapshot()
    assert not snap["available"] and len(snap["problems"]) == 2
    with pytest.raises(A.Unavailable):
        broken.start()


def test_temporary_folders_do_not_accumulate(tmp_path, monkeypatch):
    root = tmp_path / "tmp"
    root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(root))
    assistant, _ = make(tmp_path, recorder=FakeRecorder(error=VoiceError("mic_failed", "x")))
    for _ in range(3):
        assistant.start()
        finish(assistant)
    assert list(root.iterdir()) == []


# ── HTTP API ─────────────────────────────────────────

@pytest.fixture
def voice_api(tmp_path):
    servers = []

    def start(assistant):
        controller = assistant.controller if assistant else Controller(
            StubCamera(), SummaryDetector(), StubVoice(), describer=Describer())
        server = ApiServer(controller, host="127.0.0.1", port=0, token=TOKEN, voice_assistant=assistant)
        server.start()
        servers.append(server)
        session = requests.Session()
        session.headers["Authorization"] = f"Bearer {TOKEN}"
        return f"http://127.0.0.1:{server.port}", session
    yield start
    for server in servers:
        server.stop()


def test_voice_routes_need_the_token(voice_api, tmp_path):
    base, _ = voice_api(make(tmp_path)[0])
    for method, path in (("GET", "/voice"), ("POST", "/voice/start"), ("POST", "/voice/cancel")):
        assert requests.request(method, base + path, timeout=5).status_code == 401


def test_voice_round_trip_over_http(voice_api, tmp_path):
    assistant, _ = make(tmp_path, recorder=FakeRecorder(seconds_taken=0.3))
    base, http = voice_api(assistant)
    idle = http.get(base + "/voice", timeout=5).json()
    assert idle["available"] and not idle["active"] and idle["session"] is None
    assert idle["microphone"] == "bluez_input.test"
    started = http.post(base + "/voice/start", timeout=5)
    assert started.status_code == 200 and started.json()["started"]
    again = http.post(base + "/voice/start", timeout=5)
    assert again.status_code == 409
    deadline = time.monotonic() + 10
    while http.get(base + "/voice", timeout=5).json()["active"] and time.monotonic() < deadline:
        time.sleep(0.05)
    body = http.get(base + "/voice", timeout=5).json()
    assert body["session"]["state"] == "done" and body["session"]["action"] == "summary"
    assert TOKEN not in str(body)


def test_voice_unavailable_is_503(voice_api, tmp_path):
    controller = Controller(StubCamera(), SummaryDetector(), StubVoice(), describer=Describer())
    base, http = voice_api(A.VoiceAssistant(controller, FakeRecorder(), FakeTranscriber(), enabled=False))
    response = http.post(base + "/voice/start", timeout=5)
    assert response.status_code == 503 and "BASIRA_VOICE_ASSISTANT_ENABLED" in response.json()["error"]


def test_server_without_assistant(voice_api):
    base, http = voice_api(None)
    assert http.get(base + "/voice", timeout=5).status_code == 503


def test_cancel_over_http(voice_api, tmp_path):
    assistant, _ = make(tmp_path, recorder=FakeRecorder(seconds_taken=5))
    base, http = voice_api(assistant)
    http.post(base + "/voice/start", timeout=5)
    time.sleep(0.1)
    assert http.post(base + "/voice/cancel", timeout=5).json()["cancelled"] is True
    finish(assistant, timeout=3)
    assert http.get(base + "/voice", timeout=5).json()["session"]["state"] == "cancelled"


def test_mobile_app_voice_flow_against_the_real_server(voice_api, tmp_path, root):
    import shutil as sh
    node = sh.which("node")
    if node is None or not (root / "mobile").is_dir():
        pytest.skip("Node.js or the mobile app is not available")
    assistant, _ = make(tmp_path, recorder=FakeRecorder(seconds_taken=0.4))
    base, _ = voice_api(assistant)
    done = subprocess.run([node, "tests/voice_contract.mjs", base, TOKEN], cwd=root / "mobile",
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "VOICE CONTRACT OK" in done.stdout


# ── English only ─────────────────────────────────────

ARABIC = __import__("re").compile(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]")


def assert_english_only(voice):
    assert voice.calls, "nothing was spoken"
    for method, text, extra in voice.calls:
        assert not ARABIC.search(text), (method, text)
        if method == "say":
            assert extra is None, f"Arabic text passed to say(): {extra!r}"
        else:
            assert extra == "en", f"read_aloud in {extra!r}: {text!r}"


class MixedOcr:
    def read(self, image):
        from basira.perception.ocr_reader import OcrLine
        return [OcrLine("EXIT", "en"), OcrLine("مخرج", "ar")]


class ArabicOcr:
    def read(self, image):
        from basira.perception.ocr_reader import OcrLine
        return [OcrLine("مخرج الطوارئ", "ar")]


ENGLISH_CASES = [
    ("what can you see in front of me", {}),
    ("describe my surroundings", {}),                                   # no VLM: summary
    ("describe my surroundings", {"describer": Describer(enabled=True)}),
    ("describe my surroundings", {"describer": Describer(enabled=True, fails=True)}),
    ("read this text", {"ocr": MixedOcr()}),
    ("read this text", {"ocr": ArabicOcr()}),
    ("what does this say", {}),                                         # OCR finds nothing
    ("what time is it", {}),
    ("help emergency", {}),
    ("", {}),
]


@pytest.mark.parametrize("language", ["ar", "both"])
@pytest.mark.parametrize("text, kwargs", ENGLISH_CASES)
def test_voice_questions_are_answered_in_english_only(tmp_path, monkeypatch, language, text, kwargs):
    monkeypatch.setattr(Config, "LANGUAGE", language)
    monkeypatch.setattr(Config, "OCR_ENABLED", True)
    monkeypatch.setattr(A, "CUE_SECONDS", 0.01)
    assistant, controller = make(tmp_path, text=text, **kwargs)
    assistant.cue = True
    assistant.start()
    done = finish(assistant)
    assert_english_only(controller.voice)
    assert controller.voice.calls[0] == ("say", phrases.LISTENING[0], None)
    assert all(controller.detector.english_only), "summaries for the assistant must be English"
    assert not ARABIC.search(done["response"] or "")


def test_arabic_text_is_not_read_by_the_english_voice(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "LANGUAGE", "ar")
    monkeypatch.setattr(Config, "OCR_ENABLED", True)
    assistant, controller = make(tmp_path, text="read this text", ocr=MixedOcr())
    assistant.start()
    assert finish(assistant)["response"] == "EXIT"
    assistant2, controller2 = make(tmp_path, text="read this text", ocr=ArabicOcr())
    assistant2.start()
    assert finish(assistant2)["response"] == phrases.TEXT_NOT_ENGLISH[0]
    assert ("say", phrases.TEXT_NOT_ENGLISH[0], None) in controller2.voice.calls


def test_vision_model_is_asked_in_english(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "LANGUAGE", "ar")
    asked = []

    class Recording(Describer):
        def describe(self, frame, language):
            asked.append(language)
            return "A hallway."
    assistant, controller = make(tmp_path, text="describe my surroundings", describer=Recording(enabled=True))
    assistant.start()
    finish(assistant)
    assert asked == ["en"]
    assert ("read_aloud", "A hallway.", "en") in controller.voice.calls


def test_buttons_and_alerts_still_follow_the_language_setting(tmp_path, monkeypatch):
    """English only is for the voice assistant; the app's buttons keep the chosen language."""
    monkeypatch.setattr(Config, "LANGUAGE", "ar")
    monkeypatch.setattr(Config, "OCR_ENABLED", False)
    _, controller = make(tmp_path)
    controller.request_read()
    controller.request_summary()
    assert controller.voice.calls[0] == ("say", *phrases.READING_OFF)
    assert controller.detector.english_only == [False]


def test_real_detector_summary_in_english_when_the_glasses_speak_arabic(monkeypatch):
    from test_detector_logic import FakeCamera, FakeModels, FakeVoice, det
    from basira.perception.detector import DetectorThread
    monkeypatch.setattr(Config, "LANGUAGE", "ar")
    monkeypatch.setattr(Config, "CONFIDENCE", 0.4)
    d = DetectorThread(FakeCamera(), FakeVoice())
    d._models, d._calibration, d._running = FakeModels(), None, True
    d._active_objects, d._spoken_objects = d._select_active_objects()
    d._models.detections = [det("chair", 100, 300, 200, 470)]

    d._process_frame(d.streamer.frame, 1, time.monotonic())
    d.request_scene_summary(english_only=True)
    d._process_frame(d.streamer.frame, 2, time.monotonic())
    english = [s for s in d.voice.said if s[0].startswith("I can detect")]
    assert english and english[-1][1] is None and d.last_summary["text"] == english[-1][0]

    d.request_scene_summary()                  # the app's Summary button: still bilingual
    d._process_frame(d.streamer.frame, 3, time.monotonic())
    assert d.voice.said[-1][1] and ARABIC.search(d.voice.said[-1][1])

    d._models.detections = []
    d.request_scene_summary(english_only=True)
    d._process_frame(d.streamer.frame, 4, time.monotonic())
    assert d.voice.said[-1] == (phrases.NOTHING_AHEAD[0], None, "low")


@pytest.mark.parametrize("language", ["ar", "both"])
def test_real_voice_engine_speaks_no_arabic_for_the_assistant(tmp_path, monkeypatch, language):
    """The real VoiceEngine with no speech engine (simulation): spoken_log is every sentence it
    would have played, in the voice it chose."""
    from basira.speech.voice import VoiceEngine
    monkeypatch.setattr(Config, "LANGUAGE", language)
    monkeypatch.setattr(Config, "AUDIO_CACHE_DIR", str(tmp_path / "audio"))
    monkeypatch.setattr(Config, "PREWARM_AUDIO", False)
    monkeypatch.setattr(Config, "OCR_ENABLED", False)
    monkeypatch.setattr(Config, "TTS_ALLOW_CLOUD", False)
    monkeypatch.setattr(A, "CUE_SECONDS", 0.01)
    voice = VoiceEngine()
    voice._engines = []
    queued = []
    original = voice._enqueue
    voice._enqueue = lambda item: (queued.append((item.text, item.voice)), original(item))[1]
    voice.start()
    try:
        for text in ("what can you see", "read this text", "what time is it", "help", ""):
            controller = Controller(StubCamera(), SummaryDetector(), voice, describer=Describer())
            assistant = A.VoiceAssistant(controller, FakeRecorder(), FakeTranscriber(text),
                                         enabled=True, cue=True)
            assistant.start()
            finish(assistant)
        deadline = time.monotonic() + 5
        while voice._queue.qsize() and time.monotonic() < deadline:
            time.sleep(0.02)
        time.sleep(0.3)
    finally:
        voice.stop()
    assert queued and all(v == Config.VOICE_EN for _, v in queued), queued
    assert not any(ARABIC.search(t) for t, _ in queued), queued
    assert list(voice.spoken_log) and not any(ARABIC.search(t) for t in voice.spoken_log)
    assert phrases.READING_OFF[0] in voice.spoken_log

    # Control: the same engine path does produce Arabic for an ordinary bilingual message.
    voice2 = VoiceEngine()
    seen = []
    voice2._enqueue = lambda item: seen.append(item.voice)
    voice2.say(*phrases.READING_OFF)
    assert Config.VOICE_AR in seen


def test_assistant_phrases_are_prewarmed_in_english_when_the_glasses_speak_arabic(tmp_path, monkeypatch):
    from basira.speech.voice import VoiceEngine
    monkeypatch.setattr(Config, "LANGUAGE", "ar")
    monkeypatch.setattr(Config, "AUDIO_CACHE_DIR", str(tmp_path / "audio"))
    monkeypatch.setattr(Config, "VOICE_ASSISTANT_ENABLED", True)
    voice = VoiceEngine()
    made = []
    voice._synthesize = lambda text, lang, path: made.append((text, lang)) or None
    voice.prewarm_offline()
    assert (phrases.LISTENING[0], "en") in made
    assert (phrases.VOICE_MIC_FAILED[0], "en") in made


# ── Safety priority while the microphone records (real voice engine) ──

def test_danger_alert_is_spoken_while_a_question_is_being_recorded(tmp_path, monkeypatch):
    """The assistant never holds the speech queue: a danger warning raised mid-recording plays
    at once, and the answer (lower priority) comes after it. Simulated audio; the Bluetooth
    headset's own behaviour in call mode (HFP) is not covered and must be checked on the Pi."""
    from basira.speech import voice as voice_module
    from test_voice_pipeline import ScriptedPlayer, WritingEngine
    monkeypatch.setattr(Config, "AUDIO_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(Config, "LANGUAGE", "en")
    monkeypatch.setattr(Config, "TTS_ENGINE", "null")
    monkeypatch.setattr(Config, "AUDIO_OUTPUT", "null")
    engine = voice_module.VoiceEngine()
    engine._engines = [WritingEngine()]
    engine._player = ScriptedPlayer()
    engine.start()

    class DiagnosableDetector(SummaryDetector):
        def diagnostics(self):
            return {"source": {"mode": "SIMULATED"}}
    try:
        controller = Controller(StubCamera(), DiagnosableDetector(), engine, None, ocr_reader=OkOcr(), describer=Describer())
        assistant = A.VoiceAssistant(controller, FakeRecorder(seconds_taken=1.0), FakeTranscriber(),
                                     enabled=True, record_seconds=7, cue=False)
        assistant.start()
        deadline = time.monotonic() + 3
        while assistant.snapshot()["session"]["state"] != "recording" and time.monotonic() < deadline:
            time.sleep(0.01)
        engine.say("Danger! Car is very close, stop immediately", None, "danger")
        spoken_by = time.monotonic() + 0.6
        while "Danger! Car is very close, stop immediately" not in list(engine.spoken_log) and time.monotonic() < spoken_by:
            time.sleep(0.01)
        assert "Danger! Car is very close, stop immediately" in list(engine.spoken_log)
        assert assistant.snapshot()["session"]["state"] == "recording", "the warning did not wait for the question"
        done = finish(assistant)
        assert done["state"] == "done" and done["response"] == "I can detect two chairs and a person."
        assert done["recorded_at"] <= done["transcribed_at"] <= done["answered_at"]
        diag = controller.diagnostics(assistant)["voice_assistant"]
        assert diag["question"] == "what can you see in front of me"
        assert diag["response"] == "I can detect two chairs and a person."
        assert diag["timings"]["end_of_recording_to_answer_s"] >= 0
    finally:
        engine.stop()
