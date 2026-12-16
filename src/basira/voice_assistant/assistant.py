"""
voice_assistant/assistant.py — One spoken question at a time, from a tap in the mobile app.

    POST /voice/start  -> a session starts on its own thread and the call returns at once
    GET  /voice        -> the session's real state, polled by the app
    POST /voice/cancel -> stops recording or recognition

A session goes  recording -> transcribing -> processing -> done
and can end in  failed  (with an error code and message) or  cancelled.

Voice interaction is English only: recognition uses the English Vosk model, and everything the
assistant causes to be spoken (cue, answers, confirmations, errors) is English with the English
voice, whatever language the app has set for the automatic alerts.

The answer comes from the existing actions only (Controller.request_summary / request_read /
request_description), which speak through the normal voice queue: danger warnings keep their
priority and interrupt the answer. The text shown in the app is what those actions produced,
never a made-up reply. Every step has a time limit, the temporary audio is always deleted, and
the assistant is idle again after any error.
"""

import shutil
import tempfile
import threading
import time
import uuid

from ..config import Config
from ..speech import phrases
from . import intents
from .recorder import Cancelled, PipeWireRecorder, VoiceError, clamp_seconds
from .transcriber import VoskTranscriber

ACTIVE_STATES = ("starting", "recording", "transcribing", "processing")
CUE_SECONDS = 1.2           # let "Listening" play before the microphone opens
SUMMARY_WAIT = 8.0          # the detector answers on its next fresh frame
READ_WAIT = 90.0            # EasyOCR of a full-resolution still on the Pi (measured 8-49 s)
READ_WAIT_MARGIN = 5.0      # phone OCR: the job's own deadline ends it first; this is a backstop
POLL = 0.1


class Busy(Exception):
    def __init__(self, session):
        super().__init__("a voice question is already in progress")
        self.session = session


class Unavailable(Exception):
    pass


