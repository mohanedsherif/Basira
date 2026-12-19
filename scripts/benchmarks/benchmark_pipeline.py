"""
Whole detector pipeline per frame, with the real models: preprocessing, COCO inference, duplicate
merge, tracking, alert decisions and (optionally) the EXPERIMENTAL hazard specialist. This is
what decides whether the live loop keeps its interval, which model-only benchmarks cannot show.

Measured per configuration:
  frame_ms          DetectorThread._process_frame wall time (p50 / p95 / max)
  hazard_ms         the specialist's share on frames where it ran
  frame_to_alert_ms frame timestamp -> the alert handed to the voice queue (decision latency).
                    Speech after that is measured by benchmark_voice.py; the Bluetooth speaker's
                    own delay needs an external microphone and is NOT measured here.
  cpu / rss / temperature / throttling while it ran

Gates (docs/detection_audit.md §8, candidate limits, not proof of safety): median <= 100 ms and
p95 <= 130 ms, so the 0.132 s detector interval holds.

    python scripts/benchmarks/benchmark_pipeline.py --images ~/basira/eval/coco/images/val2017 \
        --config 11n=models/exported/yolo11n/yolo11n_416_ncnn_model \
        --config 11s=models/exported/yolo11s/yolo11s_416_ncnn_model \
        --config 11n+hazard=models/exported/yolo11n/yolo11n_416_ncnn_model,models/exported/hazard/hazard_yolo11n_416_ncnn_model \
        --threads 3 --frames 600 --out benchmarks/results/pi5_pipeline
"""

from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

GATES = {"median_ms": 100.0, "p95_ms": 130.0}
IMAGE_EXT = (".jpg", ".jpeg", ".png")


def pct(values, q):
    if not values:
        return None
    s = sorted(values)
    return round(s[min(len(s) - 1, max(0, round(q * (len(s) - 1))))], 1)


class TimingVoice:
    muted = _muted = False
    _running = True

    def __init__(self):
        self.calls = []

    def say(self, en, ar=None, priority="medium", on_done=None, valid=None, on_start=None, preempt=False):
        self.calls.append((time.monotonic(), en, priority))

    def status(self):
        return {}


class NoCamera:
    connected = True
    last_error = None


def list_images(spec, limit):
    p = Path(spec).expanduser()
    if p.is_file() and p.suffix == ".txt":
        files = [Path(line.strip()) for line in p.read_text().splitlines() if line.strip()]
    else:
        files = sorted(f for f in p.rglob("*") if f.suffix.lower() in IMAGE_EXT)
    return files[:limit] if limit else files


