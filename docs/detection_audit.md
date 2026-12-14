# BASIRA detection audit and improvements (December 2026)

**Status: offline work complete; nothing in this report has been measured on the Raspberry Pi.**
The Pi could not be reached from the development PC (no SSH access). Every accuracy number below is
from held-out COCO photographs on a Windows PC, and every behaviour claim is from scripted frame
sequences in the test suite. Field accuracy, Pi latency, and Bluetooth behaviour still need the
measurements in §8.

## 1. What was audited

| Stage | Implementation (as found) | File |
|---|---|---|
| Model | YOLO11n, COCO-pretrained (80 classes), NCNN, exported at 416 px; fallback YOLO11n NCNN 320 | `config/profiles/pi.env` |
| Camera | Picamera2, 640×480 RGB888 at 30 fps, `queue=False` (newest frame), continuous autofocus (`AfMode=2`), auto exposure | `camera/sources.py` |
| Preprocess | Squash resize to 416×416 (no letterbox); boxes scaled back per axis | `perception/detector.py` |
| Thresholds | Confidence 0.40 (chosen on held-out data for hazard precision ≥ 0.85); NMS: Ultralytics default, IoU 0.7, **per class** | `config.py`, `inference/model_manager.py` |
| Rate | One inference per 0.132 s (7.6 FPS cap); doubled when hot (≥ 80 °C) | `config.py` |
| Freshness | Frames older than 1.0 s, or inference slower than 1.5 s, never speak | `detector.py`, `model_manager.py` |
| Temporal | Detection keyed by (label, direction third); spoken after 2 of 3 frames, or at once at conf ≥ 0.70 | `perception/alerts.py` |
| Direction | Box centre in left / middle / right third | `detector.py` |
| Distance | None in core (`DISTANCE_MODE=off`); in full edition only with a camera calibration file, which does not exist | `perception/distance.py` |
| Depth (MiDaS) | Off in both editions. Previously measured: its "obstacle in path" rule fired on **61 % of ordinary photos** | `benchmarks/results/depth_x86` |
| Danger | Box area ≥ 30 % of frame (vehicles, people) or ≥ 40 % (furniture) → "Danger! … very close, stop immediately"; 8 s cooldown per (label, direction); **1 s global gap between any two danger alerts** | `detector.py`, `config.py` |
| Speech | Priority queue: danger > high > medium > reading > low; danger interrupts and drains lower items; alerts expire after 2 s, danger after 5 s | `speech/voice.py` |
| Scene summary | Every box of the next fresh frame, confirmed or not: "I can see: 2 chairs, person" | `detector.py` |

## 2. Root causes found

1. **One object, two classes.** Per-class NMS keeps a car box and a truck box on the same object.
   Measured: 2.2 such pairs per 100 test images at the operating confidence (11n 416). Each label
   was confirmed and announced separately.
2. **Class flicker.** Confirmation was keyed by label, so an object read as car, truck, car… was
   two objects; each was confirmed in 2 of 3 frames and announced.
3. **Boundary repeats.** The key included the direction third, so an object near a third boundary
   (or slowly drifting) got a new key, a new confirmation and a new announcement.
4. **A second hazard was delayed.** The 1 s global danger gap held back "stop immediately" for a
   *different* hazard. The voice queue already plays danger alerts in sequence, so the gap
   prevented no overlap; it only delayed the warning behind ordinary speech.
5. **No approach detection.** Danger was box size only. A car closing in fast got no warning until
   its box filled 30 % of the view.
6. **Scene summary from one unconfirmed frame.** A single weak false positive could be read out as
   "what I can see".
7. **Model capacity.** YOLO11n misses 27 % of near hazards on clean held-out photos (§4), and 40 %
   in motion blur. This is the largest accuracy limit, and only a stronger model reduces it.
8. **Unsupported hazards.** See §5: stairs, curbs, doors, walls and poles cannot be detected by any
   COCO model, whatever the settings.

## 3. Changes made

