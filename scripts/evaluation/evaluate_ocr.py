"""
Read rendered signs and report character accuracy, time and memory.

Rendered text is the easy case: clean, sharp and well lit. A good score here says the pipeline
works, not that a sign photographed while walking will be read. Run scripts/evaluation/make_ocr_samples.ps1
first; it uses Windows' text renderer, which shapes Arabic correctly.

    python scripts/evaluation/evaluate_ocr.py --samples benchmarks/ocr_samples --out benchmarks/results/ocr_x86
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))


VIEWS = (0, 5, -5, "degraded")


def edit_distance(a, b):
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[-1] + 1, previous[j - 1] + (ca != cb)))
        previous = current
    return previous[-1]


def normalise(text):
    return re.sub(r"\s+", " ", text).strip().casefold()


def rotate(image, degrees):
    h, w = image.shape[:2]
    matrix = cv2.getRotationMatrix2D((w / 2, h / 2), degrees, 1.0)
    return cv2.warpAffine(image, matrix, (w, h), borderValue=(255, 255, 255))


def degrade(image):
    """Roughly a sign seen from further away while moving: small, soft, noisy, low contrast."""
    h, w = image.shape[:2]
    small = cv2.resize(image, (w // 3, h // 3), interpolation=cv2.INTER_AREA)
    soft = cv2.GaussianBlur(small, (3, 3), 0)
    faded = cv2.convertScaleAbs(soft, alpha=0.6, beta=50)
    noise = np.random.default_rng(0).normal(0, 10, faded.shape)
    return np.clip(faded + noise, 0, 255).astype(np.uint8)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--samples", default="benchmarks/ocr_samples")
    ap.add_argument("--out", default="benchmarks/results/ocr")
    args = ap.parse_args()

    import psutil
    from basira.perception.ocr_reader import OcrReader
    from basira.utils.performance_monitor import collect_environment

    process = psutil.Process()
    before_mb = process.memory_info().rss / 2**20
    reader = OcrReader()
    started = time.perf_counter()
    reader._load()
    load_s = time.perf_counter() - started

    samples = json.loads((Path(args.samples) / "samples.json").read_text(encoding="utf-8"))
    rows = []
    for sample in samples:
        image = cv2.imread(str(Path(args.samples) / sample["file"]))
        truth = normalise(sample["text"])
        for angle in VIEWS:
            view = degrade(image) if angle == "degraded" else rotate(image, angle)
            for mode in ("with_prepare", "raw"):
                started = time.perf_counter()
                if mode == "with_prepare":
                    lines = reader.read(view)
                    got = " ".join(line.text for line in lines)
                else:
                    results = reader._reader.readtext(view, detail=1, paragraph=False)
                    words = [(b, t.strip(), float(c)) for b, t, c in results if t.strip()]
                    got = " ".join(line.text for line in reader._lines(words))
                seconds = time.perf_counter() - started
                got = normalise(got)
                rows.append({"file": sample["file"], "language": sample["language"], "angle": angle, "mode": mode,
                             "truth": truth, "read": got, "seconds": seconds,
                             "cer": edit_distance(got, truth) / max(len(truth), 1)})
                print(f"{sample['language']} {angle} {mode}: CER {rows[-1]['cer']:.2f} {seconds:.2f}s", flush=True)

    summary = {}
    for language in ("en", "ar"):
        for mode in ("with_prepare", "raw"):
            for angle in VIEWS:
                picked = [r for r in rows if r["language"] == language and r["mode"] == mode and r["angle"] == angle]
                if picked:
                    summary[f"{language}/{mode}/{angle}"] = {
                        "mean_cer": float(np.mean([r["cer"] for r in picked])),
                        "mean_seconds": float(np.mean([r["seconds"] for r in picked])),
                    }
    report = {"host": collect_environment()["host_label"], "gpu": False, "load_seconds": load_s,
              "rss_added_mb": process.memory_info().rss / 2**20 - before_mb,
              "summary": summary, "rows": rows}
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "ocr_results.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "rows"}, indent=1))


if __name__ == "__main__":
    main()
