"""
vision/ocr_engines.py — OCR engine adapters behind one small interface.

    engine.available()          → bool (binary / model present)
    engine.recognize(image, psm, cancel, timeout) → EngineOutput(words, languages, warnings)

TesseractEngine runs the Tesseract 5 command-line program: the image goes in
on stdin and TSV comes out on stdout, so no image or text ever touches the
disk. Running it as a separate process (instead of a Python binding) means a
pass can be killed on timeout or cancellation (an SOS), its memory is returned
to the system afterwards, and its CPU priority / thread count can be lowered so
YOLO and the obstacle monitor keep running. Tesseract runs on the CPU only:
it is not accelerated by the Raspberry Pi AI HAT+ (Hailo) NPU.

Other engines (e.g. PaddleOCR, or a Hailo-compiled text detector) can be added
by implementing the same two methods; none is bundled because none has been
verified and measured on Raspberry Pi OS (ARM64) for Arabic yet (docs/ocr.md).
"""

import os
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field

import cv2

from ..config import Config
from .text_layout import Word

PSM = {"document": 3, "text": 3, "sign": 11}   # auto layout / sparse text


class OcrCancelled(Exception):
    pass


class OcrTimeout(Exception):
    pass


class OcrEngineError(Exception):
    """The engine failed (crashed, missing language data...). Never spoken as is."""


@dataclass
class EngineOutput:
    words: list                                    # text_layout.Word, engine order
    languages: list                                # language packs actually used, e.g. ["ara", "eng"]
    warnings: list = field(default_factory=list)   # e.g. "missing_language:ara"
    seconds: float = 0.0


class TesseractEngine:
    name = "tesseract"

    def __init__(self, cmd=None, languages=None, tessdata_dir=None, threads=None, nice=None, dpi=None):
        self.cmd          = cmd or Config.OCR_TESSERACT_CMD or self.find_binary()
        self.wanted       = tuple(languages or Config.OCR_LANGUAGES)
        self.tessdata_dir = tessdata_dir if tessdata_dir is not None else Config.OCR_TESSDATA_DIR
        self.threads      = threads or Config.OCR_THREADS
        self.nice         = Config.OCR_NICE if nice is None else nice
        self.dpi          = dpi or Config.OCR_DPI
        self._installed   = None   # cached language list
        self._version     = None
        self._lock        = threading.Lock()

    # ── Availability ──────────────────────────────────

    @staticmethod
    def find_binary():
        found = shutil.which("tesseract")
        if found:
            return found
        if sys.platform == "win32":
            for base in (os.environ.get("ProgramFiles", r"C:\Program Files"),
                         os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                         os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs")):
                path = os.path.join(base, "Tesseract-OCR", "tesseract.exe")
                if os.path.isfile(path):
                    return path
        return None

    def available(self):
        return bool(self.cmd) and bool(self.languages()[0])

    def _exe(self):
        return [self.cmd]

    def _base_cmd(self):
        cmd = self._exe()
        if self.tessdata_dir:
            cmd += ["--tessdata-dir", str(self.tessdata_dir)]
        return cmd

    def installed_languages(self):
        if self._installed is None:
            if not self.cmd:
                return set()
            try:
                out = subprocess.run(self._base_cmd() + ["--list-langs"], capture_output=True,
                                     timeout=10, text=True, encoding="utf-8", errors="replace")
                lines = (out.stdout or "").splitlines()
                self._installed = {ln.strip() for ln in lines[1:] if ln.strip()}
            except (OSError, subprocess.SubprocessError) as e:
                print(f"[OCR] Could not run Tesseract ({type(e).__name__})")
                self._installed = set()
        return self._installed

    def languages(self):
        """(languages to use, warnings about missing packs)."""
        installed = self.installed_languages()
        use = [lang for lang in self.wanted if lang in installed]
        warnings = [f"missing_language:{lang}" for lang in self.wanted if lang not in installed]
        return use, warnings

    def version(self):
        if self._version is None and self.cmd:
            try:
                out = subprocess.run(self._exe() + ["--version"], capture_output=True, timeout=10,
                                     text=True, encoding="utf-8", errors="replace")
                first = ((out.stdout or "") + (out.stderr or "")).strip().splitlines()
                self._version = first[0] if first else "unknown"
            except (OSError, subprocess.SubprocessError):
                self._version = "unknown"
        return self._version

    # ── Recognition ───────────────────────────────────

    def command(self, psm, languages):
        return self._base_cmd() + ["stdin", "stdout", "-l", "+".join(languages), "--psm", str(psm),
                                   "--dpi", str(self.dpi), "-c", "preserve_interword_spaces=1", "tsv"]

    def _env(self):
        env = dict(os.environ)
        env["OMP_THREAD_LIMIT"] = str(self.threads)
        return env

    def _preexec(self):
        if sys.platform == "win32" or not self.nice:
            return None
        nice = self.nice
        return lambda: os.nice(nice)

    def recognize(self, image, psm=3, cancel=None, timeout=None):
        """Words of `image` (grey/BGR numpy array). Raises OcrCancelled / OcrTimeout / OcrEngineError."""
        languages, warnings = self.languages()
        if not languages:
            raise OcrEngineError("no Tesseract language data")
        ok, png = cv2.imencode(".png", image, [cv2.IMWRITE_PNG_COMPRESSION, 1])
        if not ok:
            raise OcrEngineError("could not encode the image")
        data = png.tobytes()
        del png
        timeout = Config.OCR_TIMEOUT if timeout is None else timeout
        t0 = time.monotonic()
        with self._lock:    # one Tesseract process at a time
            stdout = self._run(self.command(psm, languages), data, cancel, t0 + timeout)
        words = parse_tsv(stdout)
        return EngineOutput(words, languages, warnings, round(time.monotonic() - t0, 3))

    def _run(self, cmd, data, cancel, deadline):
        kwargs = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        else:
            kwargs["preexec_fn"] = self._preexec()
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, env=self._env(), **kwargs)
        except OSError as e:
            raise OcrEngineError(f"could not start Tesseract ({type(e).__name__})") from e
        try:
            first = True
            while True:
                if cancel is not None and cancel.is_set():
                    raise OcrCancelled()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise OcrTimeout()
                try:
                    # Retrying communicate() after TimeoutExpired loses no output (Python docs)
                    out, err = proc.communicate(data if first else None, timeout=min(0.2, remaining))
                    break
                except subprocess.TimeoutExpired:
                    first = False
        except BaseException:
            proc.kill()
            try:
                proc.communicate(timeout=2)
            except (subprocess.SubprocessError, OSError):
                pass
            raise
        if proc.returncode != 0:
            detail = (err or b"").decode("utf-8", "replace").strip().splitlines()
            raise OcrEngineError(f"Tesseract exit {proc.returncode}: {detail[-1][:120] if detail else ''}")
        return out.decode("utf-8", "replace")