| Change | Where | Why / evidence |
|---|---|---|
| Object tracker: one identity per object across frames (IoU association, cross-class matching for flicker), confidence-weighted label vote, **safety bias** (a more dangerous label seen confidently or in 2 of 3 frames always wins), direction hysteresis (5 % of width) | `perception/tracking.py` (new), `detector.py` | Root causes 2, 3. Sequence tests: car/truck flicker → one announcement; boundary jitter → one; chair re-read as person → announced at once |
| Misses are never filled in: a track is reported only when detected in the current frame; forgotten after 1 s | `tracking.py` | Requirement: tracking must not hide misses. Tested |
| Cross-class duplicates merged for announcements (IoU ≥ 0.7, more dangerous label wins, then confidence). The model's NMS is unchanged | `tracking.py`, `detector.py` | Root cause 1. Class-agnostic NMS also removes them but lowered mAP50 (0.456 → 0.449), so it was not adopted |
| Approach warning: time to contact from box growth (area ∝ 1/Z², so d ln A/dt = 2/TTC), in the walking corridor (middle 50 %), vehicles/people/dogs only, ≥ 3 samples over ≥ 0.4 s, growth ≥ 1.3×, cut-off boxes excluded. "Caution! Car approaching ahead" at the class's priority (danger for vehicles), once per object | `tracking.py`, `detector.py`, `phrases.py`, `config.py` | Root cause 5. Relative motion only, no metres. Sequence tests: car going 3 % → 25 % of view warned within 0.8 s and before the 30 % danger zone; jittering still box, slow growth, objects beside the path, furniture and edge-cut boxes: no warning. Off with `BASIRA_APPROACH_WARNINGS=false` |
| Danger gap only for the same kind of object; a different hazard is warned immediately | `detector.py`, `config.py` | Root cause 4. Test updated: car + person very close → both "stop immediately" in one frame |
| An object re-recognised as another class is new, even within the cooldown; moving into the path is re-announced, moving out is not | `detector.py` | Requirement: never suppress a new high-risk hazard |
| Scene summary uses only confirmed objects; English wording "I can detect a person and two chairs." (names and counts only) | `detector.py`, `phrases.py` | Root cause 6; voice assistant requirement |
| Vosk transcription runs at nice 10 | `voice_assistant/transcriber.py` | Detection keeps CPU priority while a question is transcribed (Pi effect unmeasured) |
| Evaluation: mAP50-95, cross-class duplicate rate, NMS mode switch | `scripts/evaluation/evaluate_accuracy.py` | Needed for this comparison |
| Field evaluation tool: replays recorded videos through the real detector at the Pi's rate and scores spoken warnings against annotations (missed critical hazards, alert delay, false alerts per minute) | `scripts/evaluation/evaluate_sequences.py` (new) | No head-mounted footage exists; this is how it will be judged |

Unchanged on purpose: confidence 0.40, squash preprocessing, 416 px, the 30 %/40 % danger shares,
camera settings, depth and distance (both stay off). The deployed model is **not** changed (§4).

## 4. Model evaluation (held-out COCO val2017, Windows PC)

2,000 seeded val2017 images (never trained on): 1,000 choose the confidence, 1,000 report. Squash
preprocessing as deployed, per-class NMS. Hazard = person, dog, cat, vehicles, chair, couch, dining
table, bench, bed. Near = covering ≥ 5 % of the frame (1,129 near hazards in the test half). YOLO11n
NCNN 416 gave exactly the PyTorch numbers (all metrics to 3 decimals), so the PyTorch results stand
for NCNN accuracy. Candidate NCNN exports could not be made on the PC: Windows Application Control
blocks the converter (`pnnx.exe`).

| Model | Input | Conf | mAP50 | mAP50-95 | Hazard P | Hazard R | F1 | Near R | FP / img |
|---|---|---|---|---|---|---|---|---|---|
| YOLO11n (deployed) | 416 | 0.40 | 0.456 | 0.327 | 0.865 | 0.402 | 0.549 | 0.727 | 0.22 |
| YOLO11n | 512 | 0.40 | 0.490 | 0.353 | 0.872 | 0.439 | 0.584 | 0.746 | 0.22 |
| YOLO11n | 640 | 0.40 | 0.509 | 0.365 | 0.865 | 0.471 | 0.610 | 0.737 | 0.25 |
| **YOLO11s** | **416** | 0.40 | **0.552** | **0.410** | 0.870 | 0.489 | 0.626 | **0.793** | 0.25 |
| YOLO11s | 512 | 0.40 | 0.574 | 0.431 | 0.857 | 0.518 | 0.646 | 0.795 | 0.30 |
| YOLO11s | 640 | 0.40 | 0.582 | 0.431 | 0.856 | 0.550 | 0.669 | 0.784 | 0.32 |

