# BASIRA: Distance Estimation — Feasibility Study

Date: 2026-12-16. Metric distance stays **disabled**: `basira-full.env` sets `BASIRA_DISTANCE_MODE=off`
(the code default `auto` speaks metres only from a validated calibration file; the only on-device
check failed). Nothing here enables it. The step-by-step validation procedure and sensor
integration are in `BASIRA_DISTANCE_VALIDATION_PROCEDURE.md`.

Figures marked **measured** come from code or recorded data in this repository; **datasheet**
values must be re-checked on the manufacturer's current datasheet before purchase; **estimate**
values are reasoned, not measured. No Pi measurement was taken for this study.

## 1. Why the 2026-12-05 check failed (investigated before blaming the camera)

| Finding | Evidence | Fixed now? |
|---|---|---|
| The two samples contradict the pinhole model whatever the focal length: 3 m → 0.428, 4 m → 0.208 of the frame height; a pinhole camera needs a ratio of 4/3 between them, the samples give 2.06 | `BASIRA_TEST_RESULTS.md:110-113`; `pinhole_spread` = 43 % | **Yes:** the tool now computes `pinhole_spread` and refuses to validate samples that disagree by > 15 % (`tools/calibrate.py`; test `test_the_2026_12_05_samples_are_flagged_inconsistent`) |
| A whole standing person is **not visible closer than ~4.2 m** with a level camera at 1.6 m (vertical view 41.9°), so the 3 m and 4 m samples cannot both have been whole bodies | geometry, `closest_whole_body_distance(1.6, 41.9)` = 4.18 m | **Warned:** `--camera-height` makes the tool warn before measuring |
| The tool accepted a box ending 1 % above the frame edge as "whole"; YOLO boxes of cut-off bodies often stop a few pixels short | `calibrate.py:50` (old) | **Yes:** margin 4 % (`--edge-margin`), every rejection recorded with its reason |
| Calibration letterboxed the full frame; the runtime squashes it to 320-416 px. The check also used YOLO11s, the runtime YOLO11n | `calibrate.py:45` (old), `detector.py` | **Yes:** both now call `inference/detection.py: runtime_predict`; the calibration stores the model identity and the runtime refuses metres from another model (tests in `tests/test_calibration_tool.py`) |
| No frames or boxes were kept, so the failure could not be diagnosed | — | **Yes:** each run writes annotated frames and every box to `RUNTIME_DIR/calibration_evidence/<time>/` |
| Camera pitch (looking down) changes the projected height; there is no IMU | — | No (needs hardware or a fixed mount angle) |

**Conclusion of the investigation:** the recorded failure is explained by a measurement that
could not be valid (cut-off bodies at 3-4 m) plus tool weaknesses, not by the lens data. The tool is
now corrected, but correcting it does not remove the geometric limit below.

## 2. The geometric limit of the current camera

Measured lens data (full 2304 × 1296 mode): focal ratio 1.306 per frame height, view 68.5° × 41.9°.

| Distance | Height covered by the view | Whole adult (1.75 m) in view? |
|---|---|---|
| 0.5 m | 0.38 m | no (chest only) |
| 1 m | 0.77 m | no |
| 2 m | 1.53 m | no |
| 3 m | 2.30 m | only if the camera points at the body's centre; with a level camera at eye height the feet are out of view |
| 4 m | 3.06 m | feet still out of view below 4.2 m (level camera at 1.6 m) |
| 5 m | 3.83 m | yes |

Height-based ranging of people therefore only works **beyond about 4.2 m**, the opposite of the
range that matters for walking (0.5-3 m).

## 3. Options compared

Accuracy target (from the validation plan): mean absolute relative error ≤ 15 % over 0.5-5 m,
no single error > 30 % below 2 m.