def parse_tsv(tsv):
    """Tesseract TSV → Words (level 5 rows with text). conf -1 means "no value" → None."""
    words = []
    lines = tsv.splitlines()
    if not lines:
        return words
    header = lines[0].split("\t")
    try:
        col = {name: header.index(name) for name in
               ("level", "block_num", "par_num", "line_num", "left", "top", "width", "height", "conf", "text")}
    except ValueError:
        return words
    for row in lines[1:]:
        parts = row.split("\t")
        if len(parts) <= col["text"] or parts[col["level"]] != "5":
            continue
        text = parts[col["text"]].strip()
        if not text:
            continue
        try:
            conf = float(parts[col["conf"]])
            bbox = tuple(int(parts[col[k]]) for k in ("left", "top", "width", "height"))
            block, par, line = (int(parts[col[k]]) for k in ("block_num", "par_num", "line_num"))
        except ValueError:
            continue
        words.append(Word(text=text, bbox=bbox, confidence=None if conf < 0 else conf,
                          block=block, paragraph=par, line=line))
    return words


def make_engine(name=None):
    """The configured engine, or None when it can't run here."""
    name = name or Config.OCR_ENGINE
    if name in ("auto", "tesseract"):
        engine = TesseractEngine()
        if engine.available():
            return engine
        if name == "tesseract" or not engine.cmd:
            missing = "the tesseract program" if not engine.cmd else "Arabic/English language data"
            print(f"[OCR] Tesseract unavailable — missing {missing} "
                  "(Pi: sudo apt install tesseract-ocr tesseract-ocr-ara tesseract-ocr-eng)")
    return None
