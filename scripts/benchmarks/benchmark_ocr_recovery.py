"""
benchmark_ocr_recovery.py — What a cloud text reading costs live detection, and how fast it recovers.

Runs against a BASIRA that is already running (on the Pi: the systemd service), through the API the
phone uses. Nothing here opens the camera, changes a setting or stores a picture.

It stands in for the phone: it asks for a reading, downloads the photographs like the app does and
then, instead of sending them to the cloud, waits --cloud-delay seconds and answers itself. NOTHING is
sent to Railway or OpenAI and no reading is charged. The glasses speak a short test sentence or the
failure message. Close the BASIRA app first: the script refuses to start while a real phone is
connected, because that phone could take the job and send it to the paid service.

How each reading ends (--endings, repeated in this order):
    completed   the phone delivers a text
    failed      the cloud refused the upload (cloud_unavailable)
    offline     the phone lost its internet connection (no_internet)
    cancel      the user cancels while the cloud is working
    abandon     the phone vanishes after claiming; the glasses must give up by themselves. It takes
                as long as BASIRA_OCR_CLAIM_SECONDS or BASIRA_OCR_JOB_TIMEOUT, so it is not in the default

Measured from GET /diagnostics, --rate times a second:
    phases          before (--baseline s), capture (request until the photographs are on the phone),
                    cloud (waiting for the answer), after (--baseline s)
    detection FPS   processed frames delta / elapsed time
    camera FPS      camera frame ids delta / elapsed time (frames skipped on purpose included)
    frame age       age of the last processed frame, median / 95 % / maximum
    CPU, RAM, temperature, inference time
Per reading, from the glasses' own clocks: pause_ms (camera in the still mode), recovery_ms (until
the next live frame), longest gap between processed frames and, from here, gap_seen_s: how long
the last processed frame id did not change (resolution 1 / --rate).

    BASIRA_API_TOKEN=... python scripts/benchmarks/benchmark_ocr_recovery.py \
        --base http://127.0.0.1:8765 --out /tmp/ocr_recovery.json
"""

import argparse
import json
import os
import sys
import threading
import time

import requests

WORKER = "benchmark-ocr-recovery"
PROVIDERS = [{"id": "cloud_openai", "languages": ["en", "ar"], "offline": False, "available": True}]
ENDINGS = ("completed", "failed", "offline", "cancel", "abandon")


class BenchmarkError(RuntimeError):
    pass


def session_for(token):
    s = requests.Session()
    s.headers["Authorization"] = f"Bearer {token}"
    return s


def percentile(values, share):
    values = sorted(v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool))
    return round(values[min(len(values) - 1, int(round(share * (len(values) - 1))))], 2) if values else None


class Sampler(threading.Thread):
    def __init__(self, base, token, rate):
        super().__init__(daemon=True)
        self.base, self.http, self.period = base, session_for(token), 1.0 / rate
        self.samples, self.errors, self.phase = [], [], None
        self._stop_flag = threading.Event()

    def run(self):
        while not self._stop_flag.is_set():
            started = time.monotonic()
            phase = self.phase
            try:
                d = self.http.get(f"{self.base}/diagnostics", timeout=5).json()
                frame, perf = d.get("frame") or {}, d.get("performance") or {}
                if phase and phase == self.phase:       # answers across a phase change belong to neither
                    self.samples.append({
                        "phase": phase, "t": time.monotonic(), "frame_id": frame.get("frame_id"),
                        "age_s": frame.get("age_s"), "inference_ms": frame.get("inference_ms"),
                        "processed": perf.get("frames_processed"),
                        "cpu": perf.get("cpu_system_percent"),
                        "cpu_process": perf.get("cpu_process_normalized_percent"), "rss": perf.get("rss_mb"),
                        "temperature": perf.get("temperature_c"),
                        "camera": (d.get("camera_state") or {}).get("state")})
            except (requests.RequestException, ValueError) as e:
                self.errors.append(f"{phase}: {type(e).__name__}")
            self._stop_flag.wait(max(0.0, self.period - (time.monotonic() - started)))

    def close(self):
        self._stop_flag.set()
        self.join(6)