| Option | 0.5-1 m | 1-3 m | 3-5 m | Partial visibility | Pi 5 latency | Cost | Pi compatibility | Verdict |
|---|---|---|---|---|---|---|---|---|
| **A. Improved monocular calibration** (person height, pinhole) | no | no (feet out of view) | 4.2-5 m only, adults; height spread ≈ ±4-5 % plus box tightness (**estimate** 10-15 %) | fails (cut boxes are refused) | none extra (YOLO box) | 0 | yes | Corrected tool; useful only beyond 4.2 m |
| **B. Class-specific heights** (cars, doors, chairs...) | no | partly | partly | fails | none extra | 0 | yes | Real-size spread 20-40 % for most classes (chairs 75-110 cm): fails the 15 % target alone. Cars at 3-5 m possible |
| **C. Face size** (eye distance from YuNet landmarks, frontal faces) | yes | yes at high resolution | weak | works with only the head in view | YuNet already in the face pipeline; one extra crop | 0 | yes | **Best software option for people.** Adult eye distance varies about ±6 % (**estimate** from anthropometric data). Eye distance in pixels at 3 m: 13 px on a 480-row frame, 36 px on 1296 rows; ±1-2 px landmark error → about 10-15 % at 480 rows, about 5 % at 1296 rows (**estimate**). Frontal faces only; nothing for objects |
| **D. Monocular metric-depth model** (e.g. Depth Anything V2 metric, ZoeDepth, Metric3D, UniDepth) | in principle | in principle | in principle | yes | **estimate: seconds per frame** on the Pi 5 CPU for the small variants; MiDaS v2.1 Small (relative, much smaller) is 68 ms on the dev PC, unmeasured on the Pi | 0 | heavy | Absolute scale learned from datasets with other cameras and heights; accuracy on this head-mounted view unknown. The relative MiDaS result (§4) is a warning sign. Not recommended without a Pi benchmark |
| **E. Multizone time-of-flight** (ST VL53L5CX / VL53L8CX, 8 × 8 zones) | yes | yes | up to about 3.5-4 m indoors (**datasheet**, verify) | yes (measures surfaces, not boxes) | ~15-60 Hz, I2C, negligible CPU | low (breakout boards about USD 15-30, **verify**) | yes (I2C, 3.3 V; Python driver exists) | **Recommended hardware.** About 45-65° field (**datasheet**, verify), matching the walking corridor. Range drops in direct sunlight; small enough for glasses |
| **F. Single-point LiDAR** (Benewake TF-Luna / TFmini-S) | 0.2 m minimum (**datasheet**) | yes | yes, up to 8-12 m (**datasheet**) | one point only | negligible | low (about USD 20-40, **verify**) | yes (UART/I2C) | Very accurate along one line (about 2° beam): misses objects off-axis. Good as a "straight ahead" rangefinder |
| **G. Stereo depth camera** (Luxonis OAK-D Lite) | from about 0.4 m (**datasheet**) | yes | yes | yes | on-camera processing | about USD 150 (**verify**) | yes (USB 3, depthai) | Accurate but heavy, power-hungry and bulky for glasses |
| **H. Ultrasonic** (HC-SR04 style) | yes | yes | to about 4 m | yes | negligible | very low | yes (5 V echo pin needs a level shifter) | Wide cone (about 15°), poor on soft or angled surfaces; acceptable as a cheap obstacle cue, not for accurate metres |

## 4. Evidence from the depth study (relevant to option D)

On 600 held-out pedestrian-view photos (ROD hazard test split), the current MiDaS path rule fires
on 67 % of images with a precision of 0.30 when obstacles are present in 29 % of them:
**no better than chance**. The wall rule alone accounts for most activations. Details:
`BASIRA_FEATURE_TEST_RESULTS.md` §2. Relative monocular depth on this view did not separate
"obstacle ahead" from "no obstacle"; there is no reason to expect a metric version of the same
idea to work better without testing on the Pi.

## 5. Recommendation

1. **Hardware for metres: a multizone ToF sensor (option E)** mounted on the glasses next to the
   camera, fused with YOLO's direction: YOLO says *what* and *where*, the ToF zone under the box
   says *how far*. Add a single-point LiDAR (F) only if long straight-ahead range is needed.
2. **Software, at no cost: face-size distance (option C) for people**, as an experiment behind a
   flag, evaluated in the same physical validation. Use the highest practical detection resolution.
3. Keep option A (corrected calibration) for 4.2-5 m only; do not use B for metres.
4. Do not pursue D on the Pi without a Pi benchmark showing latency under 1 s and a pass in §6.

## 6. Hardware acceptance (held-out physical validation)

Before any metre is spoken:

* Targets: an adult standing, an adult seated, a chair, a door frame, a wall, a pole, a car
  (outdoors), at **0.5, 1, 1.5, 2, 3, 4, 5 m** (tape from the lens), straight ahead and at ±20°.
* Indoors (LED, warm light) and outdoors (shade and direct sun: ToF range drops).
* Partial visibility: target half outside the view; person with only the upper body visible.
* At least **10 readings per target × distance × condition**; split by session: thresholds fitted
  on session 1 only, reported on sessions 2-3.
* Gate: mean absolute relative error ≤ 15 % per distance bin; no error > 30 % below 2 m; the sensor
  never reports a distance for a target that is not there (empty corridor: 0 false readings in
  200); latency from frame to spoken distance ≤ 300 ms; detector FPS unchanged within 5 %.
* Report desktop and Pi numbers separately; keep the raw readings and frames.

Until this passes: direction-only speech, close-range (box share) and approach (box growth)
warnings, exactly as now.
