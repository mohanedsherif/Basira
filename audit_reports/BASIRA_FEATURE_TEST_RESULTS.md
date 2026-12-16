# BASIRA Phase 1: Feature Test Results

Date: 2026-12-16. Worktree `dev/basira-mobile-ocr`, branch `basira-mobile-ocr`, working tree
on top of `dfa6f68` (Phase 1 changes uncommitted).

**All results below were measured on the Windows development PC.** Nothing was run on the
Raspberry Pi. No figure here is a Pi measurement, and none shows that a feature is safe in use.

## 1. Test suites

| Suite | Command | Result |
|---|---|---|
| Python (Pi software) | `python -m pytest -q -rsfE -p no:cacheprovider tests` | **1185 passed, 4 failed, 5 skipped** (1194 collected, 6 min 25 s) |
| Cloud OCR backend | `cloud/ocr_backend/.venv/Scripts/python.exe -m pytest -q tests` | **82 passed** |
| Mobile app | `npm test` in `mobile/` | **114 passed, 0 failed** |

### 1.1 The 4 Python failures: Windows App Control, not Phase 1 code
All four fail with `ImportError: DLL load failed while importing ncnn: An Application Control
policy has blocked this file.` The dev PC's security policy blocks the NCNN DLL. The policy was
**not** changed. These tests must be run on the Pi.

| Test | Cause |
|---|---|
| `test_inference_integration.py::test_exported_model_matches_pytorch[yolo11n_224_ncnn_model]` | ncnn DLL blocked |
| `test_inference_integration.py::test_exported_model_matches_pytorch[yolo11n_320_ncnn_model]` | ncnn DLL blocked |
| `test_inference_integration.py::test_exported_model_matches_pytorch[yolo11n_416_ncnn_model]` | ncnn DLL blocked |
| `test_model_manager.py::test_thread_settings_survive_ultralytics_reset` | loads the 224 NCNN model; ncnn DLL blocked (confirmed by rerun) |

### 1.2 Fixed during the run
The first full run had a fifth failure, `test_pi_migration.py::test_full_turns_on_ocr_and_faces`.
It asserted the old `basira-full` default (`FACE_RECOGNITION=True`), and Phase 1 deliberately
changed that default to `false`. The test is now
`test_full_turns_on_ocr_but_keeps_faces_off_until_validated`. It passes.

### 1.3 Skipped (5, environment)
Unix sockets; Pi camera hardware; LiteRT (`ai_edge_litert` DLL blocked by the same App Control
policy); POSIX permissions; Vosk live-audio test (needs a recorded WAV).

### 1.4 New and changed tests
| File | Tests | Covers |
|---|---|---|
| `tests/test_face_identity.py` (new) | 22 | identity per track; two people in one direction; crossing; id swap; stranger in a named person's place; unknown and ambiguous faces; late/slow/stale results; contradiction; offline |
| `tests/test_depth_freshness.py` (new) | 12 | source-frame age; stale maps never spoken; each map checked once; suppression by the map's own boxes; one job at a time; fusion age limit |
| `tests/test_language_segments.py` (new) | 18 | Arabic/English/mixed segmentation; digits, punctuation, harakat; word-boundary cut; truncation notice; capture-count config check |
| `cloud/ocr_backend/tests/test_language_responses.py` (new) | 19 | Arabic, English, mixed, handwritten (neat, partial, illegible), no text, whitespace, malformed, over-long; model's language label not trusted |
| `tests/test_clothing_lab.py` (new) | 14 | white-balance guard, LAB classification, background rejection, dim-scene abstention |
| `tests/test_calibration_tool.py` (new) | 10 | whole-body check, edge margin, pinhole spread, model identity, evidence files |
| `tests/test_detector_logic.py` | 2 replaced by 1 | identity needs a confirmed track, not a direction; depth fusion uses `DepthResult` |
| `tests/test_cloud_ocr.py` | 1 changed | a mixed line is now two spans (`مخرج`→ar, `Exit`→en); the old assertion encoded the defect |
| `tests/test_mobile_ocr.py` | 1 changed | spoken-text cap ends at a word boundary, then the notice |
| `tests/test_pi_migration.py` | 1 changed | see §1.2 |

Mutation check (face identity): disabling the overlap reset makes 2 tests fail. Disabling the
epoch reset makes 5 fail. The tests are not vacuous.

## 2. Depth obstacle rule (Task 2 investigation)