class VoiceAssistant:
    def __init__(self, controller, recorder=None, transcriber=None, enabled=None,
                 record_seconds=None, cue=None):
        self.controller = controller
        self.enabled = Config.VOICE_ASSISTANT_ENABLED if enabled is None else enabled
        self.recorder = recorder or PipeWireRecorder(Config.VOICE_MIC_SOURCE, Config.VOICE_RECORDER)
        self.transcriber = transcriber or VoskTranscriber(
            Config.VOICE_STT_PYTHON, Config.VOICE_STT_MODEL, Config.VOICE_STT_TIMEOUT)
        self.record_seconds = clamp_seconds(Config.VOICE_RECORD_SECONDS if record_seconds is None else record_seconds)
        self.cue = Config.VOICE_CUE if cue is None else cue
        self._lock = threading.Lock()
        self._session = None
        self._cancel = threading.Event()
        self._thread = None
        self._read_failure = None     # (code, message) when the last reading failed

    # ── API ───────────────────────────────────────────
    def problems(self):
        if not self.enabled:
            return ["the voice assistant is off (BASIRA_VOICE_ASSISTANT_ENABLED=false)"]
        return self.recorder.problems() + self.transcriber.problems()

    def snapshot(self):
        with self._lock:
            session = dict(self._session) if self._session else None
        problems = self.problems()
        return {
            "available": not problems,
            "problems": problems,
            "record_seconds": self.record_seconds,
            "microphone": self.recorder.source or "default",
            "active": bool(session and session["state"] in ACTIVE_STATES),
            "session": session,
        }

    def start(self):
        problems = self.problems()
        if problems:
            raise Unavailable("; ".join(problems))
        with self._lock:
            if self._session and self._session["state"] in ACTIVE_STATES:
                raise Busy(dict(self._session))
            now = time.time()
            self._session = {
                "id": uuid.uuid4().hex[:12], "state": "starting", "started_at": now, "updated_at": now,
                "record_seconds": self.record_seconds, "recording_until": None,
                "transcript": None, "confidence": None, "action": None, "action_label": None,
                "response": None, "notes": [], "error": None, "error_code": None,
                # Wall-clock time of each stage, for the measured latencies in the diagnostics view.
                "recorded_at": None, "transcribed_at": None, "answered_at": None,
            }
            self._cancel = threading.Event()
            cancel = self._cancel
            session = dict(self._session)
        self._thread = threading.Thread(target=self._run, args=(session["id"], cancel),
                                        daemon=True, name="voice-assistant")
        self._thread.start()
        return session

    def cancel(self):
        with self._lock:
            if not self._session or self._session["state"] not in ACTIVE_STATES:
                return None
            self._cancel.set()
            reading = self._session["state"] == "processing" and self._session.get("action") == intents.READ
            if self._session["state"] == "processing":
                # The action is already running and will still speak; only stop waiting for it.
                self._update_locked(state="cancelled")
            session = dict(self._session)
        if reading and self.controller.ocr_mode == "mobile_cloud":
            # A phone reading can really be stopped: its result will be refused and not spoken.
            self.controller.cancel_read()
        return session

    def close(self):
        self._cancel.set()

    # ── Worker ────────────────────────────────────────
    def _update(self, session_id, **fields):
        with self._lock:
            if not self._session or self._session["id"] != session_id:
                return False
            if self._session["state"] == "cancelled" and fields.get("state") != "cancelled":
                return False
            self._update_locked(**fields)
            return True

    def _update_locked(self, **fields):
        self._session.update(fields)
        self._session["updated_at"] = time.time()

    def _say(self, pair, priority="medium"):
        try:
            self.controller.voice.say(pair[0], None, priority)     # English only, English voice
        except Exception as exc:                          # speech must never break the session
            print(f"[VoiceAssistant] Could not speak: {type(exc).__name__}")

    def _run(self, session_id, cancel):
        workdir = tempfile.mkdtemp(prefix="basira-voice-")
        try:
            if self.cue:
                self._say(phrases.LISTENING)
                if cancel.wait(CUE_SECONDS):
                    raise Cancelled()
            self._update(session_id, state="recording", recording_until=time.time() + self.record_seconds)
            recording = self.recorder.record(workdir, self.record_seconds, cancel)
            self._update(session_id, state="transcribing", recording_until=None, recorded_at=time.time())
            transcript = self.transcriber.transcribe(recording.path, cancel)
            if cancel.is_set():
                raise Cancelled()
            self._update(session_id, transcript=transcript.text, confidence=transcript.confidence,
                         transcribed_at=time.time())
            if not transcript.text:
                self._say(phrases.VOICE_NO_SPEECH)
                raise VoiceError("no_speech", "No speech was recognised. Tap again and speak after \"Listening\".")
            intent = intents.classify(transcript.text)
            print(f"[VoiceAssistant] Heard {len(transcript.text.split())} word(s) -> {intent.action or 'not understood'}")
            self._update(session_id, state="processing", action=intent.action, action_label=intent.label)
            response, notes = self._perform(intent, cancel)
            if intent.action == intents.READ and self._read_failure:
                # A reading that failed is a failed question, never "done" with an empty answer.
                code, message = self._read_failure
                self._update(session_id, state="failed", error=message, error_code=code, notes=notes,
                             answered_at=time.time())
                return
            self._update(session_id, state="done", response=response, notes=notes, answered_at=time.time())
        except Cancelled:
            self._update(session_id, state="cancelled", recording_until=None)
        except VoiceError as exc:
            if exc.code.startswith("mic_"):
                self._say(phrases.VOICE_MIC_FAILED)
            print(f"[VoiceAssistant] {exc.code}: {exc}")
            self._update(session_id, state="failed", error=str(exc), error_code=exc.code, recording_until=None)
        except Exception as exc:
            print(f"[VoiceAssistant] Failed: {type(exc).__name__}: {exc}")
            self._update(session_id, state="failed", error="Internal error in the voice assistant.",
                         error_code="internal", recording_until=None)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    # ── Actions ───────────────────────────────────────
    def _perform(self, intent, cancel):
        """Run the matching existing action. Returns (response text or None, notes)."""
        notes = []
        if getattr(self.controller.voice, "muted", False):
            notes.append("The glasses are muted, so the answer is shown here but not spoken.")
        if intent.emergency:
            self._say(phrases.VOICE_SOS_REFUSED, "high")
            return phrases.VOICE_SOS_REFUSED[0] + ".", notes + [
                "No emergency alert was sent. Speech is never used to raise an SOS."]
        if intent.action is None:
            self._say(phrases.VOICE_UNKNOWN)
            return None, notes + ["That question is not supported. Try \"What can you see?\", "
                                  "\"Describe my surroundings\" or \"Read this text\"."]
        if intent.action == intents.READ:
            return self._read(cancel, notes)
        if intent.action == intents.DESCRIBE:
            if not self.controller.describer_enabled:
                notes.append("A detailed description needs the local vision-language model, which is "
                             "not enabled on these glasses. This is the object-detection summary instead.")
                return self._summary(cancel, notes)
            return self._describe(cancel, notes)
        return self._summary(cancel, notes)

    def _wait_for(self, read_count, before, seconds, cancel):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if read_count() > before:
                return True
            if cancel.wait(POLL):
                raise Cancelled()
        return read_count() > before

    def _summary(self, cancel, notes):
        detector = self.controller.detector
        count = lambda: getattr(detector, "summary_count", 0)   # noqa: E731
        before = count()
        self.controller.request_summary(english=True)
        if self._wait_for(count, before, SUMMARY_WAIT, cancel):
            return (getattr(detector, "last_summary", None) or {}).get("text"), notes
        notes.append("The summary was requested, but the detector produced none in time. "
                     "The camera or obstacle detection may not be working.")
        return None, notes

    def _read(self, cancel, notes):
        self._read_failure = None
        mode = getattr(self.controller, "ocr_mode", "pi_easyocr" if Config.OCR_ENABLED else "off")
        if mode == "off":
            self.controller.request_read(english=True)   # says "Text reading is disabled"
            return phrases.READING_OFF[0] + ".", notes + [
                "Text reading (OCR) is not installed in this edition of the glasses."]
        count = lambda: self.controller.result_count   # noqa: E731
        before = count()
        if not self.controller.request_read(english=True, origin="voice"):
            result = self.controller.last_result or {}
            if count() > before and not result.get("ok"):
                # Refused at once with a reason (no phone running the app): a failed question.
                self._read_failure = ("read_unavailable", result.get("text") or "Text reading is unavailable.")
                return None, notes
            return phrases.READING_BUSY[0] + ".", notes
        wait = Config.OCR_JOB_TIMEOUT + READ_WAIT_MARGIN if mode == "mobile_cloud" else READ_WAIT
        if mode == "mobile_cloud":
            notes.append("Three photographs were sent through the Basira app on your phone for cloud reading.")
        if not self._wait_for(count, before, wait, cancel):
            self._read_failure = ("read_timeout", "No reading result arrived in time.")
            return None, notes
        result = self.controller.last_result or {}
        if result.get("action") != "read":
            return None, notes
        if not result.get("ok"):
            self._read_failure = ("read_failed", result.get("text") or "Text reading failed.")
            return None, notes
        return result.get("text"), notes

    def _describe(self, cancel, notes):
        count = lambda: self.controller.result_count   # noqa: E731
        before = count()
        summaries = lambda: getattr(self.controller.detector, "summary_count", 0)   # noqa: E731
        summaries_before = summaries()
        if not self.controller.request_description(english=True):
            notes.append("Another reading or description is still running; try again shortly.")
            return None, notes
        text, notes = self._task_result(count, before, Config.SCENE_VLM_TIMEOUT + 15, "describe", cancel, notes)
        if text is None and (self.controller.last_result or {}).get("action") == "describe":
            # The model failed and the controller fell back to the object summary: show that.
            if self._wait_for(summaries, summaries_before, SUMMARY_WAIT, cancel):
                return (getattr(self.controller.detector, "last_summary", None) or {}).get("text"), notes
        return text, notes

    def _task_result(self, count, before, seconds, action, cancel, notes):
        if not self._wait_for(count, before, seconds, cancel):
            notes.append("No result arrived in time; it may still be spoken.")
            return None, notes
        result = self.controller.last_result or {}
        if result.get("action") != action:
            return None, notes
        if not result.get("ok"):
            notes.append(result.get("text") or "The action failed.")
            return None, notes
        return result.get("text"), notes
