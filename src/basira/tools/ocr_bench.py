"""
tools/ocr_bench.py — Measure text reading on real images and on the real Pi.

Accuracy on a labelled dataset (CER / WER, Arabic and English reported separately):

    python -m basira.tools.ocr_bench dataset data/ocr_eval --mode text
    python -m basira.tools.ocr_bench dataset data/ocr_eval --variants      # does preprocessing help?

    Dataset layout: one image per sample (.jpg/.png) with the exact expected text next
    to it in a .txt file of the same name (UTF-8, reading order). The language is taken
    from the file name prefix: ar_*, en_*, mixed_* (anything else: "other").

Live latency on the Pi (camera still → OCR → first audio), N runs:

    python -m basira.tools.ocr_bench live --runs 10 --mode sign

Reports per-stage times, peak RAM of the OCR process (Linux), CPU time and SoC
temperature. Nothing is uploaded; images are only read from disk.
"""

import argparse
import json
import os
import re
import statistics
import sys
import time
import unicodedata
from pathlib import Path

import cv2

from ..config import Config

_AR_NORMAL = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه", "ـ": None})
_DIACRITICS = re.compile("[ً-ْٰ]")


def normalize(text, arabic_letters=False):
    t = unicodedata.normalize("NFKC", text or "")
    t = _DIACRITICS.sub("", t)
    if arabic_letters:
        t = t.translate(_AR_NORMAL)
    return " ".join(t.split())


def edit_distance(a, b):
    """Levenshtein distance between two sequences."""
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def error_rates(reference, hypothesis, arabic_letters=False):
    """(CER, WER) of hypothesis against reference; both 0..1+ (insertions can exceed 1)."""
    ref, hyp = normalize(reference, arabic_letters), normalize(hypothesis, arabic_letters)
    cer = edit_distance(ref, hyp) / max(1, len(ref))
    wer = edit_distance(ref.split(), hyp.split()) / max(1, len(ref.split()))
    return cer, wer


def language_of(path):
    name = Path(path).name.lower()
    for lang in ("ar", "en", "mixed"):
        if name.startswith(lang + "_"):
            return lang
    return "other"


def soc_temperature():
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as f:
            return int(f.read().strip()) / 1000.0
    except (OSError, ValueError):
        return None


def child_peak_rss_mb():
    """Peak RSS of finished child processes (Tesseract) — Linux only."""
    try:
        import resource
        return resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024.0
    except (ImportError, AttributeError):
        return None


def self_peak_rss_mb():
    try:
        import resource
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0
    except (ImportError, AttributeError):
        return None


def _stats(values):
    values = [v for v in values if v is not None]
    if not values:
        return None
    return {"mean": round(statistics.mean(values), 3), "median": round(statistics.median(values), 3),
            "max": round(max(values), 3), "n": len(values)}


def _engine_or_exit():
    from ..vision.ocr_engines import TesseractEngine
    engine = TesseractEngine()
    if not engine.available():
        sys.exit("Tesseract with ara/eng data is not installed "
                 "(sudo apt install tesseract-ocr tesseract-ocr-ara tesseract-ocr-eng)")
    return engine


# ── Dataset accuracy ──────────────────────────────────

def _variant_service(engine, variant):
    """OcrService whose preprocessing is forced to one variant (for --variants)."""
    from ..vision import text_preprocessing as tp
    from ..vision.ocr_service import OcrService

    class Forced(OcrService):
        def recognize(self, frame, mode="text", cancel=None, deadline=None):
            original_prepare, original_alt = tp.prepare, tp.alternative
            try:
                if variant == "raw":
                    tp.prepare = lambda f, m="text", q=None: tp.Prepared(tp.to_gray(f), ["gray"])
                elif variant == "binarize":
                    tp.prepare = lambda f, m="text", q=None: tp.Prepared(tp.binarize(tp.to_gray(f)),
                                                                        ["gray", "binarize"])
                tp.alternative = lambda *a: None
                return super().recognize(frame, mode, cancel, deadline)
            finally:
                tp.prepare, tp.alternative = original_prepare, original_alt
    return Forced(engine)


def run_dataset(folder, mode, variants=False, arabic_letters=False):
    from ..vision.ocr_service import OcrService
    engine = _engine_or_exit()
    images = sorted(p for p in Path(folder).iterdir() if p.suffix.lower() in (".jpg", ".jpeg", ".png"))
    samples = [(p, p.with_suffix(".txt")) for p in images if p.with_suffix(".txt").exists()]
    if not samples:
        sys.exit(f"No image + .txt pairs in {folder}")
    names = ["default", "raw", "binarize"] if variants else ["default"]
    services = {n: (OcrService(engine) if n == "default" else _variant_service(engine, n)) for n in names}
    report = {"engine": engine.version(), "languages": engine.languages()[0], "mode": mode,
              "samples": len(samples), "variants": {}}
    for name, svc in services.items():
        rows, by_lang = [], {}
        for img_path, txt_path in samples:
            frame = cv2.imread(str(img_path))
            if frame is None:
                print(f"  skip unreadable {img_path.name}")
                continue
            reference = txt_path.read_text(encoding="utf-8")
            t0 = time.monotonic()
            result = svc.recognize(frame, mode)
            total = time.monotonic() - t0
            cer, wer = error_rates(reference, result.text, arabic_letters)
            lang = language_of(img_path)
            row = {"file": img_path.name, "lang": lang, "cer": round(cer, 4), "wer": round(wer, 4),
                   "confidence": result.confidence, "seconds": round(total, 3),
                   "ocr_seconds": result.durations.get("ocr"), "warnings": result.warnings,
                   "steps": result.steps, "error": result.error}
            rows.append(row)
            by_lang.setdefault(lang, []).append(row)
            print(f"  [{name}] {img_path.name}: CER {cer:.3f} WER {wer:.3f} "
                  f"conf {result.confidence} {total:.2f}s")
        report["variants"][name] = {
            "per_language": {lang: {"cer": _stats([r["cer"] for r in rs]), "wer": _stats([r["wer"] for r in rs]),
                                    "seconds": _stats([r["seconds"] for r in rs])}
                             for lang, rs in by_lang.items()},
            "rows": rows,
        }
    report["peak_rss_mb"] = {"tesseract": child_peak_rss_mb(), "python": self_peak_rss_mb()}
    return report