Near-hazard recall under image conditions (synthetic stand-ins):

| Condition | 11n 416 | 11s 416 |
|---|---|---|
| clean | 0.727 | 0.793 |
| low light | 0.680 | 0.741 |
| motion blur | 0.601 | 0.679 |
| distant (downscaled) | 0.721 | 0.832 |
| occluded | 0.278 | 0.395 |

**Critical-hazard miss rate (near hazards missed, clean):** 11n 416 **27.3 %** (308 / 1,129) →
11s 416 **20.7 %** (234 / 1,129). Per class (near objects found / total):

| Class | 11n 416 | 11s 416 |
|---|---|---|
| person | 562/649 | 596/649 |
| car | **28/34** | **23/34** (worse; 5 objects, small sample: check in the field) |
| motorcycle | 24/42 | 31/42 |
| bus | 26/35 | 30/35 |
| truck | 11/25 | 15/25 |
| bicycle | 9/11 | 9/11 |
| dog | 19/36 | 22/36 |
| chair | 29/66 | 42/66 |
| couch | 18/41 | 21/41 |
| dining table | 36/78 | 40/78 |

Reading: larger inputs mostly find *distant* objects; near hazards gain most from the larger model.
YOLO11s 416 has the best near-hazard recall at the lowest cost of the YOLO11s sizes. Its compute is
about 3.3× YOLO11n (Ultralytics' published 21.5 vs 6.5 GFLOPs at 640). **Its Pi speed is not
measured**, so it is a candidate, not a deployment. YOLO11n 416 stays the default.

Full tables (all classes, all conditions): `benchmarks/results/accuracy_11n_vs_11s_x86/`, and the
NCNN baseline in `benchmarks/results/accuracy_ncnn416_baseline_x86/`.

## 5. Hazards and what the model can report

| Hazard | COCO class? | Status |
|---|---|---|
| People, crowds | person | Detected (crowd = several persons; no crowd density) |
| Chairs, tables, couches, benches, beds | yes | Detected, weakest group (near recall 0.44–0.64) |
| Cars, buses, trucks, bicycles, motorcycles | yes | Detected |
| Bags blocking the path | backpack, suitcase, handbag | Very poor: recall 0.04–0.25. Treat as **not reliably detected** |
| Dogs | dog | Detected |
| Traffic lights, stop signs, fire hydrants | yes | Detected (not a substitute for crossing safely) |
| **Doors, entrances** | no | **Undetectable** (configured as `door`, never produced; logged at start-up) |
| **Stairs** | no | COCO model: undetectable. Optional experimental specialist (graduation_report.md §4): test P 0.84 / R 0.78 on photographs, spoken only as "Possible stairs"; off by default |
| **Steps, curbs, other changes in floor level** | no | **Undetectable** (not in COCO or ROD) |
| **Curbs, uneven surfaces, holes** | no | **Undetectable** |
| **Walls, large flat obstacles** | no | **Undetectable** (MiDaS was meant for this; 61 % false-obstacle rate, off) |
| **Poles, posts, narrow obstacles** | no | **Undetectable**: the specialist's pole class failed its gate (recall 0.39) and is never spoken |
| Anything outside the camera's view | — | Undetectable: the camera sees about 66° horizontally at most (IMX708 standard lens), less if 4:3 crops the 16:9 sensor; nothing below waist level close to the feet |

Closing these gaps needs data and training, not settings: a detector fine-tuned on labelled
stairs/curb/door/pole images (collected and annotated, with train/val/test split by location),
or a floor-segmentation model, or additional sensing (ultrasonic or ToF range sensor for near
obstacles at body height; a downward-facing sensor for drops). None of these exist in the project.
A white cane or guide dog remains necessary.

## 6. Distance and depth

No metres are spoken in core; the full edition speaks them only with a validated calibration file,
which does not exist. MiDaS gives relative inverse depth, normalised per frame; its scale changes
from frame to frame, so it cannot give metres without per-scene calibration. Its path-obstacle rule
flagged 61 % of ordinary photos. It stays off. The new approach warning uses **time to contact**
from box growth, which needs no distance and makes no metric claim.

## 7. Camera

Continuous autofocus and a 30 fps frame-rate limit (which caps exposure at about 33 ms) are already
set. In synthetic motion blur, near-hazard recall falls from 0.727 to 0.601 (11n). Shorter exposure
would reduce blur but darkens images (low light cost 0.05 recall), so it must be tested on the Pi
with recorded footage, not guessed. Not verified, because it needs the hardware:
- whether 640×480 crops the sensor's 16:9 field of view (narrower than the camera can see);
- autofocus hunting while walking;
- mounting angle (the walking-path corridor assumes the camera looks straight ahead);
- low-light behaviour indoors.

No image enhancement was added: nothing showed it would improve accuracy.

## 8. What must be measured on the Pi (proposed acceptance criteria)

Set from the measured baseline; a candidate is adopted only if it meets all of them.

| Criterion | Baseline (known) | Required |
|---|---|---|
| Held-out near-hazard recall at P ≥ 0.85 | 0.727 (11n 416) | ≥ 0.757 (+3 points). **11s 416: 0.793, met (PC)** |
| Standalone NCNN inference, 3 threads | 11n 416: 28.1 FPS reported by user (≈ 36 ms) | median ≤ 100 ms and p95 ≤ 130 ms, so the 0.132 s detector interval holds |
| Live end-to-end (frame to result) p95 | not yet measured | ≤ 250 ms |
| 30-minute soak with the voice assistant used | — | no throttling flags, no service restart, < 80 °C |
| Field sequences (§9): critical hazards missed | — | 0 of the annotated critical, in-view, supported hazards; and no more than the 11n baseline on the same videos |
| Field sequences: false alerts in negative spans | — | ≤ 1 per minute |
| Alert delay (hazard visible → alert) | — | median ≤ 0.5 s, p95 ≤ 1.0 s |

## 9. Field validation protocol

Supervised and stationary or slow controlled movement only; never ask a visually impaired person to
rely on the prototype for independent navigation.

1. Record with the glasses' camera (service stopped so the camera is free), 640×480 like the live
   pipeline: `rpicam-vid -t 60s --width 640 --height 480 --framerate 30 --codec libav -o corridor_01.mp4`
2. Scenes: indoor rooms and corridors; furniture and doorways; outdoor sidewalk; daylight, dusk,
   indoor low light; a person walking towards the camera and across; a parked and a moving car
   (from a safe distance); partial occlusion; objects very close; fast head turns (blur); at least
   2 minutes of negative scenes (empty corridor, open path).
3. For each video write `<video>.events.json` (format in `scripts/evaluation/evaluate_sequences.py`):
   when each hazard is visible, whether it is critical, and the negative spans. Annotate before
   running the model, so the labels are not influenced by its output.
4. Keep tuning and test recordings separate (different days or places) if any threshold is changed.
5. Score both models on the same videos:
   `python scripts/evaluation/evaluate_sequences.py --videos recordings/*.mp4 --model <model> --imgsz 416`

## 10. Remaining risks

- COCO photographs are not head-mounted footage. Field recall will differ, likely lower.
- The approach warning is provisional: its thresholds (2.5 s, 1.3× growth, 0.4 s span) are set
  from geometry and scripted sequences, not field data. It may be chatty in crowds or when walking
  towards people; it can be switched off.
- Motion blur cuts recall by about a fifth; occlusion by about two thirds.
- Most bags and every stairs/curb/door/pole/wall hazard are not detected (§5).
- Danger by box share assumes a typical object size; a small child or a pole fills less of the
  view at the same distance.
- Bluetooth headset call mode (HFP) during voice recording may delay or degrade warnings; untested.
- This is a research prototype, not a mobility aid. It is not safety-certified.
