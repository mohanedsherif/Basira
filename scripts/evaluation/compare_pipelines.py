"""
Old vs new detection pipeline on identical SCRIPTED frame sequences.

Category: scripted test. The model outputs are written by hand (what a detector would report
frame by frame for each situation); everything after the model is the real code of each pipeline:
the pre-upgrade detector loaded from git or its verified copy (legacy_pipeline.py) and the current one. This measures
the decision logic (confirmation, tracking, duplicates, cooldowns, danger and approach rules),
not model accuracy and not the Pi. Frames are 0.132 s apart, the Pi's live detector interval.

    python scripts/evaluation/compare_pipelines.py --out benchmarks/results/pipeline_comparison
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts" / "evaluation"))

from basira.config import Config  # noqa: E402
from basira.inference.detection import Detection, InferenceResult, scale_box  # noqa: E402
from legacy_pipeline import LEGACY_REV, detector_module  # noqa: E402

W, H = 640, 480
FRAME = 0.132
IDS = {"person": 0, "bicycle": 1, "car": 2, "truck": 7, "chair": 56}


class Clock:
    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    time = perf_counter = monotonic

    def sleep(self, s):
        self.now += s


class Voice:
    muted = _muted = False
    _running = True

    def __init__(self, clock):
        self.clock, self.said = clock, []

    def say(self, en, ar=None, priority="medium", on_done=None, valid=None, on_start=None, preempt=False):
        self.said.append((round(self.clock.now - 1000.0, 3), en, priority))


class Camera:
    connected = True
    last_error = None


class Models:
    healthy = True
    consecutive_failures = 0
    info = None
    names = {v: k for k, v in IDS.items()}
    input_size = 416

    def __init__(self):
        self.detections = []

    def predict(self, image, conf=0.25, classes=None, max_det=100, **_):
        kept = [replace(d, bbox_xyxy=scale_box(d.bbox_xyxy, (W, H), (self.input_size, self.input_size)))
                for d in self.detections if d.confidence >= conf]
        return InferenceResult(kept, image.shape[:2])


def det(label, x1, y1, x2, y2, conf=0.9):
    return Detection(IDS[label], label, conf, (x1, y1, x2, y2))


def box_at(cx, cy, w, h):
    return int(cx - w / 2), int(cy - h / 2), int(cx + w / 2), int(cy + h / 2)


def run(pipeline, frames):
    module = detector_module(pipeline)
    clock = Clock()
    original = module.time
    module.time = clock
    try:
        Config.CONFIDENCE = 0.40
        d = module.DetectorThread(Camera(), Voice(clock))
        d._models, d._calibration, d._running = Models(), None, True
        d._active_objects, d._spoken_objects = d._select_active_objects()
        frame = np.zeros((H, W, 3), np.uint8)
        for i, dets in enumerate(frames):
            d._models.detections = list(dets)
            d._process_frame(frame, i + 1, clock.now)
            clock.now += FRAME
        return d.voice.said
    finally:
        module.time = original


def growing(label, n, a0, a1, cx=W / 2):
    out = []
    for i in range(n):
        area = a0 * (a1 / a0) ** (i / (n - 1))
        w = (area * W * H * W / H) ** 0.5
        out.append([det(label, *box_at(cx, H / 2, w, w * H / W), conf=0.8)])
    return out


def first_time(said, prefix):
    return next((t for t, text, _ in said if text.startswith(prefix)), None)


SCENARIOS = [
    {
        "name": "Class flicker: one car read as car/truck/car...",
        "frames": [[det(l, 270, 150, 370, 260, conf=0.6)] for l in ("car", "truck") * 4],
        "metric": "announcements (ideal 1)",
        "measure": lambda said: len(said),
    },
    {
        "name": "Boundary jitter: a person standing on the left/ahead border",
        "frames": [[det("person", *box_at(W / 3 + (8 if i % 2 else -8), 240, 80, 200), conf=0.8)] for i in range(10)],
        "metric": "announcements (ideal 1)",
        "measure": lambda said: len(said),
    },
    {
        "name": "Duplicate boxes: one vehicle reported as car AND truck in every frame",
        "frames": [[det("car", 250, 140, 390, 270, conf=0.8), det("truck", 252, 142, 392, 272, conf=0.75)]] * 4,
        "metric": "announcements (ideal 1)",
        "measure": lambda said: len(said),
    },
    {
        "name": "Two critical hazards at once: car and person both very close",
        "frames": [[det("car", 0, 0, 330, 470, conf=0.9), det("person", 330, 0, 640, 470, conf=0.9)]] * 3,
        "metric": "delay of the SECOND danger warning, s (ideal 0)",
        "measure": lambda said: (lambda ts: None if len(ts) < 2 else round(ts[1] - ts[0], 3))(
            [t for t, text, _ in said if text.startswith("Danger!")]),
    },
    {
        "name": "Approaching car: box grows from 3% to 25% of the view in 1.6 s",
        "frames": growing("car", 13, 0.03, 0.25),
        "metric": "first warning that mentions danger/approach, s after it appeared",
        "measure": lambda said: next((t for t, text, _ in said if text.startswith(("Danger!", "Caution!"))), None),
    },
    {
        "name": "Re-recognition: a chair re-read as a person in the same place",
        "frames": [[det("chair", 280, 200, 360, 400, conf=0.8)]] * 3 + [[det("person", 280, 200, 360, 400, conf=0.8)]] * 3,
        "metric": "person announced? (ideal yes)",
        "measure": lambda said: any("Someone" in text or "Person" in text for _, text, _ in said),
    },
    {
        "name": "One-frame false positive at confidence 0.5",
        "frames": [[det("car", 300, 200, 360, 250, conf=0.5)]] + [[]] * 4,
        "metric": "announcements (ideal 0)",
        "measure": lambda said: len(said),
    },
]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=ROOT / "benchmarks" / "results" / "pipeline_comparison")
    args = ap.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    rows = []
    for sc in SCENARIOS:
        row = {"scenario": sc["name"], "metric": sc["metric"]}
        for pipeline in ("legacy", "new"):
            said = run(pipeline, sc["frames"])
            row[pipeline] = sc["measure"](said)
            row[f"{pipeline}_said"] = [f"{t:.3f}s {text}" for t, text, _ in said]
        rows.append(row)
        print(f"{sc['name']}: old={row['legacy']} new={row['new']}")
    report = {"category": "scripted test (hand-written model outputs; real decision code of both pipelines)",
              "legacy_revision": LEGACY_REV, "frame_interval_s": FRAME, "rows": rows}
    (args.out / "pipeline_comparison.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    md = ["# Old vs new pipeline on identical scripted sequences", "",
          f"Category: **scripted test**. Old = detector at `{LEGACY_REV}` (git or verified copy); new = current code. "
          f"Frames {FRAME} s apart (Pi live rate). Model outputs are hand-written, so this measures decision logic only.", "",
          "| Scenario | Metric | Old | New |", "|---|---|---|---|"]
    for r in rows:
        show = lambda v: "not given in the sequence" if v is None else ("yes" if v is True else "no" if v is False else v)  # noqa: E731
        md.append(f"| {r['scenario']} | {r['metric']} | {show(r['legacy'])} | {show(r['new'])} |")
    md += ["", "What each pipeline said (time after the sequence started):", ""]
    for r in rows:
        md.append(f"- **{r['scenario']}** — old: {'; '.join(r['legacy_said']) or 'nothing'} — new: {'; '.join(r['new_said']) or 'nothing'}")
    (args.out / "pipeline_comparison.md").write_text("\n".join(md) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
