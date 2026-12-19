"""
Replay recorded videos through Basira's real detector decisions and score the spoken warnings
against hand-made annotations: missed hazards, alert delay, and false alerts.

This is the field test that COCO photographs cannot be: footage from the glasses' own camera,
at the Pi's detector rate, judged on what the user would HEAR.

Annotations: one JSON file next to each video, <video>.events.json:

    {
      "notes": "corridor, daylight, camera on glasses, supervised walk",
      "events": [
        {"label": "person", "start": 2.0, "end": 6.5, "critical": true,  "must_warn": true},
        {"label": "chair",  "start": 9.0, "end": 12.0, "critical": false, "must_warn": true},
        {"negative": true,  "start": 14.0, "end": 20.0}
      ]
    }

  label      the COCO class the model should report (only classes the model has; doors,
             stairs, curbs, poles or walls cannot be scored, the model has no such class)
  start/end  seconds in the video when the hazard is clearly visible and relevant
  critical   a hazard that must not be missed (in the path, close or approaching)
  must_warn  an automatic spoken warning is expected (false: only checked in summaries)
  negative   a span with no relevant obstacle: any warning in it is a false alert
  single_object  (default true) the span shows ONE physical object, so the tracker should give it
             one id; set false for crowds

Old and new pipelines on the same footage (the old one is loaded from git, or from its checksum-verified copy in a release, legacy_pipeline.py):

    python scripts/evaluation/evaluate_sequences.py --videos recordings/*.mp4 --pipeline legacy ...
    python scripts/evaluation/evaluate_sequences.py --videos recordings/*.mp4 --pipeline new ...

    python scripts/evaluation/evaluate_sequences.py --videos recordings/*.mp4 \
        --model models/exported/yolo11n/yolo11n_416_ncnn_model --imgsz 416 --out benchmarks/results/sequences

The detector runs every --interval seconds of VIDEO time (0.132 = the Pi's live default), so
results do not depend on how fast this computer is. Model latency is measured separately with
scripts/benchmarks/benchmark_models.py on the Pi.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts" / "evaluation"))

ALERT_GRACE = 0.5      # an alert this long after an event ends still counts for it


EPOCH = 1_000_000.0     # the detector treats 0 as "never", so video time starts far from it


class VideoClock:
    def __init__(self):
        self.now = EPOCH

    def monotonic(self):
        return self.now

    def time(self):
        return self.now

    def perf_counter(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class RecordingVoice:
    muted = False
    _muted = False
    _running = True

    def __init__(self, clock):
        self.clock, self.said = clock, []

    def say(self, en, ar=None, priority="medium", on_done=None, valid=None, on_start=None, preempt=False):
        self.said.append({"t": round(self.clock.now, 3), "text": en, "priority": priority})


def score(events, alerts, duration):
    """Pure scoring. `alerts`: [{"t", "label", "priority", "text"}] from detector.recent_alerts
    order. Returns a dict with per-event results and totals."""
    results = []
    for ev in events:
        if ev.get("negative"):
            false = [a for a in alerts if ev["start"] <= a["t"] <= ev["end"]]
            results.append({**ev, "false_alerts": len(false), "texts": [a["text"] for a in false]})
            continue
        hits = [a for a in alerts if a["label"] == ev["label"]
                and ev["start"] - 0.05 <= a["t"] <= ev["end"] + ALERT_GRACE]
        first = hits[0]["t"] if hits else None
        results.append({**ev, "warned": bool(hits), "delay_s": None if first is None else round(first - ev["start"], 3),
                        "first_text": hits[0]["text"] if hits else None})
    must = [r for r in results if not r.get("negative") and r.get("must_warn", True)]
    critical = [r for r in must if r.get("critical")]
    delays = sorted(r["delay_s"] for r in must if r["delay_s"] is not None)
    negative_seconds = sum(r["end"] - r["start"] for r in results if r.get("negative"))
    false_alerts = sum(r["false_alerts"] for r in results if r.get("negative"))

    def pct(values, q):
        if not values:
            return None
        k = min(len(values) - 1, max(0, round(q * (len(values) - 1))))
        return values[k]

    return {
        "duration_s": round(duration, 2),
        "events": results,
        "hazards": len(must),
        "hazards_warned": sum(1 for r in must if r["warned"]),
        "critical": len(critical),
        "critical_missed": sum(1 for r in critical if not r["warned"]),
        "alert_delay_median_s": pct(delays, 0.5),
        "alert_delay_p95_s": pct(delays, 0.95),
        "negative_seconds": round(negative_seconds, 2),
        "false_alerts": false_alerts,
        "false_alerts_per_minute_negative": round(60 * false_alerts / negative_seconds, 2) if negative_seconds else None,
    }


def track_stability(events, observations):
    """Identity stability from the boxes of every processed frame. For each annotated hazard,
    the distinct track ids its label had while it was visible: 1 is ideal for one physical
    object; more means the tracker split it. None when the pipeline has no track ids (legacy)."""
    if not observations or all(o["track_id"] is None for o in observations):
        return None
    per_event = []
    for ev in events:
        if ev.get("negative") or not ev.get("single_object", True):
            continue
        ids = {o["track_id"] for o in observations
               if o["label"] == ev["label"] and ev["start"] <= o["t"] <= ev["end"] and o["track_id"] is not None}
        if ids:
            per_event.append(len(ids))
    if not per_event:
        return None
    return {"events": len(per_event), "ids_per_object_mean": round(sum(per_event) / len(per_event), 2),
            "objects_with_one_id": sum(1 for n in per_event if n == 1), "extra_ids": sum(n - 1 for n in per_event)}


def repeated_alerts(events, alerts):
    """Warnings beyond the first for the same annotated hazard while it stayed visible."""
    extra = 0
    for ev in events:
        if ev.get("negative"):
            continue
        hits = [a for a in alerts if a["label"] == ev["label"] and ev["start"] - 0.05 <= a["t"] <= ev["end"] + ALERT_GRACE]
        extra += max(0, len(hits) - 1)
    return extra


def replay(video, manager, interval, pipeline="new", hazard=None):
    import cv2
    from legacy_pipeline import detector_module as pick

    detector_module = pick(pipeline)
    clock = VideoClock()
    original_time = detector_module.time
    detector_module.time = clock
    try:
        cap = cv2.VideoCapture(str(video))
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        d = detector_module.DetectorThread(_NoCamera(), RecordingVoice(clock))
        d._models, d._calibration, d._running = manager, None, True
        if hazard is not None and pipeline == "new":
            d._hazard = hazard
        d._active_objects, d._spoken_objects = d._select_active_objects()
        d._class_filter = d._select_class_filter()
        index, next_run = 0, 0.0
        observations = []
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            clock.now = EPOCH + index / fps
            if clock.now + 1e-9 >= next_run:
                d._process_frame(frame, index, clock.now)
                next_run = clock.now + interval
                observations += [{"t": round(clock.now - EPOCH, 3), "label": b["label"], "track_id": b.get("track_id")}
                                 for b in d.get_boxes()]
            index += 1
        cap.release()
        alerts = [{"t": round(a["time"] - EPOCH, 3), "label": a["label"], "priority": a["priority"], "text": a["text"],
                   "reason": a.get("reason")}
                  for a in d.recent_alerts]
        return alerts, index / fps, observations
    finally:
        detector_module.time = original_time


class _NoCamera:
    connected = True
    last_error = None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--videos", nargs="+", required=True)
    ap.add_argument("--model", default="models/exported/yolo11n/yolo11n_416_ncnn_model")
    ap.add_argument("--imgsz", type=int, default=416)
    ap.add_argument("--interval", type=float, default=0.132, help="seconds of video between detector runs")
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--out", default="benchmarks/results/sequences")
    ap.add_argument("--pipeline", choices=("new", "legacy"), default="new",
                    help="legacy = the detector before the December 2026 upgrade (git or verified copy, see legacy_pipeline.py)")
    ap.add_argument("--hazard-model", default="", help="EXPERIMENTAL specialist to run alongside (new pipeline only)")
    ap.add_argument("--hazard-report", default="models/hazard/hazard_classes.json")
    args = ap.parse_args()

    from basira.inference.model_manager import ModelManager, prepare_ultralytics_environment
    from basira.config import Config
    prepare_ultralytics_environment(ROOT / ".runtime")
    Config.MAX_FRAME_AGE = 1e9              # replay time is not wall time
    manager = ModelManager(input_size=args.imgsz, device=args.device, warmup_runs=1, logger=lambda *_: None)
    manager.load(args.model)
    hazard = None
    if args.hazard_model:
        from basira.perception.hazard_specialist import HazardSpecialist
        hazard = HazardSpecialist(args.hazard_model, Config.HAZARD_INPUT_SIZE, Config.HAZARD_EVERY,
                                  0.0, args.hazard_report, device=args.device)
        hazard.load()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    report = {"model": args.model, "imgsz": args.imgsz, "interval_s": args.interval, "pipeline": args.pipeline,
              "hazard_model": args.hazard_model or None, "videos": []}
    for video in map(Path, args.videos):
        annotation = video.with_suffix(video.suffix + ".events.json")
        if not annotation.is_file():
            annotation = video.with_suffix(".events.json")
        if not annotation.is_file():
            print(f"SKIP {video}: no annotation {annotation.name}")
            continue
        spec = json.loads(annotation.read_text(encoding="utf-8"))
        alerts, duration, observations = replay(video, manager, args.interval, args.pipeline, hazard)
        result = {"video": str(video), "notes": spec.get("notes", ""), **score(spec["events"], alerts, duration),
                  "repeated_alerts": repeated_alerts(spec["events"], alerts),
                  "track_stability": track_stability(spec["events"], observations),
                  "alerts": alerts}
        report["videos"].append(result)
        print(f"{video.name}: hazards warned {result['hazards_warned']}/{result['hazards']}, "
              f"critical missed {result['critical_missed']}/{result['critical']}, "
              f"delay median {result['alert_delay_median_s']} s, false alerts {result['false_alerts']}")
    manager.close()
    name = f"sequence_results_{args.pipeline}.json"
    (out / name).write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"Results: {out / name}")


if __name__ == "__main__":
    main()
