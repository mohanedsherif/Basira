"""
control/controller.py — The user-facing actions of Basira, independent of how they are triggered.

The keyboard window, the GPIO buttons and the HTTP API all call these methods. Slow work
(OCR, scene description) runs on its own worker so it never touches the detection loop.
"""

import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from ..config import Config
from ..perception import ocr_jobs as J
from ..perception.ocr_capture import assess as assess_still, encode_jpeg
from ..perception.ocr_reader import OcrReader
from ..perception.scene_describer import SceneDescriber
from ..speech import phrases
from ..services import sos as sos_states
from .. import settings_store
from ..settings_store import CONFIDENCE_MAX, CONFIDENCE_MIN, LANGUAGES  # noqa: F401 (re-exported)

PI_OCR_DEADLINE = 180.0      # seconds; EasyOCR on the Pi, measured up to 49 s plus model load
ARABIC_SCRIPT = re.compile(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]")


class Controller:
    def __init__(self, camera, detector, voice, sos=None, ocr_reader=None, describer=None, ocr_jobs=None):
        self.camera   = camera
        self.detector = detector
        self.voice    = voice
        self.sos      = sos
        self._ocr_reader = ocr_reader or OcrReader()
        # Every reading is a job (perception/ocr_jobs.py), whoever reads it: the app shows the same
        # record, and a phone result is spoken exactly once, from _on_ocr_finished.
        self.ocr_jobs = ocr_jobs or J.OcrJobManager(
            timeout=Config.OCR_JOB_TIMEOUT, claim_seconds=Config.OCR_CLAIM_SECONDS,
            max_attempts=Config.OCR_MAX_ATTEMPTS, worker_stale_seconds=Config.OCR_WORKER_STALE_SECONDS,
            max_image_bytes=Config.OCR_MAX_IMAGE_BYTES, max_per_minute=Config.OCR_MAX_REQUESTS_PER_MINUTE)
        self.ocr_jobs.on_finished = self._on_ocr_finished
        self.ocr_jobs.start()
        self._describer  = describer or SceneDescriber()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="on-demand")
        self._busy = False
        self.started_at = time.time()
        # Outcome of the last read/describe task, for the voice assistant to show in the app.
        # result_count only grows, so a caller can tell a new result from an old one.
        self._result_lock = threading.Lock()
        self.result_count = 0
        self.last_result = None

    def close(self):
        self.ocr_jobs.stop()
        self._pool.shutdown(wait=False)

    # ── Speech controls ───────────────────────────────
    # english=True: asked by the voice assistant, which speaks English only whatever
    # Config.LANGUAGE says. The app's buttons and the automatic alerts keep following it.
    def _say(self, pair, priority, english=False):
        self.voice.say(pair[0], None if english else pair[1], priority)

    def request_summary(self, english=False):
        if english:
            self.detector.request_scene_summary(english_only=True)
        else:
            self.detector.request_scene_summary()

    def toggle_mute(self):
        self.voice.toggle_mute()
        return self.voice.muted

    # Settings changed here are saved (settings_store) and restored at the next start.
    def set_language(self, language):
        if language not in LANGUAGES:
            raise ValueError(f"language must be one of {', '.join(LANGUAGES)}")
        if language == Config.LANGUAGE:
            return
        Config.LANGUAGE = language
        settings_store.save()
        # Cache the new language's fixed phrases now, so its first alerts are not synthesised.
        language_changed = getattr(self.voice, "language_changed", None)
        if language_changed:
            language_changed()

    def set_voice_rate(self, rate):
        if not settings_store.VOICE_RATE_RE.fullmatch(str(rate)):
            raise ValueError("voice_rate looks like +10%")
        Config.VOICE_RATE = rate
        settings_store.save()

    def set_confidence(self, value):
        """Detection threshold, kept in a range where obstacles are still reported: at 0.95
        almost nothing passes, and the user would not know. Every change is announced."""
        new = settings_store.clamp_confidence(value)
        if new != Config.CONFIDENCE:
            Config.CONFIDENCE = new
            settings_store.save()
            percent = round(new * 100)
            self.voice.say(f"Detection threshold {percent} percent", f"حد الكشف {percent} بالمئة", "medium")
        return Config.CONFIDENCE

    # ── On-demand tasks ───────────────────────────────
    @property
    def describer_enabled(self):
        return bool(self._describer.enabled)

    def _record_result(self, action, text, ok, job_id=None):
        with self._result_lock:
            self.last_result = {"action": action, "text": text, "ok": ok, "time": time.time(), "job_id": job_id}
            self.result_count += 1

    def _run_exclusive(self, task):
        """One slow task at a time. Returns False if another is still running."""
        if self._busy:
            return False
        self._busy = True

        def wrapped():
            try:
                task()
            finally:
                self._busy = False

        self._pool.submit(wrapped)
        return True

    @property
    def ocr_mode(self):
        """'off', 'pi_easyocr' or 'mobile' (BASIRA_OCR_ENABLED and BASIRA_OCR_PROVIDER)."""
        if not Config.OCR_ENABLED or Config.OCR_PROVIDER not in ("pi_easyocr", "mobile"):
            return "off"
        return Config.OCR_PROVIDER

    def request_read(self, english=False, origin="app", language=None):
        """Capture a high-resolution still and read any text in it aloud. english=True reads only
        English text (an English voice cannot pronounce Arabic) and says so if any was skipped."""
        mode = self.ocr_mode
        if mode == "off":
            self._say(phrases.READING_OFF, "medium", english)
            return False
        if mode == "mobile":
            return self._read_on_phone(english, origin, language)

        try:
            # EasyOCR cannot be interrupted and took 8-49 s on the Pi 5: the record's deadline must
            # not end a reading that is still running (the voice assistant waits READ_WAIT = 90 s).
            job_id = self.ocr_jobs.create(origin, "pi_easyocr", context={"english": english, "speak": False},
                                          timeout=PI_OCR_DEADLINE)["id"]
        except J.JobError:
            self._say(phrases.READING_BUSY, "low", english)
            return False

        def task():
            try:
                self.ocr_jobs.start_local(job_id)
                started = time.monotonic()
                image = self.camera.capture_high_resolution()
                lines = self._ocr_reader.read(image)
                self.ocr_jobs.complete_local(job_id, [line.text for line in lines],
                                             int((time.monotonic() - started) * 1000))
                if not lines:
                    self._say(phrases.NO_TEXT, "medium", english)
                    self._record_result("read", phrases.NO_TEXT[0], True, job_id)
                    return
                if english:
                    skipped = [l for l in lines if l.language == "ar" or ARABIC_SCRIPT.search(l.text)]
                    lines = [l for l in lines if l not in skipped]
                    if not lines:
                        self._say(phrases.TEXT_NOT_ENGLISH, "medium", True)
                        self._record_result("read", phrases.TEXT_NOT_ENGLISH[0], True, job_id)
                        return
                print(f"[OCR] Read {len(lines)} line(s)")
                for line in lines:
                    self.voice.read_aloud(line.text, "en" if english else line.language)
                self._record_result("read", "\n".join(line.text for line in lines), True, job_id)
            except Exception as exc:
                print(f"[OCR] Failed: {exc}")
                self.ocr_jobs.fail(job_id, "ocr_failed", "text reading failed on the glasses")
                self._say(phrases.READ_FAILED, "medium", english)
                self._record_result("read", phrases.READ_FAILED[0], False, job_id)

        if not self._run_exclusive(task):
            self.ocr_jobs.cancel(job_id, "busy")
            self._say(phrases.READING_BUSY, "low", english)
            return False
        # Button feedback, not a hazard: "high" would interrupt and drop queued obstacle alerts.
        self._say(phrases.READING, "medium", english)
        return True

    # ── Reading on the phone ──────────────────────────
    def _capture_still(self):
        capture = getattr(self.camera, "capture_still", None)
        if capture is not None:
            return capture()
        # Adapters without a freshness check (ESP32 stream, test stubs).
        return self.camera.capture_high_resolution(), {"source": "high_resolution", "fresh": None}

    def _read_on_phone(self, english, origin, language=None):
        """Capture a fresh still and publish it as a job for the phone. The answer is spoken by
        _on_ocr_finished when the phone's result (or a failure, or the deadline) ends the job."""
        if not self.ocr_jobs.worker_online():
            # Said at once: never "Reading" followed by a long silence when no phone is listening.
            self._say(phrases.READ_NO_PHONE, "medium", english)
            self._record_result("read", phrases.READ_NO_PHONE[0], False)
            return False
        try:
            job = self.ocr_jobs.create(origin, "mobile", language_hint="en" if english else language,
                                       cloud_allowed=Config.OCR_ALLOW_CLOUD,
                                       context={"english": english, "speak": True})
        except J.JobError:
            self._say(phrases.READING_BUSY, "low", english)
            return False
        job_id = job["id"]

        def task():
            started = time.monotonic()
            try:
                frame, info = self._capture_still()
                quality = assess_still(frame)
                jpeg, width, height, jpeg_quality = encode_jpeg(frame, Config.OCR_JPEG_QUALITY,
                                                                Config.OCR_MAX_IMAGE_BYTES)
                info = dict(info, width=width, height=height, jpeg_quality=jpeg_quality, jpeg_bytes=len(jpeg))
                self.ocr_jobs.attach_image(job_id, jpeg, info, quality, (time.monotonic() - started) * 1000)
            except Exception as exc:
                print(f"[OCR] Capture failed: {type(exc).__name__}: {exc}")
                self.ocr_jobs.fail(job_id, "camera_failed", "the camera could not take a picture")

        if not self._run_exclusive(task):
            self.ocr_jobs.cancel(job_id, "busy")
            return False
        # Button feedback, not a hazard: "high" would interrupt and drop queued obstacle alerts.
        self._say(phrases.READING, "medium", english)
        return True

    def repeat_read(self, job_id):
        """Read a finished job's text aloud again: only ever on an explicit request from the user."""
        job = self.ocr_jobs.finished(job_id)
        if job is None:
            return False
        lines = job.get("lines") or []
        if job.get("state") != J.COMPLETED or not lines:
            return False
        budget = Config.OCR_MAX_SPOKEN_CHARS
        for line in lines:
            if budget <= 0:
                break
            text = line["text"][:budget]
            budget -= len(text)
            self.voice.read_aloud(text, line["language"])
        return True

    def cancel_read(self):
        """Stop the reading in progress, if any. A phone result arriving later is refused."""
        return self.ocr_jobs.cancel_active("cancelled")

    FAILURE_PHRASES = {
        "camera_failed": phrases.READ_CAMERA_FAILED, "image_too_large": phrases.READ_CAMERA_FAILED,
        "worker_timeout": phrases.READ_TIMEOUT, "timeout": phrases.READ_TIMEOUT,
        "unsupported_language": phrases.READ_LANGUAGE,
    }
    HINT_PHRASES = {"too_dark": phrases.READ_TOO_DARK, "blurred": phrases.READ_HOLD_STILL}

    def _on_ocr_finished(self, job):
        """Runs once per job (OcrJobManager guarantees it), on whichever thread ended the job.
        Only non-blocking voice calls here. The recognised text is only ever spoken and shown."""
        context = job.get("context") or {}
        if not context.get("speak"):
            return                               # pi_easyocr speaks from its own task
        english = bool(context.get("english"))
        job_id, state, code = job["id"], job["state"], job.get("error_code")
        print(f"[OCR] Job {job_id} {state}" + (f" ({code})" if code else "") +
              f", {len(job.get('lines') or [])} line(s), {job.get('timings_ms', {}).get('total')} ms")
        if state == J.COMPLETED:
            lines = job["lines"]
            if english:
                lines = [l for l in lines if l["language"] != "ar" and not ARABIC_SCRIPT.search(l["text"])]
                if not lines:
                    self._say(phrases.TEXT_NOT_ENGLISH, "medium", True)
                    self._record_result("read", phrases.TEXT_NOT_ENGLISH[0], True, job_id)
                    return
            budget = Config.OCR_MAX_SPOKEN_CHARS
            for line in lines:
                if budget <= 0:
                    break
                text = line["text"][:budget]
                budget -= len(text)
                self.voice.read_aloud(text, "en" if english else line["language"])
            self._record_result("read", "\n".join(l["text"] for l in lines), True, job_id)
        elif state == J.NO_TEXT:
            self._say(phrases.NO_TEXT, "medium", english)
            hints = (job.get("quality") or {}).get("hints") or []
            hint = next((self.HINT_PHRASES[h] for h in hints if h in self.HINT_PHRASES), None)
            if hint:
                self._say(hint, "medium", english)
            self._record_result("read", phrases.NO_TEXT[0], True, job_id)
        elif state == J.CANCELLED:
            if code == "busy":
                self._say(phrases.READING_BUSY, "low", english)
            elif code != "shutdown":
                self._say(phrases.READ_CANCELLED, "medium", english)
            self._record_result("read", phrases.READ_CANCELLED[0], False, job_id)
        else:                                    # failed or expired
            pair = self.FAILURE_PHRASES.get(code, phrases.READ_PHONE_FAILED)
            self._say(pair, "medium", english)
            self._record_result("read", pair[0], False, job_id)

    def ocr_status(self):
        out = self.ocr_jobs.status()
        out.update(mode=self.ocr_mode, allow_cloud=Config.OCR_ALLOW_CLOUD,
                   job_timeout_s=Config.OCR_JOB_TIMEOUT, languages_online=self.ocr_jobs.online_languages())
        pauses = list(getattr(self.camera, "still_interruptions_ms", ()) or ())
        out["still_capture_pauses_ms"] = {"count": len(pauses), "last": pauses[-1] if pauses else None,
                                          "max": max(pauses) if pauses else None}
        return out

    def request_description(self, english=False):
        """Detailed scene description from the local vision-language model. Falls back to
        the YOLO summary when that model is off or fails, so the user always gets an answer."""
        if not self._describer.enabled:
            self.request_summary(english)
            return False

        def task():
            try:
                frame = self.camera.get_frame()
                language = "en" if english else ("ar" if Config.LANGUAGE == "ar" else "en")
                text = self._describer.describe(frame, language)
                self.voice.read_aloud(text, language)
                self._record_result("describe", text, True)
            except Exception as exc:
                print(f"[Scene] Failed, using the object summary: {exc}")
                self._record_result("describe", "The scene description failed; giving the object summary instead.", False)
                self.request_summary(english)

        if not self._run_exclusive(task):
            return False
        self._say(phrases.DESCRIBING, "medium", english)
        return True

    # ── SOS ───────────────────────────────────────────
    def trigger_sos(self, source, message="", latitude=None, longitude=None, request_id=None):
        if self.sos is None:
            raise RuntimeError("SOS service is not running")
        event, created = self.sos.trigger(source, message, latitude, longitude, request_id)
        # Spoken on every press, so a repeat press is never met with silence.
        if event["status"] == sos_states.DRY_RUN:
            self.voice.say(*phrases.SOS_NOT_CONFIGURED, "high")
        elif event["status"] == sos_states.ACCEPTED:
            self.voice.say(*phrases.SOS_SENT, "high")
        else:
            self.voice.say(*phrases.SOS_QUEUED, "high")
        return event, created

    def on_sos_change(self, event):
        """Tell the user what actually happened to their alert."""
        status = event["status"]
        if status == sos_states.ACCEPTED:
            self.voice.say(*phrases.SOS_SENT, "high")
        elif status in (sos_states.FAILED, sos_states.UNKNOWN):
            self.voice.say(*phrases.SOS_FAILED, "danger")

    # ── Status ────────────────────────────────────────
    def status(self):
        detector = self.detector.status()
        return {
            "profile": Config.PROFILE,
            "uptime_s": round(time.time() - self.started_at, 1),
            "camera": {
                "connected": bool(self.camera.connected),
                "last_error": getattr(self.camera, "last_error", None),
            },
            "detector": detector,
            "voice": self.voice.status(),
            "language": Config.LANGUAGE,
            "confidence": Config.CONFIDENCE,
            "sos": {"enabled": self.sos is not None,
                    "dry_run": self.sos.dry_run if self.sos else None},
            "ocr": {"mode": self.ocr_mode, "worker_online": self.ocr_jobs.worker_online(),
                    "allow_cloud": Config.OCR_ALLOW_CLOUD},
        }

    def detections(self):
        return {"boxes": self.detector.get_boxes(), "alerts": list(self.detector.recent_alerts)}

    def diagnostics(self, voice_assistant=None):
        """Live state for the demonstration view (GET /diagnostics)."""
        out = self.detector.diagnostics()
        out["server_time"] = time.time()
        out["ocr"] = self.ocr_status()
        out["voice_output"] = self.voice.status()
        out["voice_assistant"] = None
        if voice_assistant is not None:
            snap = voice_assistant.snapshot()
            session = snap.get("session") or None
            timings = None
            if session:
                def span(a, b):
                    return round(session[b] - session[a], 2) if session.get(a) and session.get(b) else None
                timings = {
                    "transcription_s": span("recorded_at", "transcribed_at"),
                    "answer_s": span("transcribed_at", "answered_at"),
                    "end_of_recording_to_answer_s": span("recorded_at", "answered_at"),
                }
            out["voice_assistant"] = {
                "available": snap.get("available"), "problems": snap.get("problems"),
                "state": session.get("state") if session else "idle",
                "question": session.get("transcript") if session else None,
                "recognition_confidence": session.get("confidence") if session else None,
                "action": session.get("action_label") if session else None,
                "response": session.get("response") if session else None,
                "notes": session.get("notes") if session else [],
                "error": session.get("error") if session else None,
                "timings": timings,
            }
        return out
