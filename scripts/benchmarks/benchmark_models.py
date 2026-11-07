"""
Repeatable BASIRA model benchmark (pure model inference + BASIRA preprocessing).

Every (model, thread count) pair runs in its own Python subprocess so peak RAM,
torch / ONNX Runtime thread pools and runtime caches never leak between runs.
Timings use time.perf_counter() (monotonic). Model loading and warmup are timed
separately and are never mixed into the warm-inference statistics.

Outputs (in --out):
    benchmark_results.csv / .json   one row per (model, threads)
    benchmark_summary.md            human-readable table
    environment.json                hardware, OS and library versions
    detections/<run>.json           per-image detections (prediction consistency)
    soak_<run>.csv                  per-interval time series when --soak-minutes > 0

Examples
    python scripts/benchmarks/benchmark_models.py --models models/yolo11n.pt \
        models/exported/yolo11n/yolo11n_224.onnx models/exported/yolo11n/yolo11n_224_ncnn_model \
        --images datasets/basira/eval/images --threads 1 2 4 --out benchmarks/results/pi5
    # 30-minute sustained run of one model:
    python scripts/benchmarks/benchmark_models.py --models models/exported/yolo11n/yolo11n_224_ncnn_model \
        --threads 4 --soak-minutes 30 --out benchmarks/results/pi5_soak
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

IMAGE_EXT = (".jpg", ".jpeg", ".png", ".bmp")


def list_images(spec, limit=0):
    paths = []
    for s in spec:
        p = Path(s)
        if p.is_dir():
            paths += sorted(q for q in p.rglob("*") if q.suffix.lower() in IMAGE_EXT)
        elif p.suffix == ".txt":
            paths += [Path(line.strip()) for line in p.read_text().splitlines() if line.strip()]
        elif p.is_file():
            paths.append(p)
    return paths[:limit] if limit else paths


def run_tag(model, threads):
    name = Path(model).name.replace(".", "_")
    return f"{name}__t{threads or 'auto'}"


# ── worker (one model, one thread setting) ─────────────────────────────────

class _Sampler(threading.Thread):
    """Samples temperature, throttling, process RSS and CPU once per second."""

    def __init__(self, pm):
        super().__init__(daemon=True)
        self.pm, self.samples, self._stop = pm, [], threading.Event()

    def run(self):
        while not self._stop.wait(1.0):
            self.samples.append({
                "t": time.perf_counter(),
                "temperature_c": self.pm.read_cpu_temperature(),
                "throttled": (self.pm.read_throttled() or {}).get("raw"),
                "rss_mb": self.pm.process_rss_mb(),
            })

    def stop(self):
        self._stop.set()


def worker(args):
    import cv2
    from basira.inference.metrics import latency_summary
    from basira.inference.model_manager import ModelManager, artifact_size_bytes
    from basira.utils import performance_monitor as pm

    psutil = pm.psutil
    proc = psutil.Process() if psutil else None
    result = {"model": args.model, "threads": args.threads, "imgsz_requested": args.imgsz,
              "host": pm.environment_label(), "is_raspberry_pi": pm.is_raspberry_pi(),
              "status": "ok", "failures": 0}
    rss_before = pm.process_rss_mb()

    images = [cv2.imread(str(p)) for p in list_images(args.images, args.max_images)]
    images = [im for im in images if im is not None]
    if not images:
        raise SystemExit("no benchmark images")
    result["images"] = len(images)

    mgr = ModelManager(input_size=args.imgsz, threads=args.threads, warmup_runs=1,
                       device="cpu", logger=lambda *_: None)
    try:
        info = mgr.load(args.model, args.backend)
    except Exception as e:
        result.update(status="load_failed", error=str(e))
        Path(args.result_json).write_text(json.dumps(result, indent=2))
        return
    sz = info.input_size
    result.update(format=info.format, input_size=sz, model_bytes=info.size_bytes,
                  init_ms=info.load_ms, rss_after_load_mb=pm.process_rss_mb(),
                  rss_before_load_mb=rss_before)

    def one(img):
        t0 = time.perf_counter()
        small = cv2.resize(img, (sz, sz))            # identical to detector.py
        t1 = time.perf_counter()
        r = mgr.predict(small, conf=args.conf, max_det=args.max_det)
        t2 = time.perf_counter()
        return r, (t1 - t0) * 1000, (t2 - t0) * 1000

    t0 = time.perf_counter()
    for i in range(args.warmup):
        one(images[i % len(images)])
    result["warmup_ms"] = (time.perf_counter() - t0) * 1000

    # Prediction consistency: detections for every image (one pass, after warmup)
    dets = {}
    for i, img in enumerate(images):
        r, _, _ = one(img)
        dets[str(i)] = [[d.class_id, d.label, round(d.confidence, 5), [round(v, 3) for v in d.bbox_xyxy]]
                        for d in r.detections]
    Path(args.detections_json).write_text(json.dumps(dets))

    sampler = _Sampler(pm)
    sampler.start()
    samples = {"app_pre": [], "pre": [], "inf": [], "post": [], "predict": [], "frame": []}
    per_repeat_fps = []
    cpu_t0 = proc.cpu_times() if proc else None
    wall0 = time.perf_counter()
    if psutil:
        psutil.cpu_percent(None)
    for _rep in range(args.repeats):
        rep0 = time.perf_counter()
        for i in range(args.runs):
            try:
                r, app_pre, frame_ms = one(images[i % len(images)])
            except Exception as e:
                result["failures"] += 1
                result["last_error"] = str(e)
                continue
            samples["app_pre"].append(app_pre)
            samples["pre"].append(r.preprocess_ms)
            samples["inf"].append(r.inference_ms)
            samples["post"].append(r.postprocess_ms)
            samples["predict"].append(r.total_ms)
            samples["frame"].append(frame_ms)
        per_repeat_fps.append(args.runs / (time.perf_counter() - rep0))
    wall = time.perf_counter() - wall0
    if proc:
        c = proc.cpu_times()
        result["cpu_process_percent"] = 100 * ((c.user - cpu_t0.user) + (c.system - cpu_t0.system)) / wall
        result["cpu_system_percent"] = psutil.cpu_percent(None)

    soak_rows = []
    if args.soak_minutes > 0:
        end = time.perf_counter() + args.soak_minutes * 60
        bucket, b0, i = [], time.perf_counter(), 0
        while time.perf_counter() < end:
            try:
                _, _, ms = one(images[i % len(images)])
                bucket.append(ms)
            except Exception as e:
                result["failures"] += 1
                result["last_error"] = str(e)
            i += 1
            if time.perf_counter() - b0 >= args.soak_interval:
                s = latency_summary(bucket)
                soak_rows.append({
                    "elapsed_s": round(time.perf_counter() - wall0, 1), "fps": round(s["fps"], 2),
                    "median_ms": round(s["median_ms"], 2), "p95_ms": round(s["p95_ms"], 2),
                    "temperature_c": pm.read_cpu_temperature(),
                    "throttled": (pm.read_throttled() or {}).get("raw"),
                    "rss_mb": round(pm.process_rss_mb() or 0, 1), "failures": result["failures"],
                })
                bucket, b0 = [], time.perf_counter()
        result["soak_minutes"] = args.soak_minutes
        result["soak_frames"] = i
    sampler.stop()

    frame = latency_summary(samples["frame"])
    result.update({
        "runs": args.runs, "repeats": args.repeats, "warmup": args.warmup,
        "fps_mean": frame["fps"],
        "fps_per_repeat": per_repeat_fps,
        "model_fps_mean": latency_summary(samples["inf"])["fps"],
        "frame_latency": frame,
        "predict_latency": latency_summary(samples["predict"]),
        "app_preprocess": latency_summary(samples["app_pre"]),
        "preprocess": latency_summary(samples["pre"]),
        "inference": latency_summary(samples["inf"]),
        "postprocess": latency_summary(samples["post"]),
        "rss_peak_mb": pm.process_peak_rss_mb(),
        "rss_end_mb": pm.process_rss_mb(),
    })
    temps = [s["temperature_c"] for s in sampler.samples if s["temperature_c"] is not None]
    result["temperature_c"] = {"start": temps[0], "max": max(temps), "end": temps[-1]} if temps else None
    flags = {s["throttled"] for s in sampler.samples if s["throttled"]}
    result["throttled_flags_seen"] = sorted(flags) if flags else None
    rss = [s["rss_mb"] for s in sampler.samples if s["rss_mb"]]
    result["rss_growth_mb"] = (rss[-1] - rss[0]) if len(rss) > 1 else None
    if soak_rows:
        with open(args.soak_csv, "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(soak_rows[0]))
            w.writeheader()
            w.writerows(soak_rows)
    Path(args.result_json).write_text(json.dumps(result, indent=2, default=str))


# ── orchestrator ───────────────────────────────────────────────────────────

def consistency(out, rows, conf_levels=(0.25,)):
    """Compare each run's detections with the PyTorch run at the same input size."""
    from basira.config import Config
    from basira.inference.detection import Detection
    from basira.inference.metrics import ConsistencyStats, compare_detections

    priority = [k for k, v in Config.OBJECTS.items() if v[0] in ("danger", "high")]

    def load(tag):
        raw = json.loads((out / "detections" / f"{tag}.json").read_text())
        return {k: [Detection(c, l, s, tuple(b)) for c, l, s, b in v] for k, v in raw.items()}

    baselines = {r["input_size"]: r for r in rows if r.get("format") == "pytorch" and r["status"] == "ok"}
    for r in rows:
        base = baselines.get(r.get("input_size"))
        if r["status"] != "ok" or base is None:
            continue
        b, c = load(base["tag"]), load(r["tag"])
        for conf in conf_levels:
            total = ConsistencyStats()
            for k in b:
                total.add(compare_detections([d for d in b[k] if d.confidence >= conf],
                                             [d for d in c.get(k, []) if d.confidence >= conf],
                                             priority_labels=priority))
            r[f"consistency@{conf}"] = total.summary()