def runs(samples):
    """Consecutive samples of the same phase, so a rate is never measured across another phase."""
    out = []
    for s in samples:
        if out and out[-1][-1]["phase"] == s["phase"]:
            out[-1].append(s)
        else:
            out.append([s])
    return out


def summarise(samples, phase):
    chosen = [r for r in runs(samples) if r[0]["phase"] == phase]
    flat = [s for r in chosen for s in r]
    seconds = processed = camera = 0.0
    for r in chosen:
        ok = [s for s in r if s["processed"] is not None and s["frame_id"] is not None]
        if len(ok) >= 2:
            seconds += ok[-1]["t"] - ok[0]["t"]
            processed += ok[-1]["processed"] - ok[0]["processed"]
            camera += ok[-1]["frame_id"] - ok[0]["frame_id"]
    states = {}
    for s in flat:
        states[s["camera"]] = states.get(s["camera"], 0) + 1
    return {
        "samples": len(flat), "seconds": round(seconds, 1),
        "detection_fps": round(processed / seconds, 2) if seconds else None,
        "camera_fps": round(camera / seconds, 1) if seconds else None,
        "frame_age_s": {"median": percentile([s["age_s"] for s in flat], 0.5),
                        "p95": percentile([s["age_s"] for s in flat], 0.95),
                        "max": percentile([s["age_s"] for s in flat], 1.0)},
        "inference_ms_median": percentile([s["inference_ms"] for s in flat], 0.5),
        "cpu_system_percent_median": percentile([s["cpu"] for s in flat], 0.5),
        "cpu_basira_percent_median": percentile([s["cpu_process"] for s in flat], 0.5),
        "ram_mb_median": percentile([s["rss"] for s in flat], 0.5),
        "ram_mb_max": percentile([s["rss"] for s in flat], 1.0),
        "temperature_c_max": percentile([s["temperature"] for s in flat], 1.0),
        "camera_states": states,
    }


def longest_freeze(samples):
    """Longest time the last processed frame stayed the same, as seen from outside."""
    longest, since, last = 0.0, None, object()
    for s in samples:
        if s["frame_id"] != last:
            last, since = s["frame_id"], s["t"]
        longest = max(longest, s["t"] - since)
    return round(longest, 2)


class FakePhone:
    def __init__(self, base, token):
        self.base, self.http = base, session_for(token)

    def call(self, method, path, body=None, **kw):
        r = self.http.request(method, f"{self.base}{path}", json=body, timeout=30, **kw)
        if r.status_code != 200:
            raise BenchmarkError(f"{method} {path}: HTTP {r.status_code} {r.text[:120]}")
        return r

    def poll(self, wait_s=0):
        return self.call("POST", "/ocr/worker/poll",
                         {"worker_id": WORKER, "providers": PROVIDERS, "wait_s": wait_s}).json()

    def refuse_if_a_real_phone_is_connected(self):
        caps = self.call("GET", "/ocr/capabilities").json()
        if caps["mode"] != "mobile_cloud":
            raise BenchmarkError(f"the glasses read with {caps['mode']!r}, not through a phone")
        others = [w for w in caps["workers"] if w["online"] and w["id"] != WORKER]
        if others:
            raise BenchmarkError("a phone with the BASIRA app open is connected; close the app and wait 30 s, "
                                 "or it may send the photographs to the paid service")

    def reading(self, ending, cloud_delay, set_phase):
        self.refuse_if_a_real_phone_is_connected()
        self.poll()
        before = self.call("GET", "/diagnostics").json()["ocr"]
        set_phase("capture")
        started = time.monotonic()
        reply = self.call("POST", "/ocr/request", {"english": True}).json()
        if not reply["accepted"]:
            raise BenchmarkError(f"reading refused: {reply.get('result')}")
        job_id = reply["job"]["id"]
        jobs = []
        while not jobs and time.monotonic() - started < 20:
            jobs = [j for j in self.poll(2)["jobs"] if j["id"] == job_id]
            if not jobs and self.call("GET", f"/ocr/jobs/{job_id}").json()["state"] in ("failed", "expired"):
                break
        size = 0
        if jobs:
            token = self.call("POST", f"/ocr/jobs/{job_id}/claim", {"worker_id": WORKER}).json()["claim_token"]
            for image in jobs[0]["images"]:
                size += len(self.call("GET", f"/ocr/jobs/{job_id}/images/{image['index']}",
                                      headers={"X-Basira-Claim": token}).content)     # counted, never stored
            photos_s = time.monotonic() - started
            set_phase("cloud")
            time.sleep(cloud_delay)
            if ending == "cancel":
                self.call("POST", "/ocr/cancel", {})
            elif ending == "abandon":
                deadline = time.monotonic() + 120
                while self.call("GET", f"/ocr/jobs/{job_id}").json()["state"] in (
                        "pending", "claimed", "processing") and time.monotonic() < deadline:
                    time.sleep(0.5)
            else:
                body = {"claim_token": token, "provider": "cloud_openai", "lines": [], "status": "failed",
                        "error_code": "no_internet" if ending == "offline" else "cloud_unavailable"}
                if ending == "completed":
                    body.update(status="completed", lines=[{"text": "benchmark", "language": "en"}])
                    body.pop("error_code")
                self.call("POST", f"/ocr/jobs/{job_id}/result", body)
        else:
            photos_s = None
        set_phase("after")
        job = self.call("GET", f"/ocr/jobs/{job_id}").json()
        after = self.call("GET", "/diagnostics").json()["ocr"]

        def newest(key):
            old, new = before.get(key) or {"count": 0}, after.get(key)      # older releases lack recovery
            return new["last"] if new and new["count"] > old["count"] else None
        return {"ending": ending, "state": job["state"], "error_code": job["error_code"],
                "photographs": job["image_count"], "photograph_kb": round(size / 1024),
                "photographs_on_phone_s": None if photos_s is None else round(photos_s, 2),
                "pause_ms": newest("still_capture_pauses_ms"), "recovery_ms": newest("live_video_recovery_ms")}


