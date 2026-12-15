"""
benchmark_preview.py — What the live camera preview costs the running glasses.

Runs against a BASIRA that is already running (on the Pi: the systemd service, started with
BASIRA_PREVIEW_ENABLED=true), through the same API the phone uses, so nothing here opens the
camera, loads a model or changes a setting.

Phases (each: --warmup seconds not recorded, then --seconds recorded), in this order:
    preview_off, then one phase per --fps value, repeated --repeat times; with --reverse every
    round is followed by the same phases in reverse order (off, 5, 10, 10, 5, off), so a trend
    caused by heat or by the phase order shows up as a difference between the two halves.

Measured per phase, each from its own source:
  detector      detector_fps_measured: frames_processed delta / actual elapsed seconds (exact).
                inference_ms / frame_age_ms sampled: GET /diagnostics once a second, the last
                frame's own timings (phase-specific samples).
                latency_*_ms / e2e_*_ms: the glasses' ROLLING window (last N frames, not only this
                phase), labelled rolling_ in the report.
  system        CPU (system %), process RAM (MB), CPU temperature, throttling: /status samples.
  speech        speech_failed_delta / speech_spoken_delta: counters, exact for the phase.
                speech_start_*: say() until the audio device starts (rolling window of 200 on
                the glasses). This is NOT obstacle-to-audio latency: that needs the physical walk
                test (docs: hardware validation), because it includes the camera, the detector,
                the alert policy and the speaker.
  preview       one HTTP session per poller thread, start-to-start period like the app, ?after= and
                &session= like the app. Rates are divided by the time the preview was NOT paused
                (OCR, stale frame), so an OCR reading does not lower frames/s or bandwidth;
                paused seconds are reported separately. Three byte counts: JPEG (raw image),
                base64 payload (the image field) and HTTP response body (JSON, what the Wi-Fi
                carries before HTTP headers and TCP/IP). Every response is validated.
  OCR           --ocr-read: ONE spoken text reading halfway through each recorded phase; records
                the camera's still-burst pause (still_capture_pauses_ms), the job's end state, and
                whether the preview was paused while it ran.

Where the client runs matters: on the Pi itself (--base http://127.0.0.1:8765) the Wi-Fi is not
used and the report says "loopback": true. For the real bandwidth and latency, run it on a laptop
on the same Wi-Fi as the glasses with --base http://<pi-lan-ip>:8765.

    python scripts/benchmarks/benchmark_preview.py --base http://127.0.0.1:8765 \
        --seconds 60 --warmup 10 --fps 5 10 --reverse --out preview_bench.json
    (token from --token or BASIRA_API_TOKEN)
"""

import argparse
import json
import os
import statistics
import sys
import threading
import time
from urllib.parse import urlsplit

import requests

STATUS_KEYS = ("frames_processed",)
PREVIEW_KEYS = ("enabled", "paused", "session")


class BenchmarkError(RuntimeError):
    pass


def session_for(token):
    """A new HTTP session. Each thread gets its own (requests.Session is not thread-safe)."""
    s = requests.Session()
    s.headers["Authorization"] = f"Bearer {token}"
    return s


def get_json(s, url, timeout=5, required=()):
    r = s.get(url, timeout=timeout)
    if r.status_code != 200:
        raise BenchmarkError(f"GET {url}: HTTP {r.status_code}")
    body = r.json()
    missing = [k for k in required if k not in body]
    if missing:
        raise BenchmarkError(f"GET {url}: missing {missing}")
    return body


def median(values):
    values = [v for v in values if isinstance(v, (int, float))]
    return round(statistics.median(values), 2) if values else None


def p95(values):
    values = sorted(v for v in values if isinstance(v, (int, float)))
    return round(values[int(0.95 * (len(values) - 1))], 2) if values else None


