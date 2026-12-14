"""
On-device check of the clothing-colour PROTOTYPE with the real camera (docs/clothing_color.md).

One person stands in front of the glasses wearing known colours. The script runs the production
camera path (picamera2, rotation from the config: 180 on the glasses), the production detector
(BASIRA_MODEL_PATH, NCNN on the Pi) and the same clothing code the app uses, then scores every
sample and every confirmed result against the colours you name. It never speaks and never
touches .env, the databases or the models.

The Basira service holds the camera, so stop it first and start it again afterwards:

    sudo systemctl stop basira
    cd ~/basira/app && ~/basira/venv/bin/python scripts/evaluation/clothing_color_check.py \
        --expect-upper blue --expect-lower black --condition indoor-bright-2m --seconds 20
    sudo systemctl start basira

Re-score frames saved by an earlier run (e.g. on the PC after changing a threshold):

    python scripts/evaluation/clothing_color_check.py --images clothing_runs/<run>/frames \
        --expect-upper blue --expect-lower black --condition indoor-bright-2m

Use --expect-upper none when the right answer is "no colour" (e.g. a striped shirt or a dark
room). Writes <out>/<stamp>_<condition>/: samples.jsonl, summary.json, raw frames (frames/) and
annotated frames (annotated/). Exit code 1 when a confirmed colour was wrong.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

CHOICES = ("red", "orange", "yellow", "green", "blue", "purple", "pink", "brown", "black",
           "white", "gray", "none")


def load_detector(Config):
    from basira.inference.model_manager import ModelManager, prepare_ultralytics_environment
    prepare_ultralytics_environment(Config.RUNTIME_DIR)
    models = ModelManager(input_size=Config.INPUT_SIZE, device=Config.DEVICE,
                          threads=Config.INFERENCE_THREADS, warmup_runs=Config.MODEL_WARMUP_RUNS,
                          max_consecutive_failures=Config.MAX_INFERENCE_FAILURES,
                          inference_timeout_ms=Config.INFERENCE_TIMEOUT_MS)
    info = models.load(Config.MODEL_PATH, Config.MODEL_BACKEND, None)
    print(f"detector: {info.path} ({info.format}, {info.input_size}px)")
    return models


def detect(models, frame, Config):
    """All detections in frame pixels, as the app does it (squashed to the input size)."""
    import cv2
    from basira.inference.detection import scale_box
    h, w = frame.shape[:2]
    sz = models.input_size
    result = models.predict(cv2.resize(frame, (sz, sz)), conf=Config.CONFIDENCE,
                            classes=None, max_det=Config.MAX_DETECTIONS)
    return [(d.label, d.confidence, scale_box(d.bbox_xyxy, (sz, sz), (w, h))) for d in result.detections]


def live_frames(seconds, interval):
    from basira.camera.sources import create_camera
    camera = create_camera()
    camera.start()
    try:
        deadline = time.monotonic() + 20
        while camera.get_latest(copy=False)[0] is None:
            if time.monotonic() > deadline or getattr(camera, "fatal", False):
                raise SystemExit(f"No frame from the camera: {camera.last_error}\n"
                                 "Is the Basira service still running? sudo systemctl stop basira")
            time.sleep(0.05)
        end, last_id = time.monotonic() + seconds, None
        while time.monotonic() < end:
            frame, frame_id, _ = camera.get_latest()
            if frame is not None and frame_id != last_id:
                last_id = frame_id
                yield f"live_{frame_id:06d}", frame, time.monotonic()
            time.sleep(interval)
    finally:
        camera.stop()


def image_frames(folder, interval):
    import cv2
    paths = sorted(p for p in Path(folder).iterdir() if p.suffix.lower() in (".jpg", ".jpeg", ".png"))
    if not paths:
        raise SystemExit(f"no images in {folder}")
    for i, path in enumerate(paths):
        frame = cv2.imread(str(path))
        if frame is not None:
            yield path.stem, frame, i * interval      # fixed time step: same confirmation as live


def annotate(frame, box, result, stable):
    import cv2
    from basira.perception.clothing_color import clothing_regions
    out = frame.copy()
    h, w = out.shape[:2]
    x1, y1, x2, y2 = (int(v) for v in box)
    cv2.rectangle(out, (x1, y1), (x2, y2), (0, 255, 0), 2)
    upper, lower, _ = clothing_regions((x1, y1, x2, y2), w, h)
    for rect, part in ((upper, result.upper), (lower, result.lower)):
        if rect:
            cv2.rectangle(out, rect[:2], rect[2:], (255, 255, 0), 1)
            cv2.putText(out, f"{part.color or '?'} {part.share:.0%}", (rect[0], max(12, rect[1] - 4)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 0), 1)
    cv2.putText(out, f"confirmed: {stable[0] or '-'} / {stable[1] or '-'}", (8, 20),
                cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 255), 2)
    return out


def score(said, expected):
    """'correct', 'wrong', 'abstain' (no colour claimed), or 'n/a' (nothing expected to check)."""
    if expected is None:
        return "n/a"
    if said is None:
        return "correct" if expected == "none" else "abstain"
    return "correct" if said == expected else "wrong"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--seconds", type=float, default=20.0, help="live: how long to sample")
    src.add_argument("--images", help="re-score saved frames instead of using the camera")
    ap.add_argument("--expect-upper", choices=CHOICES, required=True)
    ap.add_argument("--expect-lower", choices=CHOICES, help="omit when the legs are not in view")
    ap.add_argument("--condition", required=True, help="e.g. outdoor-sun-3m, indoor-dim-2m, backlit")
    ap.add_argument("--interval", type=float, default=None,
                    help="seconds between samples (default: BASIRA_CLOTHING sample interval)")
    ap.add_argument("--out", default="clothing_runs")
    ap.add_argument("--save-every", type=int, default=5, help="save every Nth frame (0: none)")
    args = ap.parse_args()

    import cv2
    from basira.config import Config
    from basira.perception.clothing_color import (ClothingColorTracker, describe_clothing,
                                                  scene_brightness)

    interval = args.interval if args.interval is not None else Config.CLOTHING_SAMPLE_SECONDS
    run = Path(args.out) / f"{time.strftime('%Y%m%d_%H%M%S')}_{args.condition}"
    (run / "frames").mkdir(parents=True, exist_ok=True)
    (run / "annotated").mkdir(exist_ok=True)
    print(f"camera rotation {Config.CAMERA_ROTATION}, backend {Config.CAMERA_BACKEND}; writing {run}")

    models = load_detector(Config)
    tracker = ClothingColorTracker(Config.CLOTHING_CONFIRM_WINDOW, Config.CLOTHING_CONFIRM_REQUIRED, 0.0)
    frames = image_frames(args.images, interval) if args.images else live_frames(args.seconds, interval)
    counts = {"upper": Counter(), "lower": Counter(), "confirmed_upper": Counter(),
              "confirmed_lower": Counter()}
    reasons, n, with_person, ms = Counter(), 0, 0, []

    with open(run / "samples.jsonl", "w", encoding="utf-8") as log:
        for name, frame, now in frames:
            n += 1
            dets = detect(models, frame, Config)
            people = [d for d in dets if d[0] == "person"]
            record = {"frame": name, "people": len(people)}
            if people:
                with_person += 1
                # One subject per test: the largest person box is the subject.
                subject = max(people, key=lambda d: (d[2][2] - d[2][0]) * (d[2][3] - d[2][1]))
                others = [d[2] for d in dets if d is not subject]
                t0 = time.perf_counter()
                result = describe_clothing(
                    frame, subject[2], others, brightness=scene_brightness(frame),
                    min_box_height=Config.CLOTHING_MIN_BOX_HEIGHT,
                    min_scene_brightness=Config.CLOTHING_MIN_BRIGHTNESS,
                    min_share=Config.CLOTHING_MIN_SHARE, min_margin=Config.CLOTHING_MIN_MARGIN)
                ms.append((time.perf_counter() - t0) * 1000)
                tracker.add(result, now)
                stable = tracker.stable()
                for part, said, expected in (("upper", result.upper.color, args.expect_upper),
                                             ("lower", result.lower.color, args.expect_lower)):
                    counts[part][score(said, expected)] += 1
                for part, said, expected in (("confirmed_upper", stable[0], args.expect_upper),
                                             ("confirmed_lower", stable[1], args.expect_lower)):
                    counts[part][score(said, expected)] += 1
                for part in (result.upper, result.lower):
                    if part.color is None and part.reason:
                        reasons[part.reason.split(" (")[0]] += 1
                record.update(box=[round(v) for v in subject[2]], conf=round(subject[1], 3),
                              brightness=round(result.scene_brightness),
                              upper=result.upper.color, upper_reason=result.upper.reason,
                              upper_hist=result.upper.histogram,
                              lower=result.lower.color, lower_reason=result.lower.reason,
                              lower_hist=result.lower.histogram,
                              confirmed_upper=stable[0], confirmed_lower=stable[1])
                if args.save_every and n % args.save_every == 0:
                    cv2.imwrite(str(run / "annotated" / f"{name}.jpg"), annotate(frame, subject[2], result, stable))
            if args.save_every and n % args.save_every == 0 and not args.images:
                cv2.imwrite(str(run / "frames" / f"{name}.jpg"), frame, [cv2.IMWRITE_JPEG_QUALITY, 95])
            log.write(json.dumps(record) + "\n")
            print(f"{name}: " + (f"upper {record['upper'] or '?'} lower {record['lower'] or '?'} "
                                 f"-> confirmed {record['confirmed_upper'] or '-'}/{record['confirmed_lower'] or '-'}"
                                 if people else "no person"))

    def rates(c):
        total = sum(v for k, v in c.items() if k != "n/a")
        return {k: c[k] for k in ("correct", "wrong", "abstain")} | (
            {"wrong_rate": round(c["wrong"] / total, 3)} if total else {})

    summary = {
        "condition": args.condition, "expect_upper": args.expect_upper, "expect_lower": args.expect_lower,
        "frames": n, "frames_with_person": with_person,
        "per_sample": {"upper": rates(counts["upper"]), "lower": rates(counts["lower"])},
        "confirmed": {"upper": rates(counts["confirmed_upper"]), "lower": rates(counts["confirmed_lower"])},
        "abstain_reasons": dict(reasons.most_common()),
        "clothing_ms_median": round(sorted(ms)[len(ms) // 2], 2) if ms else None,
        "camera_rotation": Config.CAMERA_ROTATION, "model": str(Config.MODEL_PATH),
        "thresholds": {"min_share": Config.CLOTHING_MIN_SHARE, "min_brightness": Config.CLOTHING_MIN_BRIGHTNESS,
                       "min_box_height": Config.CLOTHING_MIN_BOX_HEIGHT},
    }
    (run / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    if with_person == 0:
        raise SystemExit("No person was detected: check the framing and the camera.")
    if counts["confirmed_upper"]["wrong"] or counts["confirmed_lower"]["wrong"]:
        raise SystemExit("FAIL: a confirmed (would-be spoken) colour was wrong.")


if __name__ == "__main__":
    main()