def run(base, token, endings, readings, baseline, cloud_delay, rate, environment, spacing=11.0):
    phone = FakePhone(base, token)
    phone.refuse_if_a_real_phone_is_connected()
    sampler = Sampler(base, token, rate)

    def set_phase(name):
        sampler.phase = name
    per_reading = []
    sampler.start()
    try:
        set_phase("before")
        time.sleep(baseline)
        for n in range(readings):
            first = len(sampler.samples)
            result = phone.reading(endings[n % len(endings)], cloud_delay, set_phase)
            time.sleep(baseline if n == readings - 1 else spacing)
            result["gap_seen_s"] = longest_freeze(sampler.samples[first:])
            per_reading.append(result)
            print(f"  reading {n + 1}: {result}")
        gaps = phone.call("GET", "/diagnostics").json().get("frame_gaps")
    finally:
        sampler.close()
    return {"environment": environment, "base_is_loopback": "127.0.0.1" in base or "localhost" in base,
            "cloud_delay_s": cloud_delay, "sample_errors": sampler.errors[:10],
            "phases": {p: summarise(sampler.samples, p) for p in ("before", "capture", "cloud", "after")},
            "readings": per_reading, "frame_gaps": gaps}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base", default="http://127.0.0.1:8765")
    parser.add_argument("--token", default=os.environ.get("BASIRA_API_TOKEN", ""))
    parser.add_argument("--endings", nargs="+", choices=ENDINGS, default=["completed", "failed", "offline", "cancel"])
    parser.add_argument("--readings", type=int, default=4)
    parser.add_argument("--baseline", type=float, default=20.0, help="seconds measured before and after")
    parser.add_argument("--cloud-delay", type=float, default=8.0, help="pretended answer time of the cloud")
    parser.add_argument("--spacing", type=float, default=11.0,
                        help="seconds between readings (the glasses accept 6 readings a minute)")
    parser.add_argument("--rate", type=float, default=4.0, help="samples per second")
    parser.add_argument("--environment", default="unlabelled", help="what was measured, e.g. 'Pi 5, service'")
    parser.add_argument("--out")
    args = parser.parse_args(argv)
    if not args.token:
        parser.error("set BASIRA_API_TOKEN or pass --token")
    try:
        report = run(args.base.rstrip("/"), args.token, args.endings, args.readings, args.baseline,
                     args.cloud_delay, args.rate, args.environment, args.spacing)
    except (BenchmarkError, requests.RequestException) as e:
        print(f"Not measured: {e}")
        return 2
    text = json.dumps(report, indent=2)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text + "\n")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
