"""
Real Cloud OCR validation: ten readings through the deployed path (glasses capture three photos ->
phone -> HTTPS backend -> OpenAI -> glasses -> Piper), one at a time, each started only after you
press Enter. EVERY READING IS ONE PAID OPENAI CALL. Nothing is sent before you confirm.

Prerequisites (audit_reports/BASIRA_CLOUD_OCR_REAL_TEST.md): backend running with --log-file,
OpenAI project budget set, phone paired with cloud reading configured, glasses in
BASIRA_OCR_PROVIDER=mobile_cloud with BASIRA_OCR_ALLOW_CLOUD=true. For the preview measurement
also BASIRA_PREVIEW_ENABLED=true (the script polls /preview the way the app does).

    set BASIRA_API_TOKEN=<token from ~/basira/.env>      (never written to the results)
    python scripts/evaluation/cloud_ocr_session.py --base http://<pi-ip>:8765 --out ocr_session.jsonl

Per reading it records: job state and error code; recognised text; CER and WER against the test
sheet's reference (benchmarks/ocr_corpus/local_test/manifest.json; same normalisation as
ocr_benchmark.py); the glasses' timings (capture, queue, download = phone fetching the photos,
cloud = phone -> backend -> OpenAI -> phone, model = OpenAI's own time, total); speech start
(press -> first audio, and queued -> audio, from GET /status voice.last_reading_start); preview
pause and recovery; and your judgement of the pronunciation (asked after each reading).
Tokens and cost come from the backend log: run scripts/usage_cost.py on it after reading 1
(stop rule) and at the end.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from ocr_benchmark import cer, wer  # noqa: E402

MANIFEST = ROOT / "benchmarks" / "ocr_corpus" / "local_test" / "manifest.json"
TERMINAL = ("completed", "no_text", "failed", "cancelled", "expired")
MAX_READINGS = 10

# The ten readings: the five kinds you asked for, plus poor light, numbers, unreadable and blank.
PLAN = [
    ("printed_en", "good light"), ("printed_ar", "good light"), ("mixed", "good light"),
    ("handwritten_en", "good light"), ("handwritten_ar", "good light"),
    ("printed_en", "poor light (one dim lamp, no window light)"),
    ("printed_ar", "poor light (one dim lamp, no window light)"),
    ("numbers", "good light"), ("unreadable", "good light"), ("no_text", "good light"),
]


class Api:
    def __init__(self, base, token, http=None):
        import requests
        self.base, self.http = base.rstrip("/"), http or requests.Session()
        self.http.headers["Authorization"] = f"Bearer {token}"

    def get(self, path, timeout=5):
        r = self.http.get(self.base + path, timeout=timeout)
        r.raise_for_status()
        return r.json()

    def post(self, path, body=None, timeout=10):
        r = self.http.post(self.base + path, json=body or {}, timeout=timeout)
        r.raise_for_status()
        return r.json()


class PreviewWatch:
    """Polls /preview like the app (about 2 per second) while a reading runs. Records when the
    preview first answered 'paused for OCR' and when it next served a picture again."""

    def __init__(self, api, interval=0.5, clock=time.time):
        self.api, self.interval, self.clock = api, interval, clock
        self.events = []
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        while not self._stop.is_set():
            try:
                body = self.api.get("/preview", timeout=3)
                self.events.append((self.clock(), body.get("paused"), bool(body.get("enabled", True))))
            except Exception as e:                       # noqa: BLE001 - recorded, not fatal
                self.events.append((self.clock(), f"error:{type(e).__name__}", True))
            self._stop.wait(self.interval)

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def summary(self, job_end):
        if not self.events or not any(enabled for _, _, enabled in self.events):
            return {"measured": False, "reason": "preview off (BASIRA_PREVIEW_ENABLED) or unreachable"}
        paused = [t for t, reason, _ in self.events if reason == "ocr"]
        resumed = [t for t, reason, _ in self.events if reason is None and t >= job_end]
        return {"measured": True, "paused_for_ocr": bool(paused),
                "first_pause_at": paused[0] if paused else None,
                "resumed_after_job_s": round(resumed[0] - job_end, 2) if resumed else None,
                "polls": len(self.events)}


def reference_for(category, manifest):
    for entry in manifest:
        if entry.get("category") == category:
            return entry.get("text", "")
    raise SystemExit(f"no reference text for {category} in {MANIFEST}")


def wait_for_job(api, job_id, timeout_s, clock=time.time, sleep=time.sleep):
    deadline = clock() + timeout_s
    while clock() < deadline:
        job = api.get(f"/ocr/jobs/{job_id}")
        if job.get("state") in TERMINAL:
            return job, clock()
        sleep(0.25)
    return None, clock()


def wait_for_speech(api, pressed_at, timeout_s=20, clock=time.time, sleep=time.sleep):
    deadline = clock() + timeout_s
    while clock() < deadline:
        start = (api.get("/status").get("voice") or {}).get("last_reading_start")
        if start and start.get("queued_at", 0) >= pressed_at:
            return {"press_to_audio_ms": round((start["at"] - pressed_at) * 1000),
                    "queued_to_audio_ms": start.get("latency_ms")}
        sleep(0.2)
    return {"press_to_audio_ms": None, "queued_to_audio_ms": None, "note": "no reading started within 20 s"}


def score(reference, job):
    text = job.get("text") or ""
    if not reference:
        # Blank or unreadable sheet: correct behaviour is to read nothing.
        return {"cer": None, "wer": None, "expected_no_text": True,
                "said_nothing": job.get("state") == "no_text" or not text.strip()}
    return {"cer": round(cer(reference, text), 4), "wer": round(wer(reference, text), 4)}


def run_one(api, index, category, condition, reference, language, ask, out, preview=True,
            job_timeout_s=90, clock=time.time):
    print(f"\n[{index}/{len(PLAN)}] Sheet: {category}  Condition: {condition}")
    print("  Hold the sheet about 30 cm in front of the glasses, flat and still.")
    if ask("  Press Enter to read it (ONE paid OpenAI call), or type s to skip: ").strip().lower() == "s":
        return None
    watch = PreviewWatch(api) if preview else None
    if watch:
        watch.start()
    pressed_at = clock()
    reply = api.post("/ocr/request", {"language": language})
    job = reply.get("job")
    if not reply.get("accepted") or not job:
        if watch:
            watch.stop()
        record = {"index": index, "category": category, "condition": condition, "accepted": False,
                  "result": reply.get("result")}
        out(record)
        print("  The glasses did not start a reading:", reply.get("result"))
        return record
    final, ended_at = wait_for_job(api, job["id"], job_timeout_s)
    speech = wait_for_speech(api, pressed_at) if final and final.get("state") == "completed" else {}
    if watch:
        time.sleep(2.0)                 # let the preview come back
        watch.stop()
    if final is None:
        record = {"index": index, "category": category, "condition": condition, "job_id": job["id"],
                  "state": "timeout_in_script"}
        out(record)
        return record
    record = {
        "index": index, "category": category, "condition": condition, "job_id": final["id"],
        "state": final.get("state"), "error_code": final.get("error_code"),
        "uncertain": final.get("uncertain"), "text": final.get("text"),
        "languages": sorted({l.get("language") for l in final.get("lines") or [] if l.get("language")}),
        "timings_ms": final.get("timings_ms"), "speech": speech,
        "preview": watch.summary(ended_at) if watch else {"measured": False},
        **score(reference, final),
    }
    print(f"  State {record['state']}  CER {record.get('cer')}  WER {record.get('wer')}  "
          f"timings {record['timings_ms']}  speech {speech}")
    if record["state"] == "completed":
        record["pronunciation"] = ask("  Pronunciation: (c)orrect, (p)artly, (w)rong? ").strip().lower()[:1] or None
        record["pronunciation_note"] = ask("  Note (which words, optional): ").strip()[:200] or None
    out(record)
    return record


def main(argv=None, ask=input, api=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--start", type=int, default=1, help="resume at this reading number")
    ap.add_argument("--no-preview", action="store_true")
    args = ap.parse_args(argv)
    if api is None:
        token = os.environ.get("BASIRA_API_TOKEN")
        if not token:
            raise SystemExit("set BASIRA_API_TOKEN first (it is never written to the results)")
        api = Api(args.base, token)
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    caps = api.get("/ocr/capabilities")
    if caps.get("mode") != "mobile_cloud" or not caps.get("allow_cloud"):
        raise SystemExit(f"the glasses are not in cloud reading mode (mode={caps.get('mode')}, "
                         f"allow_cloud={caps.get('allow_cloud')}); see the guide")
    if not caps.get("worker_online"):
        raise SystemExit("no phone is connected as a reader; open the Basira app first")

    def out(record):
        with open(args.out, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

    done = 0
    for index, (category, condition) in enumerate(PLAN, start=1):
        if index < args.start:
            continue
        if done >= MAX_READINGS:
            break
        reference = reference_for(category, manifest)
        language = "ar" if category in ("printed_ar", "handwritten_ar") else None
        record = run_one(api, index, category, condition, reference, language, ask, out,
                         preview=not args.no_preview)
        done += record is not None
        if index == 1 and record is not None:
            print("\n  STOP RULE: run  python cloud\\ocr_backend\\scripts\\usage_cost.py <backend log>  now.")
            if ask("  Did reading 1 cost at most $0.005? Continue (y/N)? ").strip().lower() != "y":
                print("Stopped after reading 1.")
                break
    print(f"\n{done} reading(s) recorded in {args.out}")
    return done


if __name__ == "__main__":
    main()
