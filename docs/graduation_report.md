# BASIRA: detection upgrade for the graduation demonstration

Technical report, December 2026. Each number is labelled with where it was measured:

| Label | Meaning |
|---|---|
| **PC** | Development PC (Windows, NVIDIA GPU, PyTorch). Accuracy carries over to the Pi's NCNN models approximately; **speed does not carry over at all**. |
| **SCRIPTED** | Repeatable software test with hand-written model outputs. It measures decision logic only. |
| **PI** | Measured on the Raspberry Pi 5. **None yet for this upgrade**; see §6. |

BASIRA is a prototype aid. It has not been validated for independent navigation, and it never
reports a path as safe.

## 1. Summary

| Area | Before | After | Evidence |
|---|---|---|---|
| Near-hazard recall, clean images, 416 px | YOLO11n 72.7 % | YOLO11s 79.3 % (+6.6 points). 11n stays the default | PC, 1,000 held-out COCO images |
| The same under low light / motion blur / distance / occlusion | 68.0 / 60.1 / 72.1 / 27.8 % | 74.1 / 67.9 / 83.2 / 39.5 % | PC |
| Repeated announcements: class flicker, boundary jitter, duplicate boxes | 2 / 2 / 2 | 1 / 1 / 1 | SCRIPTED, old vs new code |
| Second critical hazard at the same moment | not announced | announced at 0.0 s (no cooldown) | SCRIPTED |
| Approaching car (box 3 % → 25 % of the view in 1.6 s) | no approach warning | "Caution! Car approaching ahead" at 0.53 s | SCRIPTED |
| Stairs, cones, bins, trees… (not COCO classes) | not detectable | experimental specialist: 8 of 11 classes pass the held-out gate (stairs P 0.84 / R 0.78). Poles, guard rails and manholes fail and are never spoken | PC |
| "Nothing detected" message | Arabic said there were no obstacles | both languages: "…does not mean the path is clear" | code |
| Demonstration view | none | live diagnostics panel, honest LIVE / RECORDED badge | LIVE on the PC backend |
| Pi speed of 11s and of the specialist | — | **not measured** | PI pending |

## 2. Detector model: YOLO11n vs YOLO11s (Phase A)

The data was 2,000 COCO val2017 images. 1,000 were used to choose the confidence threshold (hazard precision ≥ 0.85); the other 1,000 are reported here. The input was squashed to 416 px. A detection matches a ground-truth object when the class is the same and IoU ≥ 0.5. "Near" means objects covering at least 5 % of the frame. Full tables are in `benchmarks/results/accuracy_11n_vs_11s_x86/accuracy_summary.md`.

| Model, 416 px | mAP50 | Hazard precision | Hazard recall | Near-hazard recall | False positives per image |
|---|---|---|---|---|---|
| YOLO11n (deployed) | 0.456 | 0.865 | 0.402 | 0.727 | 0.22 |
| YOLO11s | 0.552 | 0.870 | 0.489 | 0.793 | 0.25 |

![Near-hazard recall](report/figures/graduation/fig1_near_hazard_recall_11n_vs_11s.png)

**Decision:** YOLO11s is more accurate at no cost in precision. However, it has about 3× the compute (21.5 vs 6.5 GFLOPs, Ultralytics figures at 640 px), and its Pi latency has not been measured. Under the brief's rule it is a **candidate**, not a replacement. It is adopted only if the Pi measures a median ≤ 100 ms and p95 ≤ 130 ms (§6). YOLO11n remains deployed and unchanged.

**What fails:** small, distant and occluded objects. Occluded near-hazard recall is 27.8 % for 11n and 39.5 % for 11s. Bags (backpack, handbag, suitcase) have recall of 4–25 % and must be treated as not detected.

## 3. Temporal reliability (Phase B)

New code: `src/basira/perception/tracking.py`, wired into `detector.py`.

- **Tracking.** Objects are associated across frames by IoU. The class label is a vote over recent frames, biased towards the more dangerous class, so flicker between car and truck does not announce twice.
- **Duplicates.** Overlapping boxes of different classes on one object (e.g. car and truck) become one track and one announcement.
- **Direction.** Hysteresis at the left/ahead/right borders stops an object standing on a border from being announced twice.
- **Approach.** Time to contact is computed from box-area growth (d ln A / dt = 2 / TTC). This is a time, never a distance in metres. It applies to people, vehicles and dogs in the walking corridor.
- **Critical alerts.** Danger warnings bypass the per-label cooldown. A second critical hazard is announced immediately, never hidden behind the first.

Comparison: `scripts/evaluation/compare_pipelines.py` loads the **old** detector from git commit `c44a260` and runs both versions on identical sequences at the Pi's frame interval (0.132 s).

![Old vs new pipeline](report/figures/graduation/fig2_pipeline_repeats_old_vs_new.png)

**What still fails (SCRIPTED):** a chair that the model re-reads as a person is still announced as a person. The tracker does not override the model when it changes its mind about a class. One-frame false positives are suppressed by both versions. The approach thresholds (2.5 s, 1.3× growth, 0.4 s span) come from geometry, not field data.

