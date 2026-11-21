"""
control/controller.py — The user-facing actions of Basira, independent of how they are triggered.

The keyboard window, the GPIO buttons and the HTTP API all call these methods. Slow work
(OCR, scene description) runs on its own worker so it never touches the detection loop.
"""

import time
from concurrent.futures import ThreadPoolExecutor

from ..config import Config
from ..perception.ocr_reader import OcrReader
from ..perception.scene_describer import SceneDescriber
from ..speech import phrases
from ..services import sos as sos_states
from .. import settings_store
from ..settings_store import CONFIDENCE_MAX, CONFIDENCE_MIN, LANGUAGES  # noqa: F401 (re-exported)


class Controller:
    def __init__(self, camera, detector, voice, sos=None, ocr_reader=None, describer=None):
        self.camera   = camera
        self.detector = detector
        self.voice    = voice
        self.sos      = sos
        self._ocr_reader = ocr_reader or OcrReader()
        self._describer  = describer or SceneDescriber()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="on-demand")
        self._busy = False
        self.started_at = time.time()

    def close(self):
        self._pool.shutdown(wait=False)

    # ── Speech controls ───────────────────────────────
    def request_summary(self):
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

    def request_read(self):
        """Capture a high-resolution still and read any text in it aloud."""
        if not Config.OCR_ENABLED:
            self.voice.say(*phrases.READING_OFF, "medium")
            return False

        def task():
            try:
                image = self.camera.capture_high_resolution()
                lines = self._ocr_reader.read(image)
                if not lines:
                    self.voice.say(*phrases.NO_TEXT, "medium")
                    return
                print(f"[OCR] Read {len(lines)} line(s)")
                for line in lines:
                    self.voice.read_aloud(line.text, line.language)
            except Exception as exc:
                print(f"[OCR] Failed: {exc}")
                self.voice.say(*phrases.READ_FAILED, "medium")

        if not self._run_exclusive(task):
            self.voice.say(*phrases.READING_BUSY, "low")
            return False
        # Button feedback, not a hazard: "high" would interrupt and drop queued obstacle alerts.
        self.voice.say(*phrases.READING, "medium")
        return True

    def request_description(self):
        """Detailed scene description from the local vision-language model. Falls back to
        the YOLO summary when that model is off or fails, so the user always gets an answer."""
        if not self._describer.enabled:
            self.request_summary()
            return False

        def task():
            try:
                frame = self.camera.get_frame()
                language = "ar" if Config.LANGUAGE == "ar" else "en"
                self.voice.read_aloud(self._describer.describe(frame, language), language)
            except Exception as exc:
                print(f"[Scene] Failed, using the object summary: {exc}")
                self.request_summary()

        if not self._run_exclusive(task):
            return False
        self.voice.say(*phrases.DESCRIBING, "medium")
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
        }

    def detections(self):
        return {"boxes": self.detector.get_boxes(), "alerts": list(self.detector.recent_alerts)}