class Sampler(threading.Thread):
    """GET /status and /diagnostics once a second, on its own session."""

    def __init__(self, token, base):
        super().__init__(daemon=True)
        self.s, self.base = session_for(token), base
        self.stop_flag = threading.Event()
        self.status, self.frames, self.errors = [], [], []

    def run(self):
        while not self.stop_flag.is_set():
            t0 = time.monotonic()
            try:
                body = get_json(self.s, f"{self.base}/status", 3, ("detector", "voice"))
                detector = body["detector"]
                missing = [k for k in STATUS_KEYS if k not in detector]
                if missing:
                    raise BenchmarkError(f"/status detector is missing {missing}")
                self.status.append({"t": t0, "detector": detector, "voice": body["voice"]})
                diag = get_json(self.s, f"{self.base}/diagnostics", 3)
                frame = diag.get("frame") or {}
                self.frames.append({"inference_ms": frame.get("inference_ms"),
                                    "frame_age_ms": frame.get("frame_age_ms"),
                                    "frame_id": frame.get("frame_id")})
            except (requests.RequestException, ValueError, BenchmarkError) as e:
                self.errors.append(str(e))
            self.stop_flag.wait(max(0.0, 1.0 - (time.monotonic() - t0)))

    def summary(self):
        ok = self.status
        out = {"status_samples": len(ok), "sampler_errors": len(self.errors),
               "sampler_error_examples": self.errors[:3]}
        if len(ok) >= 2:
            first, last = ok[0], ok[-1]
            span = last["t"] - first["t"]
            frames = last["detector"]["frames_processed"] - first["detector"]["frames_processed"]
            out["detector_fps_measured"] = round(frames / span, 2) if span > 0 else None
            out["speech_failed_delta"] = (last["voice"].get("failed") or 0) - (first["voice"].get("failed") or 0)
            out["speech_spoken_delta"] = (last["voice"].get("spoken") or 0) - (first["voice"].get("spoken") or 0)
        d = [x["detector"] for x in ok]
        for key in ("latency_median_ms", "latency_p95_ms", "e2e_median_ms", "e2e_p95_ms"):
            out[f"rolling_{key}"] = median([x.get(key) for x in d])
        for key in ("cpu_system_percent", "cpu_process_normalized_percent", "temperature_c", "rss_mb"):
            out[key] = median([x.get(key) for x in d])
        out["temperature_max_c"] = max((x.get("temperature_c") for x in d if isinstance(x.get("temperature_c"), (int, float))), default=None)
        out["rss_max_mb"] = max((x.get("rss_mb") for x in d if isinstance(x.get("rss_mb"), (int, float))), default=None)
        out["throttled_any"] = any(bool(x.get("throttled")) for x in d)
        unique = {f["frame_id"]: f for f in self.frames if f.get("frame_id") is not None}.values()
        out["inference_ms_sampled_median"] = median([f["inference_ms"] for f in unique])
        out["inference_ms_sampled_p95"] = p95([f["inference_ms"] for f in unique])
        out["frame_age_ms_sampled_median"] = median([f["frame_age_ms"] for f in unique])
        out["frame_age_ms_sampled_p95"] = p95([f["frame_age_ms"] for f in unique])
        if ok:
            speech = ok[-1]["voice"].get("start_latency_ms") or {}
            out["rolling_speech_start_median_ms"] = speech.get("median_ms")
            out["rolling_speech_start_p95_ms"] = speech.get("p95_ms")
        out["detection_state"] = sorted({str(x.get("detection_state")) for x in d})
        return out


class PreviewPoller(threading.Thread):
    """Polls /preview at `fps` like the app: own session, start-to-start period, never overlapping,
    ?after=<shown frame>&session=<run>. Every response is validated."""

    def __init__(self, token, base, fps):
        super().__init__(daemon=True)
        self.s, self.base, self.period = session_for(token), base, 1.0 / fps
        self.stop_flag = threading.Event()
        self.recording = threading.Event()
        self.reset()

    def reset(self):
        self.latencies_ms, self.jpeg, self.b64, self.body = [], [], [], 0
        self.frames = self.unchanged = self.busy = 0
        self.paused = {}
        self.errors = []
        self.paused_s = 0.0
        self._paused_since = None
        self.started_at = time.monotonic()

    def run(self):
        after = run = None
        while not self.stop_flag.is_set():
            t0 = time.monotonic()
            try:
                params = {} if after is None else {"after": after, "session": run}
                r = self.s.get(f"{self.base}/preview", params=params, timeout=3)
                elapsed_ms = (time.monotonic() - t0) * 1000
                if r.status_code != 200:
                    raise BenchmarkError(f"HTTP {r.status_code}")
                body = r.json()
                missing = [k for k in PREVIEW_KEYS if k not in body]
                if missing:
                    raise BenchmarkError(f"reply is missing {missing}")
                record = self.recording.is_set()
                paused = body["paused"]
                if paused and paused != "busy":
                    if self._paused_since is None:
                        self._paused_since = t0
                elif self._paused_since is not None:
                    if record:
                        self.paused_s += t0 - max(self._paused_since, self.started_at)
                    self._paused_since = None
                if not record:
                    pass
                elif paused == "busy":
                    self.busy += 1
                elif paused:
                    self.paused[paused] = self.paused.get(paused, 0) + 1
                elif body.get("unchanged"):
                    self.unchanged += 1
                else:
                    image = body.get("image")
                    if not image or not isinstance(body.get("bytes"), int):
                        raise BenchmarkError("a frame without image or bytes")
                    self.frames += 1
                    self.jpeg.append(body["bytes"])
                    self.b64.append(len(image))
                if record:
                    self.latencies_ms.append(elapsed_ms)
                    self.body += len(r.content)
                if not paused and body.get("image"):
                    after, run = body.get("frame_id"), body.get("session")
            except (requests.RequestException, ValueError, BenchmarkError) as e:
                if self.recording.is_set():
                    self.errors.append(str(e))
            self.stop_flag.wait(max(0.0, self.period - (time.monotonic() - t0)))

    def summary(self, elapsed):
        if self._paused_since is not None:
            self.paused_s += time.monotonic() - max(self._paused_since, self.started_at)
        live = max(1e-6, elapsed - self.paused_s)
        return {
            "preview_elapsed_s": round(elapsed, 2), "preview_paused_s": round(self.paused_s, 2),
            "preview_frames": self.frames, "preview_frames_per_live_s": round(self.frames / live, 2),
            "unchanged_replies": self.unchanged, "busy_replies": self.busy, "paused_replies": self.paused,
            "preview_errors": len(self.errors), "preview_error_examples": self.errors[:3],
            "jpeg_bytes_per_frame_median": median(self.jpeg),
            "jpeg_kbit_per_live_s": round(sum(self.jpeg) * 8 / 1000 / live, 1),
            "base64_kbit_per_live_s": round(sum(self.b64) * 8 / 1000 / live, 1),
            "http_body_kbit_per_live_s": round(self.body * 8 / 1000 / live, 1),
            "request_ms_median": median(self.latencies_ms), "request_ms_p95": p95(self.latencies_ms),
        }