def fmt(v, d=1):
    return "n/a" if v is None or v != v else f"{v:.{d}f}"


def write_outputs(out, rows, env, args):
    keys = ["tag", "model", "format", "input_size", "threads", "status", "images", "init_ms", "warmup_ms",
            "fps_mean", "model_fps_mean", "frame_median_ms", "frame_p95_ms", "frame_p99_ms",
            "inference_median_ms", "preprocess_median_ms", "postprocess_median_ms", "app_preprocess_median_ms",
            "cpu_process_percent", "rss_after_load_mb", "rss_peak_mb", "model_bytes", "temp_max_c",
            "throttled_flags_seen", "failures", "recall_vs_baseline", "mean_iou", "mean_abs_conf_delta",
            "priority_recall_vs_baseline", "host"]
    flat = []
    for r in rows:
        f = {k: r.get(k) for k in keys}
        for src, dst in (("frame_latency", "frame"), ("inference", "inference"),
                         ("preprocess", "preprocess"), ("postprocess", "postprocess"),
                         ("app_preprocess", "app_preprocess")):
            s = r.get(src) or {}
            f[f"{dst}_median_ms"] = s.get("median_ms")
            if dst == "frame":
                f["frame_p95_ms"], f["frame_p99_ms"] = s.get("p95_ms"), s.get("p99_ms")
        f["temp_max_c"] = (r.get("temperature_c") or {}).get("max")
        cs = r.get("consistency@0.25") or {}
        for k in ("recall_vs_baseline", "mean_iou", "mean_abs_conf_delta", "priority_recall_vs_baseline"):
            f[k] = cs.get(k)
        flat.append(f)
    with open(out / "benchmark_results.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=keys)
        w.writeheader()
        w.writerows(flat)
    (out / "benchmark_results.json").write_text(json.dumps(rows, indent=2, default=str))
    (out / "environment.json").write_text(json.dumps(env, indent=2, default=str))

    pi = env["is_raspberry_pi"]
    lines = [
        f"# BASIRA benchmark — {env['host_label']}",
        "",
        "**These numbers were measured on a Raspberry Pi.**" if pi else
        "**NOT RASPBERRY PI HARDWARE. These are development-machine numbers; do not quote them as Pi FPS.**",
        "",
        f"Images: {args.images} · warmup {args.warmup} · runs {args.runs} × {args.repeats} repeats · "
        f"conf {args.conf} · batch 1 · Python {env['python']} · {env['platform']}",
        "",
        "Frame = BASIRA resize + Ultralytics preprocess + inference + postprocess (what the detector pays per frame). "
        "Model FPS = inference stage only. Consistency columns compare against PyTorch at the same input size "
        "(baseline agreement, not ground-truth accuracy).",
        "",
        "| Model | Runtime | Input | Threads | Frame FPS | Model FPS | Median ms | P95 ms | P99 ms | Init ms | "
        "Peak RSS MB | CPU % | Size MB | Max °C | Recall vs PT | Priority recall | Mean IoU |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for f in flat:
        if f["status"] != "ok":
            lines.append(f"| {Path(f['model']).name} | — | — | {f['threads'] or 'auto'} | {f['status']} |"
                         + " |" * 12)
            continue
        lines.append(
            f"| {Path(f['model']).name} | {f['format']} | {f['input_size']} | {f['threads'] or 'auto'} | "
            f"{fmt(f['fps_mean'])} | {fmt(f['model_fps_mean'])} | {fmt(f['frame_median_ms'])} | "
            f"{fmt(f['frame_p95_ms'])} | {fmt(f['frame_p99_ms'])} | {fmt(f['init_ms'], 0)} | "
            f"{fmt(f['rss_peak_mb'], 0)} | {fmt(f['cpu_process_percent'], 0)} | "
            f"{fmt((f['model_bytes'] or 0) / 2**20)} | {fmt(f['temp_max_c'])} | "
            f"{fmt(f['recall_vs_baseline'], 3)} | {fmt(f['priority_recall_vs_baseline'], 3)} | "
            f"{fmt(f['mean_iou'], 3)} |")
    (out / "benchmark_summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--models", nargs="+", default=["models/yolo11n.pt"])
    ap.add_argument("--backend", default="auto")
    ap.add_argument("--imgsz", type=int, default=224, help="requested size (exported models use their own)")
    ap.add_argument("--threads", type=int, nargs="+", default=[0], help="0 = runtime default")
    ap.add_argument("--images", nargs="+", default=["datasets/coco128_split/eval.txt"],
                    help="image folders, files or .txt lists")
    ap.add_argument("--max-images", type=int, default=0)
    ap.add_argument("--warmup", type=int, default=20)
    ap.add_argument("--runs", type=int, default=200)
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--conf", type=float, default=0.25)
    ap.add_argument("--max-det", type=int, default=100)
    ap.add_argument("--soak-minutes", type=float, default=0.0)
    ap.add_argument("--soak-interval", type=float, default=10.0)
    ap.add_argument("--cooldown", type=float, default=0.0, help="seconds to idle between runs (thermal)")
    ap.add_argument("--out", default="benchmarks/results/latest")
    # internal
    ap.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--model", help=argparse.SUPPRESS)
    ap.add_argument("--result-json", help=argparse.SUPPRESS)
    ap.add_argument("--detections-json", help=argparse.SUPPRESS)
    ap.add_argument("--soak-csv", help=argparse.SUPPRESS)
    args = ap.parse_args()

    if args.worker:
        args.threads = args.threads[0]
        worker(args)
        return

    from basira.inference.model_manager import prepare_ultralytics_environment
    from basira.utils.performance_monitor import collect_environment

    prepare_ultralytics_environment(ROOT / ".runtime")
    out = Path(args.out)
    (out / "detections").mkdir(parents=True, exist_ok=True)
    env = collect_environment()
    print(f"Host: {env['host_label']}")
    if not env["is_raspberry_pi"]:
        print("NOTE: not a Raspberry Pi — results are labelled as development-machine numbers.")

    rows = []
    for model in args.models:
        for threads in args.threads:
            tag = run_tag(model, threads)
            res, det = out / f".{tag}.json", out / "detections" / f"{tag}.json"
            cmd = [sys.executable, __file__, "--worker", "--model", model, "--backend", args.backend,
                   "--imgsz", str(args.imgsz), "--threads", str(threads), "--images", *args.images,
                   "--max-images", str(args.max_images), "--warmup", str(args.warmup),
                   "--runs", str(args.runs), "--repeats", str(args.repeats), "--conf", str(args.conf),
                   "--max-det", str(args.max_det), "--soak-minutes", str(args.soak_minutes),
                   "--soak-interval", str(args.soak_interval), "--result-json", str(res),
                   "--detections-json", str(det), "--soak-csv", str(out / f"soak_{tag}.csv")]
            print(f"→ {tag}", flush=True)
            proc = subprocess.run(cmd, capture_output=True, text=True)
            if proc.returncode != 0 or not res.exists():
                rows.append({"tag": tag, "model": model, "threads": threads, "status": "crashed",
                             "error": (proc.stderr or proc.stdout)[-2000:]})
                print(f"   CRASHED: {(proc.stderr or '')[-300:]}")
                continue
            r = json.loads(res.read_text())
            res.unlink()
            r["tag"] = tag
            rows.append(r)
            if r["status"] == "ok":
                print(f"   {r['format']} {r['input_size']}px: {r['fps_mean']:.1f} FPS, "
                      f"p95 {r['frame_latency']['p95_ms']:.1f} ms, failures {r['failures']}")
            else:
                print(f"   {r['status']}: {r.get('error')}")
            if args.cooldown:
                time.sleep(args.cooldown)

    consistency(out, rows)
    write_outputs(out, rows, env, args)
    print(f"\nResults: {out / 'benchmark_summary.md'}")


if __name__ == "__main__":
    os.chdir(ROOT)
    main()
