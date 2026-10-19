"""
vision/ocr_service.py — Offline text reading: camera still → quality check → preprocessing →
OCR engine → reading order → OcrResult.

    service = OcrService(make_engine())
    result  = service.read(capture, mode="text", cancel=event, on_hint=say)

`capture` is a callable returning a BGR frame (see capture_still); `on_hint`
is called with a short hint key ("blurry", "dark", ...) at most once, before the
single recapture. Bounded everywhere: OCR_MAX_CAPTURES captures,
OCR_MAX_PASSES engine passes per capture, OCR_TIMEOUT per pass and
OCR_TOTAL_BUDGET for the whole request; `cancel` (set by an SOS) stops at the
next check and kills a running Tesseract process.

Nothing is invented: the text is exactly the engine's words (in reading
order), confidence values are the engine's own (None when it gives none), and
frames live only in memory for the duration of the call.
"""

import re
import threading
import time
from dataclasses import asdict, dataclass, field

from ..config import Config
from . import text_preprocessing as tp
from .ocr_engines import PSM, OcrCancelled, OcrEngineError, OcrTimeout
from .text_layout import build_paragraphs, direction_of, letter_counts, mean_confidence, script_of

# Errors (result.error): the caller turns these into short spoken phrases, never raw messages
CAMERA, TIMEOUT, ENGINE, CANCELLED = "camera", "timeout", "engine", "cancelled"

# Content where a misread can hurt: medication, doses, amounts, warnings, expiry dates
_IMPORTANT = re.compile(
    r"\b(?:mg|mcg|ml|iu|units?|tablets?|capsules?|dose|dosage|daily|twice|times|prescription|rx|"
    r"warning|danger|caution|poison|toxic|flammable|expir\w*|exp|use by|do not|keep out)\b|"
    r"(?:ملجم|مجم|مللي|ملي|جرعة|جرعه|أقراص|اقراص|قرص|كبسول|كبسولة|مرات|يوميا|يومياً|روشتة|"
    r"تحذير|خطر|خطير|احذر|سام|سامة|قابل للاشتعال|صلاحية|الصلاحية|انتهاء|لا تستخدم|ممنوع)",
    re.IGNORECASE)
_JUNK = re.compile(r"^[\W_]+$")                # a "word" of only punctuation / symbols


@dataclass
class TextBlock:
    text: str
    bbox: tuple | None          # (x, y, w, h) in the captured frame; None after rotation / warp
    confidence: float | None    # mean of the engine's word confidences (0-100), or None
    script: str                 # arabic | latin | mixed | number | other
    direction: str              # rtl | ltr
    lines: list = field(default_factory=list)   # line texts in reading order


@dataclass
class OcrResult:
    text: str = ""
    blocks: list = field(default_factory=list)
    languages: list = field(default_factory=list)   # "ar" / "en" found in the text
    scripts: list = field(default_factory=list)
    confidence: float | None = None                 # mean engine word confidence, or None
    low_confidence_words: int = 0
    word_count: int = 0
    engine: str = ""
    mode: str = "text"
    durations: dict = field(default_factory=dict)   # seconds: capture, quality, preprocess, ocr, layout, total
    warnings: list = field(default_factory=list)    # blurry | dark | glare | tilted | partial | low_confidence |
                                                    # important_content | low_resolution | unsupported_script |
                                                    # missing_language:<lang> | ...
    quality: dict = field(default_factory=dict)
    steps: list = field(default_factory=list)       # preprocessing actually applied
    attempts: int = 0                               # captures used
    passes: int = 0                                 # engine passes used
    image_size: tuple = (0, 0)
    error: str | None = None                        # camera | timeout | engine | cancelled

    @property
    def has_text(self):
        return bool(self.text.strip())

    @property
    def paragraphs(self):
        return [b.text for b in self.blocks]

    @property
    def uncertain(self):
        return "low_confidence" in self.warnings

    @property
    def important(self):
        return "important_content" in self.warnings

    def to_dict(self, include_text=True):
        d = asdict(self)
        if not include_text:                         # for logs: shape, never content
            d["text"] = f"<{len(self.text)} chars>"
            d["blocks"] = [{"chars": len(b.text), "script": b.script, "confidence": b.confidence,
                            "bbox": b.bbox} for b in self.blocks]
        return d

    def log_summary(self):
        conf = "n/a" if self.confidence is None else f"{self.confidence:.0f}"
        t = self.durations
        return (f"{self.word_count} words / {len(self.blocks)} blocks, conf {conf}, scripts "
                f"{','.join(self.scripts) or '-'}, warnings {','.join(self.warnings) or '-'}, "
                f"capture {t.get('capture', 0):.2f}s ocr {t.get('ocr', 0):.2f}s total {t.get('total', 0):.2f}s")


def is_important(text):
    return bool(_IMPORTANT.search(text or ""))


# ── Capture ───────────────────────────────────────────