def ocr_read_once(token, base, timeout=90.0):
    """One reading, on its own session: camera pause of its burst, end state, duration."""
    s = session_for(token)
    pauses = lambda: get_json(s, f"{base}/diagnostics").get("ocr", {}).get("still_capture_pauses_ms", {}) or {}
    before = pauses()
    started = time.monotonic()
    r = s.post(f"{base}/ocr/request", json={"english": True}, timeout=5)
    if r.status_code not in (200, 202):
        return {"ocr_error": f"POST /ocr/request: HTTP {r.status_code}"}
    reply = r.json()
    job = (reply.get("job") or {}).get("id")
    state = None
    while time.monotonic() - started < timeout:
        jobs = get_json(s, f"{base}/ocr/jobs")
        if not jobs.get("active"):
            recent = [j for j in jobs.get("recent", []) if j.get("id") == job]
            state = recent[0].get("state") if recent else None
            break
        time.sleep(0.5)
    after = pauses()
    new_pause = (after.get("count") or 0) > (before.get("count") or 0)
    return {"ocr_accepted": reply.get("accepted"), "ocr_job_state": state or "still active",
            "ocr_job_s": round(time.monotonic() - started, 1),
            "ocr_camera_pause_ms": after.get("last") if new_pause else None}


def run_phase(args, name, fps):
    poller = PreviewPoller(args.token, args.base, fps) if fps else None
    sampler = Sampler(args.token, args.base)
    if poller:
        poller.start()
    print(f"[{name}] warm-up {args.warmup:g} s ...", flush=True)
    time.sleep(args.warmup)
    before = get_json(session_for(args.token), f"{args.base}/diagnostics").get("preview") or {}
    if poller:
        poller.reset()
        poller.recording.set()
    sampler.start()
    started = time.monotonic()
    result = {}
    reader = None
    if args.ocr_read:
        def read_later():
            time.sleep(args.seconds / 2)
            result.update(ocr_read_once(args.token, args.base))
        reader = threading.Thread(target=read_later, daemon=True)
        reader.start()
    print(f"[{name}] recording {args.seconds:g} s ...", flush=True)
    time.sleep(args.seconds)
    if reader:
        reader.join(120)            # a reading that runs past the phase is waited for, not cut off
    elapsed = time.monotonic() - started
    sampler.stop_flag.set()
    sampler.join(5)
    out = {"phase": name, "fps_requested": fps, "elapsed_s": round(elapsed, 2), **sampler.summary(), **result}
    if poller:
        poller.stop_flag.set()
        poller.join(5)
        after = get_json(session_for(args.token), f"{args.base}/diagnostics").get("preview") or {}
        out.update(poller.summary(elapsed))
        out["encodes_on_glasses"] = (after.get("encodes") or 0) - (before.get("encodes") or 0)
        out["encode_median_ms"] = after.get("encode_median_ms")
        out["paused_for_ocr_on_glasses"] = (after.get("paused_for_ocr") or 0) - (before.get("paused_for_ocr") or 0)
    return out