Script: `scripts/evaluation/evaluate_depth_obstacles.py`. Results:
`benchmarks/results/depth_obstacles_rod/depth_obstacle_rules.json`. Model `midas_v21_small_256.onnx`.
Data: ROD hazard split, 600 tuning (val) and 600 held-out (test) images. Proxy label: a labelled
hazard with its centre x in 0.25–0.75 and its bottom edge below 0.6 of the image height.

Limits: ROD labels only its own hazard classes. People, walls and furniture are unlabelled, so
false activation is an **upper bound** and precision a **lower bound**. These are still phone
photos, not head-mounted walking footage, and there is no temporal confirmation.

Held-out test split (174 positives, 426 negatives; prevalence 0.29):

| Rule | Fires on | Recall | Precision (≥) | False activation (≤) |
|---|---|---|---|---|
| Current runtime rule (wall OR row outlier) | 67.0 % | 0.695 | 0.301 | 0.660 |
| Wall rule only | 63.5 % | 0.661 | 0.302 | 0.624 |
| Row-outlier rule only | 14.3 % | 0.098 | 0.198 | 0.162 |
| Candidate floor profile (tuned on val: margin 0.5, near 0.9) | 12.5 % | 0.155 | 0.360 | 0.113 |

On the tuning split the current rule's false activation was 0.61, matching the audit's 61 %.
The current rule's precision equals prevalence, so it is no better than chance. The candidate
rule fires less but misses 85 % of obstacles. **The runtime rule was not replaced, and depth
stays off.**

## 3. Clothing colour (Task 4 comparison)

Script: `scripts/evaluation/evaluate_clothing_color.py`. Results:
`benchmarks/results/clothing_color/clothing_methods_seed2.json` (held-out seed 2; thresholds
were set on a different seed). The images are **synthetic**: rendered people with 4 illuminants,
5 backgrounds, 2 exposures, shadows, 2 poses, stripes and two-person scenes. Both methods saw the
same images.

| Measure | hsv (before) | lab (after) |
|---|---|---|
| Precision of spoken colours (share 0.55) | 0.578 | 0.623 |
| Precision / claim rate at share 0.85 | 0.599 / 0.345 | 0.682 / 0.505 |
| Wrong claims, share of all regions | 0.291 | 0.253 |
| Patterned shirt given one colour | 0.312 | 0.275 |
| Other person's colour (of 108 two-person scenes) | 4 | 2 |
| Warm indoor light precision | 0.555 | 0.548 |
| Time per person (dev PC) | 0.62 ms | 2.64 ms |

Neither method reaches the 90 % precision gate. Synthetic results do not replace real Pi frames.
Clothing colour stays off.

## 4. OCR

* All language-handling tests pass (§1.4). No real recognition was run, and there were no paid
  calls.
* Model documentation check (2026-12-16): `gpt-6-luna` supports image input, `v1/responses`
  and Structured Outputs (`json_schema`, `strict: true`), which is the shape the backend uses. The
  image-token multiplier for this model is not documented. The cost estimate (about $0.0013 per
  reading, about $0.15–0.20 per 100 readings) therefore assumes 1.2 and is a bound, not a
  measurement.
* Not tested: how Piper's Arabic voice reads ASCII digits inside Arabic spans. Someone has to
  listen to it on the Pi.

## 5. Calibration tool (Task 6 corrections)

10 new tests pass. No calibration was run: it needs the Pi camera and a person at measured
distances. The calibration from the earlier attempt is not used because it **failed
validation** (127 % held-out error). Files written before the `model` field existed are still
read (backward compatible). The detector cannot check them against the running model, so it
prints a warning once. (Correction, Phase 2 review: an earlier version of this paragraph said
the missing `model` field caused the rejection. That was wrong.)

## 6. Not measured (required on the Pi)

Detector FPS and latency with each feature on vs off; MiDaS run time and map age; LAB clothing
cost; face recognition time; temperature. Face FAR/FRR, real clothing precision, real OCR
accuracy, walking-footage depth precision/recall. See `PI_FEATURE_VALIDATION_PLAN.md`.

## 7. Regression scope covered by the suites above

YOLO detection logic and the warning path, the camera adapter (IMX708 hardware test skipped on
Windows), Piper EN/AR voice routing, pairing and auth, the live-preview code paths, voice
recording, the OCR job/claim architecture and danger priority are all covered by existing tests,
and those tests pass. Bluetooth audio and live preview frame rates can be checked only on the Pi
and phone.