## 4. Hazard specialist: stairs, poles, floor hazards (Phases A and C)

COCO has no stairs, poles, curbs or manholes, so the deployed model cannot report them. We trained a **separate** YOLO11n
(`models/hazard/hazard_yolo11n_416.pt`) on the ROD obstacle dataset (MIT licence, 24,326 images). The COCO model was never
retrained, so it cannot have forgotten anything. On the glasses the specialist runs every second frame, after the COCO alerts have been decided.

**ROD's published split leaks.** We found that 17.1 % of its test images and 16.0 % of its validation images are augmented
copies of training photos. Counting any related image (same photo, video, recording session, or near-identical pixels by
64-bit dHash), the overlap is 35.1 % and 32.9 %. Scores on the published split would be inflated. We re-split the data into
13,795 groups with no overlap: 18,244 train, 2,433 validation and 3,649 test images (seed 20261203,
`scripts/models/prepare_hazard_dataset.py`).

![ROD leakage](report/figures/graduation/fig3_rod_split_leakage.png)

**Gate.** The operating confidence is chosen on validation as the highest recall with precision ≥ 0.80. A class may then be
spoken only if, on the **test** split, precision ≥ 0.75, recall ≥ 0.5 and there are at least 30 objects. Gated classes are
spoken as "Possible …" and never trigger the danger or approach rules. Classes that fail are still drawn in the
diagnostics view as experimental, but are never spoken.

**Results (PC, held-out test split, 3,649 images, confidence 0.35 chosen on validation).** Full tables are in
`benchmarks/results/hazard_x86/hazard_eval.md`. ROD labels are incomplete per source, so precision is a lower bound.

| Class | Test objects | Precision | Recall | Recall, low light | Recall, blur | Spoken? |
|---|---|---|---|---|---|---|
| stairs | 254 | 0.84 | 0.78 | 0.62 | 0.57 | yes, "Possible stairs" |
| trash bin | 231 | 0.89 | 0.91 | 0.84 | 0.79 | yes |
| traffic cone | 141 | 0.89 | 0.96 | 0.94 | 0.92 | yes |
| traffic barrel | 84 | 1.00 | 0.77 | 0.76 | 0.81 | yes |
| plant pot | 91 | 0.99 | 0.92 | 0.56 | 0.80 | yes |
| electrical box | 77 | 0.95 | 0.92 | 0.91 | 0.86 | yes |
| bicycle rack | 37 | 0.87 | 0.92 | 0.62 | 0.30 | yes |
| tree | 310 | 0.83 | 0.81 | 0.53 | 0.34 | yes |
| **pole** | 92 | 0.55 | 0.39 | 0.23 | 0.12 | **no: unreliable** |
| **guard rail** | 237 | 0.68 | 0.28 | 0.24 | 0.08 | **no: unreliable** |
| **manhole** | 375 | 0.41 | 0.04 | 0.03 | 0.00 | **no: unreliable** |

![Hazard specialist per class](report/figures/graduation/fig4_hazard_specialist_per_class.png)

**Limitations, recorded as such:**

- **Poles, guard rails and manholes are not reliably detected.** The model finds 4 % of manholes. These classes are never spoken.
- **Recall falls under motion blur.** For trees it drops from 0.81 to 0.34, and for stairs from 0.78 to 0.57.
- **Stairs** at recall 0.78 means roughly one staircase in five is missed, even in clean photographs.
- **Floor-level changes other than stairs**, such as curbs and steps, are not in ROD, so they remain undetectable.

For comparison, the two COCO models on the same ROD test images (people, vehicles, dogs, benches, chairs and hydrants
only; recall at confidence 0.40): YOLO11n 0.62, 0.62 and 0.47; YOLO11s 0.67, 0.67 and 0.54 (clean, low light, motion blur). This repeats
§2's ranking on street-level photographs that COCO's training never saw.

![COCO models on ROD](report/figures/graduation/fig5_coco_models_on_rod.png)

Training: 50 epochs, 416 px, batch 48, from a **copy** of yolo11n.pt. The base weights' sha256 is unchanged
(`models/hazard/hazard_yolo11n_416.train.json`). Validation P/R at the operating point: 0.857 / 0.635.
The specialist's cost on the Pi (every second frame) is **not measured** (§6).

## 5. Demonstration view and voice (Phases E and F)

The app has a new section, **Demonstration view → Show diagnostics**. It polls `GET /diagnostics` once a second
(token-protected) and shows:

- **Source badge.** This is derived from the camera adapter actually in use: LIVE (CSI/USB camera), RECORDED (video file), SIMULATED, UNVERIFIED (MJPEG stream) or UNKNOWN. Data older than 2 s is marked stale.
- **Boxes.** These come from the last processed frame, with class, confidence and track ID. Experimental boxes are dashed. No video is sent to the phone, and nothing is animated or interpolated.
- **Warnings.** Each one shows its risk level and the **rule that fired** (in the form "box covers N % of the view (rule: >= T % for <priority> objects)").
- **Measurements.** Model, input size, measured FPS and frame latency, with the 100/130 ms gate shown as "met" or "NOT met". Temperature reads "not measured" when it is unavailable.
- **Voice assistant.** The last question, the answer and the timings.

