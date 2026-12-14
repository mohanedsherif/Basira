"""
OCR benchmark: one corpus, one scoring, every provider. Nothing is estimated: a metric that was
not measured is written as "pending", never filled in.

Corpus: a folder with manifest.json (see benchmarks/ocr_corpus/manifest.example.json):
    [{"file": "printed_en_01.jpg", "text": "WELCOME TO BASIRA", "language": "en",
      "category": "printed_en", "tags": ["large"]}, ...]
"text": "" marks an image with no text (scored for false positives). Photographs are NOT
committed to git; keep the corpus outside the repository or in an ignored folder.

Providers (--provider):
    pi_easyocr          EasyOCR on this machine (run it ON THE PI for Pi numbers): cold start
                        (model load) and warm per-image inference, CPU and memory.
    results:<file.json> results recorded elsewhere, e.g. on the phone:
                        {"provider": "mlkit_latin", "device": "Pixel 7", "results":
                         {"printed_en_01.jpg": {"text": "...", "ms": 412}, ...}}
    live:<url>          end to end through the glasses API: for each manifest entry you hold
                        that sample in front of the camera and press Enter; the glasses capture,
                        the paired phone reads, and the job's own timings are recorded.
                        Needs BASIRA_API_TOKEN in the environment.

    python scripts/evaluation/ocr_benchmark.py --corpus D:/ocr_corpus --provider pi_easyocr --out benchmarks/results/ocr_pi
    python scripts/evaluation/ocr_benchmark.py --corpus D:/ocr_corpus --provider results:phone_mlkit.json --out ...
    python scripts/evaluation/ocr_benchmark.py --corpus D:/ocr_corpus --provider live:http://192.168.100.203:8765 --out ...
"""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys
import time
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

PENDING = "pending"
_ARABIC_MARKS = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\u0640]")   # harakat, tatweel
_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")


def normalise(text):
    """Scoring form: NFKC, case-folded, Arabic diacritics/tatweel removed, digits unified,
    alef/yeh/teh-marbuta variants folded, punctuation dropped, whitespace collapsed."""
    text = unicodedata.normalize("NFKC", str(text or "")).casefold()
    text = _ARABIC_MARKS.sub("", text).translate(_ARABIC_DIGITS)
    text = re.sub("[إأآٱ]", "ا", text).replace("ى", "ي").replace("ة", "ه")
    text = re.sub(r"[^\w\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def edit_distance(a, b):
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[-1] + 1, previous[j - 1] + (ca != cb)))
        previous = current
    return previous[-1]


def cer(truth, got):
    t, g = normalise(truth), normalise(got)
    return edit_distance(t, g) / max(1, len(t))


def wer(truth, got):
    t, g = normalise(truth).split(), normalise(got).split()
    return edit_distance(t, g) / max(1, len(t))