def run_config(name, models, args, images):
    from basira.config import Config
    from basira.perception.detector import DetectorThread
    from basira.utils import performance_monitor as pm

    coco, hazard = (models.split(",") + [None])[:2]
    Config.MODEL_PATH, Config.INPUT_SIZE, Config.INFERENCE_THREADS = coco, args.imgsz, args.threads
    Config.HAZARD_MODEL_PATH = hazard or ""
    Config.HAZARD_EVERY = args.hazard_every
    Config.MAX_FRAME_AGE = 1e9          # measuring cost, not freshness
    Config.COLOR_DETECTION = False
    voice = TimingVoice()
    d = DetectorThread(NoCamera(), voice)
    rss0 = pm.process_rss_mb()
    info = d._models.load(coco, "auto", None)
    d._running = True
    d._active_objects, d._spoken_objects = d._select_active_objects()
    d._class_filter = d._select_class_filter()
    d._load_hazard_specialist()
    if hazard and d._hazard is None:
        return {"config": name, "error": f"hazard model failed to load: {d._hazard_load_error}"}

    frames = []
    for path in images:
        img = cv2.imread(str(path))
        if img is not None:
            frames.append(cv2.resize(img, (640, 480)))      # the Pi's live capture size
    for i in range(min(args.warmup, len(frames))):
        d._process_frame(frames[i], -i - 1, time.monotonic())

    psutil = None
    try:
        import psutil as _psutil
        psutil = _psutil
        proc = psutil.Process()
        proc.cpu_percent(None)
        psutil.cpu_percent(None)
    except ImportError:
        pass
    frame_ms, hazard_ms, to_alert, temps, throttled = [], [], [], [], set()
    t_start = time.monotonic()
    for i in range(args.frames):
        frame = frames[i % len(frames)]
        before = len(voice.calls)
        ts = time.monotonic()
        d._process_frame(frame, i, ts)
        frame_ms.append((time.monotonic() - ts) * 1000)
        info_f = d.last_frame_info or {}
        if info_f.get("hazard_ran") and info_f.get("hazard_ms") is not None:
            hazard_ms.append(info_f["hazard_ms"])
        to_alert += [(t - ts) * 1000 for t, _, _ in voice.calls[before:]]
        if i % 50 == 0:
            temps.append(pm.read_cpu_temperature())
            flags = pm.read_throttled()
            if flags and flags.get("raw"):
                throttled.add(flags["raw"])
        if args.pace:
            time.sleep(max(0.0, args.pace - (time.monotonic() - ts)))
    elapsed = time.monotonic() - t_start
    temps = [t for t in temps if t is not None]
    med, p95 = pct(frame_ms, 0.5), pct(frame_ms, 0.95)
    return {
        "config": name, "coco_model": coco, "hazard_model": hazard, "hazard_every": args.hazard_every if hazard else None,
        "input_size": info.input_size, "format": info.format, "threads": args.threads, "frames": len(frame_ms),
        "frame_ms": {"median": med, "p95": p95, "max": pct(frame_ms, 1.0), "mean": round(statistics.mean(frame_ms), 1)},
        "hazard_ms": {"median": pct(hazard_ms, 0.5), "p95": pct(hazard_ms, 0.95), "runs": len(hazard_ms)} if hazard else None,
        "frame_to_alert_ms": {"median": pct(to_alert, 0.5), "p95": pct(to_alert, 0.95), "alerts": len(to_alert)},
        "throughput_fps": round(len(frame_ms) / elapsed, 2),
        "cpu_process_percent": round(proc.cpu_percent(None), 1) if psutil else None,
        "cpu_system_percent": round(psutil.cpu_percent(None), 1) if psutil else None,
        "rss_mb": {"before_load": rss0, "end": pm.process_rss_mb(), "peak": pm.process_peak_rss_mb()},
        "temperature_c": {"start": temps[0], "max": max(temps), "end": temps[-1]} if temps else None,
        "throttled_flags_seen": sorted(throttled) or None,
        "gates": {"median_le_100ms": med is not None and med <= GATES["median_ms"],
                  "p95_le_130ms": p95 is not None and p95 <= GATES["p95_ms"]},
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", action="append", required=True, help="name=coco_model[,hazard_model]")
    ap.add_argument("--images", required=True)
    ap.add_argument("--imgsz", type=int, default=416)
    ap.add_argument("--threads", type=int, default=3)
    ap.add_argument("--hazard-every", type=int, default=2)
    ap.add_argument("--frames", type=int, default=600)
    ap.add_argument("--warmup", type=int, default=20)
    ap.add_argument("--max-images", type=int, default=300)
    ap.add_argument("--pace", type=float, default=0.0, help="seconds per frame (0.132 = live rate; 0 = flat out)")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--isolate", action="store_true", default=True,
                    help="run every configuration in its own process (default)")
    ap.add_argument("--_one", default=None, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    images = list_images(args.images, args.max_images)
    if not images:
        sys.exit(f"no images under {args.images}")

    if args._one:                                       # child: one configuration, JSON on stdout
        name, models = args._one.split("=", 1)
        print("RESULT " + json.dumps(run_config(name, models, args, images)))
        return

    from basira.utils.performance_monitor import collect_environment
    results = []
    for spec in args.config:
        cmd = [sys.executable, __file__, "--_one", spec, "--images", args.images, "--imgsz", str(args.imgsz),
               "--threads", str(args.threads), "--hazard-every", str(args.hazard_every), "--frames", str(args.frames),
               "--warmup", str(args.warmup), "--max-images", str(args.max_images), "--pace", str(args.pace),
               "--out", str(args.out), "--config", spec]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        line = next((l for l in proc.stdout.splitlines() if l.startswith("RESULT ")), None)
        result = json.loads(line[7:]) if line else {"config": spec, "error": proc.stderr[-2000:]}
        results.append(result)
        fm = result.get("frame_ms", {})
        print(f"{spec.split('=')[0]}: frame median {fm.get('median')} ms p95 {fm.get('p95')} ms "
              f"{result.get('gates')} {result.get('error', '')}", flush=True)
    report = {"created": time.strftime("%Y-%m-%d %H:%M"), "environment": collect_environment(),
              "gates": GATES, "results": results}
    (args.out / "pipeline_benchmark.json").write_text(json.dumps(report, indent=2, default=str))
    rows = ["| Config | Frame median | Frame p95 | Hazard model median | Frame→alert median | FPS capacity | Peak RSS | Max temp | Gates |",
            "|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        if "error" in r:
            rows.append(f"| {r['config']} | ERROR: {r['error'][:80]} |||||||| ")
            continue
        g = r["gates"]
        rows.append(f"| {r['config']} | {r['frame_ms']['median']} ms | {r['frame_ms']['p95']} ms | "
                    f"{(r['hazard_ms'] or {}).get('median', '—')} | {r['frame_to_alert_ms']['median']} | "
                    f"{r['throughput_fps']} | {r['rss_mb']['peak']} MB | {(r['temperature_c'] or {}).get('max', '—')} | "
                    f"{'met' if g['median_le_100ms'] and g['p95_le_130ms'] else 'NOT met'} |")
    env = report["environment"]
    machine = f"{env.get('host_label')} ({env.get('raspberry_pi_model') or 'not a Raspberry Pi'})"
    (args.out / "pipeline_benchmark.md").write_text(
        f"# Detector pipeline benchmark ({report['created']})\n\nMachine: {machine}\n\n" + "\n".join(rows) + "\n",
        encoding="utf-8")


if __name__ == "__main__":
    main()