Voice: "What can you see in front of me?" is answered only from confirmed (tracked) detections, e.g. "I can detect two
people and a chair." Experimental classes are added as "Possibly also stairs…". With no detections, the answer is "I don't
detect any objects I know. That does not mean the path is clear." A danger warning is spoken even while a question is
being recorded (`tests/test_voice_assistant.py::test_danger_alert_is_spoken_while_a_question_is_being_recorded`).

## 6. Raspberry Pi measurements: incomplete

Claude has no access to the Pi, so **every Pi number for this upgrade is still to be measured**. One script collects all of them
without installing or upgrading anything, and it backs up the deployed model first:

```bash
# On the PC: copy the candidates (models/ is outside the app release)
scp models/yolo11s.pt                      mohaned@<pi>:~/basira/models/
scp models/hazard/hazard_yolo11n_416.pt models/hazard/hazard_classes.json  mohaned@<pi>:~/basira/models/hazard/
# optional, for accuracy on the Pi: the hazard test split
scp -r datasets/basira_hazard/{test,manifest.json,coco_overlap_test.json}   mohaned@<pi>:~/basira/eval/basira_hazard/
# deploy the code of this upgrade as usual (deploy_pi.sh or the archive route)

# On the Pi
sudo systemctl stop basira
bash ~/basira/app/scripts/deploy/run_graduation_benchmark.sh
sudo systemctl start basira
# copy the printed results folder back to benchmarks/results/pi5_graduation/ and re-run make_charts.py
```

| Measurement | Status |
|---|---|
| Model-only latency p50/p95, CPU, RAM, temperature: 11n, 11s, specialist | PI pending (step 3) |
| Whole pipeline per frame, flat out and at the live rate; gate median ≤ 100 ms, p95 ≤ 130 ms | PI pending (step 4) |
| Accuracy of the NCNN models on the same images as the PC | PI pending (step 5) |
| Alert raised → audio starts | PI pending (step 6) |
| 30-minute CSI camera soak with throttling flags | PI pending (step 7) |
| Bluetooth speaker delay | not measured, no script |
| Hailo accelerator | not installed, not attempted |
| Field footage: per-class P/R, critical FNR, false warnings/minute, alert latency | not started (`scripts/evaluation/field_dataset.py`) |

The script's PC smoke run of the whole pipeline (11.4 ms median per frame) ran on a GPU and **says nothing about the Pi**.

## 7. Hardware limits and remaining risks

- COCO and ROD are photographs, not head-mounted footage. Field accuracy is unknown until §6's field dataset exists.
- The camera sees about 66° horizontally and nothing close to the feet. A curb or drop in front of the shoes is not in view.
- No depth in metres. Monocular depth (MiDaS) gave a 61 % false-obstacle rate and stays off.
- Doors, walls, curbs and holes remain undetectable.
- The 11n deployed model's measured standalone speed on the Pi is about 36 ms (28 FPS, user-reported). The live rate is capped by the 0.132 s detection interval, not by the model.

## 8. Deployment and rollback

- **Nothing changes by default.** YOLO11n NCNN at 416 px is still the model; `BASIRA_HAZARD_MODEL` is unset, so the specialist is off.
- **Enable the specialist (after the Pi benchmark):** add
  `BASIRA_HAZARD_MODEL=models/exported/hazard/hazard_yolo11n_416_ncnn_model` to `~/basira/.env`, then run `sudo systemctl restart basira`.
- **Rollback:** remove that line and restart. The benchmark script also stores a copy of the deployed model with its sha256 under
  `~/basira/backups/models_<stamp>/`. To restore it: `cp -a ~/basira/backups/models_<stamp>/yolo11n ~/basira/models/exported/`.
  Code rollback uses the release backup that `deploy_pi.sh` makes before each deploy.
- **Regression tests (PC):** 774 Python tests pass and 4 are skipped. Five fail because of this PC's environment, unchanged from before this work: the NCNN DLL is blocked by Windows (3 tests), ONNX vs TFLite (1), and an Ultralytics thread reset (1). All 58 mobile tests pass.

## 9. Reproducing every figure

```bash
python scripts/evaluation/evaluate_accuracy.py ...          # §2 (command in accuracy_summary.md)
python scripts/evaluation/compare_pipelines.py              # §3
python scripts/models/fetch_rod.py && python scripts/models/prepare_hazard_dataset.py
python scripts/models/train_hazard.py --epochs 50 --batch 48 --patience 12
python scripts/models/evaluate_hazard.py --model models/hazard/hazard_yolo11n_416.pt \
    --coco-models models/yolo11n.pt models/yolo11s.pt --device cuda \
    --out benchmarks/results/hazard_x86 --report-out models/hazard/hazard_classes.json
python scripts/evaluation/make_charts.py                    # docs/report/figures/graduation/ (PNG + CSV each)
```

The demonstration checklist is in `docs/graduation_demo_checklist.md`.