def capture_still(source, snapshot_provider=None, timeout=None, cancel=None, clock=time.monotonic,
                  sleep=time.sleep):
    """
    A fresh frame for OCR: an Omi Glass photo if configured, else a high-resolution
    still from the Pi camera (camera/picamera.py capture_still), else the next video
    frame that arrives *after* this call (never a buffered old one). None on failure.
    """
    timeout = Config.OCR_CAPTURE_TIMEOUT if timeout is None else timeout
    if snapshot_provider:
        try:
            frame = snapshot_provider()
            if frame is not None:
                return frame
        except Exception as e:
            print(f"[OCR] Snapshot failed ({type(e).__name__}) — using the camera")
    if source is None:
        return None
    still = getattr(source, "capture_still", None)
    if still and Config.OCR_STILL_CAPTURE:
        try:
            frame = still(timeout=timeout, max_side=Config.OCR_STILL_MAX_SIDE)
            if frame is not None:
                return frame
        except Exception as e:
            print(f"[OCR] Still capture failed ({type(e).__name__}) — using a video frame")
    start = clock()
    while clock() - start < timeout:
        if cancel is not None and cancel.is_set():
            return None
        try:
            frame, arrived = source.get_frame_with_time()
        except Exception as e:
            print(f"[OCR] Camera read failed ({type(e).__name__})")
            return None
        if frame is not None and arrived is not None and arrived >= start:
            return frame
        sleep(0.03)
    return None


# ── Service ───────────────────────────────────────────