def percentile(values, q):
    if not values:
        return None
    ordered = sorted(values)
    k = (len(ordered) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


def score(entries, outputs):
    """entries: manifest rows. outputs: file -> {"text", "ms", ...} (missing = not run)."""
    rows, by_category = [], {}
    for entry in entries:
        out = outputs.get(entry["file"])
        if out is None:
            continue
        truth, got = entry.get("text", ""), out.get("text") or ""
        row = {"file": entry["file"], "category": entry.get("category", "uncategorised"),
               "language": entry.get("language"), "truth": truth, "got": got, "ms": out.get("ms"),
               "error": out.get("error")}
        if truth:
            row.update(cer=round(cer(truth, got), 4), wer=round(wer(truth, got), 4),
                       exact=normalise(truth) == normalise(got), detected=bool(normalise(got)))
        else:
            row.update(false_positive=bool(normalise(got)))
        rows.append(row)
        by_category.setdefault(row["category"], []).append(row)
    return rows, {name: summarise(items) for name, items in sorted(by_category.items())} | {"ALL": summarise(rows)}


def summarise(rows):
    texted = [r for r in rows if r["truth"]]
    empty = [r for r in rows if not r["truth"]]
    times = [r["ms"] for r in rows if isinstance(r.get("ms"), (int, float))]
    mean = lambda xs: round(statistics.fmean(xs), 4) if xs else PENDING   # noqa: E731
    return {
        "images": len(rows),
        "cer": mean([r["cer"] for r in texted]),
        "wer": mean([r["wer"] for r in texted]),
        "exact_match": mean([1.0 if r["exact"] else 0.0 for r in texted]),
        "detection_rate": mean([1.0 if r["detected"] else 0.0 for r in texted]),
        "no_text_false_positive_rate": mean([1.0 if r["false_positive"] else 0.0 for r in empty]),
        "latency_median_ms": round(statistics.median(times), 1) if times else PENDING,
        "latency_p95_ms": round(percentile(times, 0.95), 1) if times else PENDING,
        "errors": sum(1 for r in rows if r.get("error")),
    }


# ── Providers ────────────────────────────────────────────────────────────────

def run_pi_easyocr(corpus, entries):
    import cv2
    import psutil
    from basira.perception.ocr_reader import OcrReader
    process = psutil.Process()
    rss_before = process.memory_info().rss / 2**20
    reader = OcrReader()
    started = time.perf_counter()
    reader._load()
    init_ms = (time.perf_counter() - started) * 1000
    outputs, cpu = {}, []
    process.cpu_percent(None)
    for entry in entries:
        image = cv2.imread(str(corpus / entry["file"]))
        if image is None:
            outputs[entry["file"]] = {"text": "", "ms": None, "error": "unreadable image"}
            continue
        started = time.perf_counter()
        lines = reader.read(image)
        ms = (time.perf_counter() - started) * 1000
        cpu.append(process.cpu_percent(None))
        outputs[entry["file"]] = {"text": " ".join(l.text for l in lines), "ms": round(ms, 1)}
    meta = {"model_init_ms": round(init_ms, 1), "rss_before_mb": round(rss_before, 1),
            "rss_after_mb": round(process.memory_info().rss / 2**20, 1),
            "cpu_percent_median": round(statistics.median(cpu), 1) if cpu else PENDING,
            "note": "warm inference = per-image ms after the single cold load"}
    return outputs, meta


def run_results_file(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    meta = {k: v for k, v in data.items() if k != "results"}
    return data["results"], meta


def run_live(base, entries):
    import requests
    token = os.environ.get("BASIRA_API_TOKEN")
    if not token:
        raise SystemExit("Set BASIRA_API_TOKEN (the glasses' API token) for live mode.")
    http = requests.Session()
    http.headers["Authorization"] = f"Bearer {token}"
    caps = http.get(f"{base}/ocr/capabilities", timeout=5).json()
    if caps.get("mode") != "mobile" or not caps.get("worker_online"):
        raise SystemExit(f"The glasses are not ready for phone reading: {caps}")
    outputs, timings = {}, []
    for entry in entries:
        input(f"Hold {entry['file']} ({entry.get('category')}) in front of the glasses, then press Enter...")
        started = time.perf_counter()
        reply = http.post(f"{base}/ocr/request", json={"language": entry.get("language") or None}, timeout=10).json()
        if not reply.get("accepted"):
            outputs[entry["file"]] = {"text": "", "ms": None, "error": str(reply.get("result"))}
            continue
        job_id = reply["job"]["id"]
        while True:
            job = http.get(f"{base}/ocr/jobs/{job_id}", timeout=5).json()
            if job["state"] in ("completed", "no_text", "failed", "cancelled", "expired"):
                break
            time.sleep(0.2)
        wall = (time.perf_counter() - started) * 1000
        outputs[entry["file"]] = {"text": job.get("text") or "", "ms": round(wall, 1),
                                  "error": job.get("error_code"), "timings_ms": job.get("timings_ms")}
        timings.append(job.get("timings_ms") or {})
        time.sleep(2)
    def med(key):
        values = [t[key] for t in timings if isinstance(t.get(key), (int, float))]
        return round(statistics.median(values), 1) if values else PENDING
    meta = {"glasses": base, "capture_ms_median": med("capture"), "queue_ms_median": med("queue"),
            "phone_processing_ms_median": med("processing"), "phone_total_ms_median": med("phone_total"),
            "job_total_ms_median": med("total"),
            "time_until_speech_begins": PENDING + " (needs an audio probe; not measurable from the API)",
            "note": "ms per image = wall time from the request to the finished job, seen from this PC"}
    return outputs, meta


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--corpus", required=True)
    ap.add_argument("--provider", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)

    corpus = Path(args.corpus)
    entries = json.loads((corpus / "manifest.json").read_text(encoding="utf-8"))
    if args.provider == "pi_easyocr":
        outputs, meta = run_pi_easyocr(corpus, entries)
    elif args.provider.startswith("results:"):
        outputs, meta = run_results_file(args.provider.split(":", 1)[1])
    elif args.provider.startswith("live:"):
        outputs, meta = run_live(args.provider.split(":", 1)[1].rstrip("/"), entries)
    else:
        raise SystemExit(f"unknown provider {args.provider!r}")

    rows, summary = score(entries, outputs)
    from basira.utils.performance_monitor import collect_environment
    report = {"provider": args.provider, "meta": meta, "environment": collect_environment(),
              "summary": summary, "rows": rows,
              "not_measured_here": ["object-detection interruptions and hazard-alert latency during OCR: "
                                    "see /diagnostics ocr.still_capture_pauses_ms on the Pi",
                                    "phone CPU/memory: use Android Studio profiler / Xcode Instruments"]}
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "ocr_benchmark.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["| category | images | CER | WER | exact | detected | no-text FP | median ms | p95 ms |",
             "|---|---|---|---|---|---|---|---|---|"]
    for name, s in summary.items():
        lines.append(f"| {name} | {s['images']} | {s['cer']} | {s['wer']} | {s['exact_match']} | "
                     f"{s['detection_rate']} | {s['no_text_false_positive_rate']} | {s['latency_median_ms']} | "
                     f"{s['latency_p95_ms']} |")
    (out / "ocr_benchmark.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print(json.dumps(meta, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
