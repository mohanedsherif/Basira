"""
End-to-end BASIRA pipeline benchmark: camera -> detector -> alerts.

Runs the real camera adapter and DetectorThread (with the configured model, the
alert logic and cooldowns), but speech goes to a recording stub so the run is
silent and countable. Measures application FPS, end-to-end latency (frame decoded
-> detections ready), dropped / stale frames, reconnects and spoken alerts.

Without --url a local fake camera serves --images (labelled "synthetic stream").

    python scripts/benchmarks/benchmark_stream.py --model models/exported/yolo11n/yolo11n_224_ncnn_model \
        --threads 4 --minutes 30 --url http://<esp32>:81/stream --out benchmarks/results/pi5_stream
    python scripts/benchmarks/benchmark_stream.py --minutes 1 --fps 15 --drop-every 200      # desktop smoke test
    python scripts/benchmarks/benchmark_stream.py --camera --minutes 30 --out ...            # configured camera (CSI on the Pi)
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import threading
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts" / "benchmarks"))


class RecordingVoice:
    """Stands in for VoiceEngine: same say() signature, records instead of speaking."""

    def __init__(self):
        self._running, self._muted = True, False
        self.lock = threading.Lock()
        self.calls = []

    def say(self, en_text, ar_text=None, priority="medium", on_done=None, valid=None, on_start=None, preempt=False):
        with self.lock:
            self.calls.append((time.monotonic(), priority, en_text, ar_text))

    def toggle_mute(self):
        self._muted = not self._muted

    def start(self):
        pass

    def stop(self):
        self._running = False


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default=None, help="defaults to BASIRA_MODEL_PATH / Config")
    ap.add_argument("--threads", type=int, default=None)
    ap.add_argument("--interval", type=float, default=None, help="BASIRA_INFERENCE_INTERVAL override (s)")
    ap.add_argument("--url", help="real camera stream; omit to use the local fake camera")
    ap.add_argument("--camera", action="store_true", help="use the configured camera adapter")
    ap.add_argument("--images", default="datasets/coco128/images/train2017")
    ap.add_argument("--fps", type=float, default=15)
    ap.add_argument("--drop-every", type=int, default=0, help="fake camera drops connection every N frames")
    ap.add_argument("--minutes", type=float, default=1.0)
    ap.add_argument("--sample-every", type=float, default=10.0)
    ap.add_argument("--out", default="benchmarks/results/stream_latest")
    args = ap.parse_args()

    from basira.config import Config
    if args.model:
        Config.MODEL_PATH = args.model
    if args.threads is not None:
        Config.INFERENCE_THREADS = args.threads
    if args.interval is not None:
        Config.INFERENCE_INTERVAL = args.interval
    Config.AUTO_CONFIGURE_CAMERA = bool(args.url)

    from basira.perception.detector import DetectorThread
    from basira.camera.streamer import StreamerThread
    from basira.utils.performance_monitor import collect_environment

    cam = None
    if args.camera:
        url, source = None, f"{Config.CAMERA_BACKEND} camera"
    elif args.url:
        url, source = args.url, "camera"
    else:
        from fake_mjpeg_server import FakeCamera
        paths = sorted(p for p in Path(args.images).rglob("*") if p.suffix.lower() in (".jpg", ".png"))
        cam = FakeCamera.from_images(paths, fps=args.fps, drop_every=args.drop_every)
        url, source = cam.start(), "synthetic stream (fake MJPEG server)"

    env = collect_environment()
    voice = RecordingVoice()
    if args.camera:
        from basira.camera.sources import create_camera
        stream = create_camera()
    else:
        stream = StreamerThread(url)
    detector = DetectorThread(stream, voice)
    stream.start()
    t_start = time.monotonic()
    detector.start()
    startup_s = time.monotonic() - t_start

    rows = []
    end = time.monotonic() + args.minutes * 60
    try:
        while time.monotonic() < end:
            time.sleep(min(args.sample_every, max(0.0, end - time.monotonic())))
            s = detector.status()
            s["elapsed_s"] = round(time.monotonic() - t_start, 1)
            s["alerts_total"] = len(voice.calls)
            rows.append(s)
            print(f"[{s['elapsed_s']:>6}s] infer {s['inference_fps']:.1f} FPS  capture {s['capture_fps']:.1f}  "
                  f"e2e p95 {s['e2e_p95_ms']:.0f} ms  stale {s['stale_results']}  "
                  f"cpu proc {s['cpu_process_percent']}% dev {s['cpu_system_percent']}%  "
                  f"capture failures {s['capture_failures']}  "
                  f"temp {s['temperature_c']}  camera {s['camera']}", flush=True)
    finally:
        detector.stop()
        stream.stop()
        if cam:
            cam.stop()

    final = detector.status()
    alerts = Counter(p for _, p, _, _ in voice.calls)
    summary = {
        "host": env["host_label"], "is_raspberry_pi": env["is_raspberry_pi"], "source": source,
        "model": final["model"], "backend": final["backend"], "input_size": final["input_size"],
        "threads": Config.INFERENCE_THREADS, "inference_interval_s": Config.INFERENCE_INTERVAL,
        "minutes": args.minutes, "startup_s": round(startup_s, 2),
        "fake_camera_fps": args.fps if cam else None,
        "reconnects": (cam.connections - 1) if cam else None,
        "final_status": final, "alerts_by_priority": dict(alerts),
        "alert_examples": [c[2] for c in voice.calls[:10]],
    }
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "stream_summary.json").write_text(json.dumps(summary, indent=2, default=str))
    (out / "environment.json").write_text(json.dumps(env, indent=2, default=str))
    if rows:
        keys = sorted({k for r in rows for k in r if not isinstance(r[k], dict)})
        with open(out / "stream_timeseries.csv", "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=keys, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
    print(json.dumps({k: v for k, v in summary.items() if k != "final_status"}, indent=2, default=str))
    print(f"inference FPS {final['inference_fps']:.1f} | e2e median {final['e2e_median_ms']:.0f} ms "
          f"p95 {final['e2e_p95_ms']:.0f} ms | skipped by design {final['frames_skipped']} "
          f"({final['frames_skipped_percent']}%) | stale {final['stale_results']} | "
          f"capture failures {final['capture_failures']} reconnects {final['camera_reconnects']} "
          f"stalls {final['camera_stalls']} | inference failures {final['failures']}")
    print(f"CPU: process {final['cpu_process_percent']}% of one core "
          f"({final['cpu_process_normalized_percent']}% of {final['cpu_count_logical']} cores), "
          f"device {final['cpu_system_percent']}%")


if __name__ == "__main__":
    os.chdir(ROOT)
    main()