# ── Live latency (Pi) ─────────────────────────────────

def run_live(runs, mode):
    from ..camera import make_frame_source
    from ..speech import piper as piper_tts
    from ..vision.ocr_service import OcrService, capture_still
    engine = _engine_or_exit()
    source = make_frame_source()
    source.start()
    deadline = time.monotonic() + 15
    while source.get_frame() is None and time.monotonic() < deadline:
        time.sleep(0.1)
    if source.get_frame() is None:
        sys.exit("No camera frames")
    svc = OcrService(engine)
    rows = []
    temp_start = soc_temperature()
    cpu0 = os.times()
    for i in range(runs):
        t0 = time.monotonic()
        result = svc.read(lambda: capture_still(source), mode)
        ocr_done = time.monotonic()
        first_audio = None
        if result.has_text and piper_tts.available():
            from ..assistant.reading_session import make_chunks, script_runs
            chunk = make_chunks(result.paragraphs)[0].text
            run_text, lang = script_runs(chunk)[0]
            path = os.path.join(str(Config.RUNTIME_DIR), "bench_tts.wav")
            os.makedirs(str(Config.RUNTIME_DIR), exist_ok=True)
            if piper_tts.synthesize(run_text, path, lang == "ar"):
                first_audio = time.monotonic() - t0
            try:
                os.remove(path)
            except OSError:
                pass
        row = {"run": i + 1, "capture": result.durations.get("capture"),
               "quality": result.durations.get("quality"), "preprocess": result.durations.get("preprocess"),
               "ocr": result.durations.get("ocr"), "layout": result.durations.get("layout"),
               "command_to_text": round(ocr_done - t0, 3),
               "command_to_first_audio": None if first_audio is None else round(first_audio, 3),
               "words": result.word_count, "confidence": result.confidence, "warnings": result.warnings,
               "image": result.image_size, "temp_c": soc_temperature()}
        rows.append(row)
        print(f"  run {i + 1}: capture {row['capture']}s ocr {row['ocr']}s "
              f"text {row['command_to_text']}s audio {row['command_to_first_audio']}s "
              f"{row['words']} words, {row['temp_c']} C")
        time.sleep(1)
    cpu1 = os.times()
    source.stop()
    keys = ("capture", "quality", "preprocess", "ocr", "layout", "command_to_text", "command_to_first_audio")
    return {"engine": engine.version(), "mode": mode, "runs": rows,
            "summary": {k: _stats([r[k] for r in rows]) for k in keys},
            "cpu_seconds": {"user+children": round((cpu1.user - cpu0.user) + (cpu1.children_user - cpu0.children_user), 2),
                            "system+children": round((cpu1.system - cpu0.system)
                                                     + (cpu1.children_system - cpu0.children_system), 2)},
            "peak_rss_mb": {"tesseract": child_peak_rss_mb(), "python": self_peak_rss_mb()},
            "temp_c": {"start": temp_start, "end": soc_temperature()}}


def main(argv=None):
    # argparse can print Arabic examples while stdout is a Windows cp1252 pipe.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    p = argparse.ArgumentParser(prog="basira-ocr-bench", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("dataset", help="CER / WER on labelled images")
    d.add_argument("folder")
    d.add_argument("--mode", default="text", choices=("text", "sign", "document"))
    d.add_argument("--variants", action="store_true", help="compare default / raw / binarize preprocessing")
    d.add_argument("--arabic-letters", action="store_true",
                   help="also unify أ/إ/آ→ا, ى→ي, ة→ه before scoring (report which you used)")
    d.add_argument("--json", help="write the full report here")
    live = sub.add_parser("live", help="camera → OCR → first audio latency on this device")
    live.add_argument("--runs", type=int, default=10)
    live.add_argument("--mode", default="text", choices=("text", "sign", "document"))
    live.add_argument("--json")
    args = p.parse_args(argv)
    if args.cmd == "dataset":
        report = run_dataset(args.folder, args.mode, args.variants, args.arabic_letters)
        for name, v in report["variants"].items():
            print(f"\n{name}:")
            for lang, s in v["per_language"].items():
                print(f"  {lang:6} CER {s['cer']}  WER {s['wer']}  time {s['seconds']}")
    else:
        report = run_live(args.runs, args.mode)
        print(json.dumps(report["summary"], indent=2))
    print(f"\nPeak RAM (MB): {report['peak_rss_mb']}")
    if args.json:
        Path(args.json).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Report: {args.json}")


if __name__ == "__main__":
    main()