class OcrService:
    def __init__(self, engine, clock=time.monotonic, sleep=time.sleep):
        self.engine = engine
        self.clock  = clock
        self.sleep  = sleep
        self._lock  = threading.Lock()

    @property
    def name(self):
        return getattr(self.engine, "name", "ocr")

    def read(self, capture, mode="text", cancel=None, on_hint=None):
        """Capture (with one bounded recapture) and recognise. Always returns an OcrResult."""
        cancel = cancel or threading.Event()
        t_start = self.clock()
        deadline = t_start + Config.OCR_TOTAL_BUDGET
        best, hinted = None, False
        with self._lock:
            for attempt in range(1, max(1, Config.OCR_MAX_CAPTURES) + 1):
                if cancel.is_set():
                    return OcrResult(mode=mode, error=CANCELLED, attempts=attempt - 1, engine=self.name)
                t0 = self.clock()
                frame = capture()
                capture_s = self.clock() - t0
                if frame is None:
                    if best is not None:
                        break
                    return OcrResult(mode=mode, error=CANCELLED if cancel.is_set() else CAMERA,
                                     attempts=attempt, engine=self.name,
                                     durations={"capture": round(capture_s, 3)})
                result = self.recognize(frame, mode, cancel, deadline)
                del frame
                result.attempts = attempt
                result.durations["capture"] = round(capture_s, 3)
                if result.error in (CANCELLED, ENGINE):
                    best = result
                    break
                best = self._better(best, result)
                hint = self.retry_hint(result)
                if (not hint or attempt >= Config.OCR_MAX_CAPTURES
                        or deadline - self.clock() < Config.OCR_RECAPTURE_DELAY + 2):
                    break
                if on_hint and not hinted:
                    hinted = True
                    try:
                        on_hint(hint)
                    except Exception as e:
                        print(f"[OCR] Hint failed: {type(e).__name__}")
                if self._wait(cancel, Config.OCR_RECAPTURE_DELAY):
                    break
        best.attempts = attempt                  # captures used, whichever one gave the result
        best.durations["total"] = round(self.clock() - t_start, 3)
        return best

    def _wait(self, cancel, seconds):
        """Sleep, returning True early if cancelled."""
        end = self.clock() + seconds
        while self.clock() < end:
            if cancel.is_set():
                return True
            self.sleep(0.05)
        return cancel.is_set()

    @staticmethod
    def _better(a, b):
        if a is None:
            return b
        score = lambda r: (r.has_text, sum(len(bl.text) for bl in r.blocks) * ((r.confidence or 50) / 100))
        return b if score(b) > score(a) else a

    @staticmethod
    def retry_hint(result):
        """Hint key worth one recapture: only when nothing was read and the image was the problem."""
        if result.has_text and not result.uncertain:
            return None
        if result.error == TIMEOUT:
            return None
        issues = result.quality.get("issues", [])
        for key in ("dark", "blurry", "glare", "tilted"):
            if key in issues:
                return key
        if not result.has_text:
            return "closer"
        return None

    # ── One frame ─────────────────────────────────────

    def recognize(self, frame, mode="text", cancel=None, deadline=None):
        """OCR one frame: quality → preprocessing → up to OCR_MAX_PASSES engine passes → layout."""
        cancel = cancel or threading.Event()
        deadline = deadline or (self.clock() + Config.OCR_TOTAL_BUDGET)
        times = {}
        h, w = frame.shape[:2]
        t = self.clock()
        quality = tp.assess_quality(frame)
        times["quality"] = round(self.clock() - t, 3)
        t = self.clock()
        prepared = tp.prepare(frame, mode, quality)
        times["preprocess"] = round(self.clock() - t, 3)

        result = OcrResult(mode=mode, engine=self.name, quality=asdict(quality), image_size=(w, h))
        warnings = list(quality.issues)
        if "no_text_visible" in warnings:
            warnings.remove("no_text_visible")       # a hint for retries, not a result warning
        if max(h, w) < 1000:
            warnings.append("low_resolution")

        psm = PSM.get(mode, 3)
        tried, best_words, best_prep, ocr_s = set(), None, prepared, 0.0
        candidate = prepared
        for n in range(max(1, Config.OCR_MAX_PASSES)):
            remaining = deadline - self.clock()
            if remaining < 1:
                if best_words is None:
                    result.error = TIMEOUT
                break
            try:
                out = self.engine.recognize(candidate.image, psm=psm, cancel=cancel,
                                            timeout=min(Config.OCR_TIMEOUT, remaining))
            except OcrCancelled:
                result.error = CANCELLED
                break
            except OcrTimeout:
                print("[OCR] Pass timed out")
                if best_words is None:
                    result.error = TIMEOUT
                break
            except OcrEngineError as e:
                print(f"[OCR] Engine error: {e}")
                if best_words is None:
                    result.error = ENGINE
                break
            ocr_s += out.seconds
            result.passes = n + 1
            for wmsg in out.warnings:
                if wmsg not in warnings:
                    warnings.append(wmsg)
            words = self._clean(out.words)
            if best_words is None or self._word_score(words) > self._word_score(best_words):
                best_words, best_prep = words, candidate
            if self._good_enough(best_words):
                break
            # A weak pass: one alternative (binarised, or turned 180° for upside-down text);
            # sparse-text mode as well when the default layout found nothing
            if not best_words and psm == 3:
                psm = 11
            alt = tp.alternative(prepared, quality, tried)
            if alt is None:
                break
            candidate, name = alt
            tried.add(name)
            if name == "rotate180":
                psm = PSM.get(mode, 3)
        del candidate
        times["ocr"] = round(ocr_s, 3)
        result.steps = best_prep.steps

        t = self.clock()
        if best_words:
            self._fill(result, best_words, best_prep, warnings)
        times["layout"] = round(self.clock() - t, 3)
        result.durations = times
        result.warnings = warnings
        return result

    # ── Helpers ───────────────────────────────────────

    @staticmethod
    def _clean(words):
        """Drop noise: very low confidence words, and symbol-only "words" that aren't confident."""
        kept = []
        for w in words:
            c = w.confidence
            if c is not None and c < Config.OCR_MIN_WORD_CONF:
                continue
            if _JUNK.match(w.text) and (c is None or c < 70):
                continue
            kept.append(w)
        return kept

    @staticmethod
    def _word_score(words):
        return sum(len(w.text) * ((w.confidence if w.confidence is not None else 50) / 100) for w in words)

    @staticmethod
    def _good_enough(words):
        conf = mean_confidence(words)
        return bool(words) and (conf is None or conf >= Config.OCR_LOW_CONF)

    @staticmethod
    def _fill(result, words, prepared, warnings):
        conf = mean_confidence(words)
        letters = sum(sum(letter_counts(w.text)) for w in words)
        # Too little, too unsure: report "no readable text" instead of reading out guesses
        if conf is not None and conf < Config.OCR_MIN_RESULT_CONF and (len(words) < 4 or letters < 12):
            warnings.append("unreliable_text_dropped")
            return
        page_dir = direction_of(" ".join(w.text for w in words))
        paragraphs = build_paragraphs(words, page_dir)
        H, W = prepared.image.shape[:2]
        blocks, scripts = [], []
        for p in paragraphs:
            blocks.append(TextBlock(text=p.text, bbox=prepared.to_original(p.bbox), confidence=p.confidence,
                                    script=p.script, direction=p.direction, lines=[ln.text for ln in p.lines]))
            x, y, w, h = p.bbox
            if (x <= 2 or y <= 2 or x + w >= W - 2 or y + h >= H - 2) and "crop" not in prepared.steps \
                    and "partial" not in warnings:
                warnings.append("partial")       # text touching the frame edge may be cut off
        text = "\n".join(b.text for b in blocks)
        for w in words:
            s = script_of(w.text)
            if s in ("arabic", "latin", "other") and s not in scripts:
                scripts.append(s)
            elif s == "mixed":
                for part in ("arabic", "latin"):
                    if part not in scripts:
                        scripts.append(part)
        result.text = text
        result.blocks = blocks
        result.scripts = scripts
        result.languages = [lang for s, lang in (("arabic", "ar"), ("latin", "en")) if s in scripts]
        result.confidence = conf
        result.word_count = len(words)
        result.low_confidence_words = sum(1 for w in words if w.confidence is not None
                                          and w.confidence < Config.OCR_LOW_CONF)
        if "other" in scripts:
            warnings.append("unsupported_script")
        if conf is not None and (conf < Config.OCR_LOW_CONF or result.low_confidence_words > 0.3 * len(words)):
            warnings.append("low_confidence")
        if is_important(text):
            warnings.append("important_content")