def check_args(p, args):
    if not 5 <= args.seconds <= 3600:
        p.error("--seconds must be 5..3600")
    if not 0 <= args.warmup <= 300:
        p.error("--warmup must be 0..300")
    if not 0 <= args.settle <= 600:
        p.error("--settle must be 0..600")
    if not 1 <= args.repeat <= 10:
        p.error("--repeat must be 1..10")
    if not args.fps or any(not 1 <= f <= 10 for f in args.fps):
        p.error("--fps values must be 1..10 (the glasses never encode more than 10 per second)")
    parts = urlsplit(args.base)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        p.error("--base must be like http://<host>:8765")
    if not args.token:
        p.error("give --token or set BASIRA_API_TOKEN")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--base", default="http://127.0.0.1:8765")
    p.add_argument("--token", default=os.getenv("BASIRA_API_TOKEN", ""))
    p.add_argument("--seconds", type=float, default=60.0, help="recorded seconds per phase (5..3600)")
    p.add_argument("--warmup", type=float, default=10.0, help="unrecorded seconds before each phase")
    p.add_argument("--fps", type=float, nargs="+", default=[5.0, 10.0], help="preview rates, 1..10")
    p.add_argument("--settle", type=float, default=5.0, help="pause between phases")
    p.add_argument("--repeat", type=int, default=1, help="rounds of all phases (1..10)")
    p.add_argument("--reverse", action="store_true", help="after each round, run the phases in reverse order")
    p.add_argument("--out", default="")
    p.add_argument("--ocr-read", action="store_true", help="one spoken text reading per phase (see above)")
    args = p.parse_args(argv)
    check_args(p, args)

    s = session_for(args.token)
    try:
        get_json(s, f"{args.base}/status", required=("detector",))
        preview_cfg = get_json(s, f"{args.base}/diagnostics").get("preview")
    except (requests.RequestException, ValueError, BenchmarkError) as e:
        sys.exit(f"The glasses did not answer correctly ({e}): wrong address or token?")
    if preview_cfg is None:
        sys.exit("These glasses have no /preview (older BASIRA).")
    if not preview_cfg.get("enabled"):
        sys.exit("The preview is off on the glasses: start them with BASIRA_PREVIEW_ENABLED=true.")

    host = urlsplit(args.base).hostname
    loopback = host in ("127.0.0.1", "localhost", "::1")
    order = [("preview_off", None)] + [(f"preview_{f:g}fps", f) for f in args.fps]
    plan = []
    for round_no in range(args.repeat):
        plan += [(f"r{round_no + 1}_{n}", f) for n, f in order]
        if args.reverse:
            plan += [(f"r{round_no + 1}_rev_{n}", f) for n, f in reversed(order)]
    report = {"base": args.base, "loopback": loopback,
              "client_note": ("client on the glasses themselves: Wi-Fi NOT exercised" if loopback
                              else "client on another machine: includes the network"),
              "seconds_per_phase": args.seconds, "warmup_s": args.warmup, "preview_config": preview_cfg,
              "started_at": time.strftime("%Y-%m-%d %H:%M:%S"), "plan": [n for n, _ in plan], "phases": []}
    for index, (name, fps) in enumerate(plan):
        if index:
            time.sleep(args.settle)
        report["phases"].append(run_phase(args, name, fps))

    keys = ["elapsed_s", "detector_fps_measured", "inference_ms_sampled_median", "inference_ms_sampled_p95",
            "frame_age_ms_sampled_median", "rolling_latency_median_ms", "rolling_latency_p95_ms",
            "rolling_e2e_median_ms", "rolling_e2e_p95_ms", "cpu_system_percent", "rss_mb", "rss_max_mb",
            "temperature_c", "temperature_max_c", "throttled_any", "speech_failed_delta",
            "rolling_speech_start_median_ms", "rolling_speech_start_p95_ms", "ocr_camera_pause_ms",
            "ocr_job_state", "paused_for_ocr_on_glasses", "preview_frames_per_live_s", "preview_paused_s",
            "jpeg_bytes_per_frame_median", "jpeg_kbit_per_live_s", "base64_kbit_per_live_s",
            "http_body_kbit_per_live_s", "request_ms_median", "request_ms_p95", "encodes_on_glasses",
            "encode_median_ms", "busy_replies", "preview_errors", "sampler_errors"]
    print(f"\n{report['client_note']}")
    print("metric".ljust(32) + "".join(ph["phase"][-16:].rjust(18) for ph in report["phases"]))
    for k in keys:
        print(k.ljust(32) + "".join(str(ph.get(k, "-")).rjust(18) for ph in report["phases"]))
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2)
        print(f"\nWritten: {args.out}")
    if any(ph.get("preview_errors") or ph.get("sampler_errors") for ph in report["phases"]):
        print("\nWARNING: some requests failed; see *_error_examples in the JSON.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
