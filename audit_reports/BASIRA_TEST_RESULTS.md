# BASIRA — test results

## 2026-12-04 — P0 event alerts (Windows dev PC only)

Platform: Windows 11, `.venv` Python, repo HEAD `d7f57cc` + uncommitted P0 change.
Pi tested: **no**. Human audio tested: **no**.

| Command | Result |
|---|---|
| `.venv/Scripts/python.exe -m pytest -q` (baseline, before any edit) | 781 passed, 4 skipped, 0 failed (5 min 21 s) |
| `.venv/Scripts/python.exe -m pytest -q` (after) | **814 passed, 4 skipped, 0 failed** (5 min 10 s) |
| `BASIRA_EVENT_ALERTS=0 pytest -q tests/test_detector_logic.py tests/test_detection_sequences.py tests/test_e2e_simulation.py` | 79 passed (legacy rollback path) |
| `pytest -q tests/test_alert_policy.py` | 33 passed |

No linter or type checker is configured in `pyproject.toml`; none was run.

### Before/after trace (fake clock, 7.6 Hz frames, 60 s, nothing changes)

| Scene | Before | After |
|---|---|---|
| Still person, box 45 % | 8 × danger | 1 × danger |
| Still person, far | 8 × "Someone is ahead of you" | 1 |
| 2nd person appears ahead | not announced | announced |

### Acceptance matrix A01–A17 (automated, synthetic sequences)

| ID | Test(s) in `tests/test_alert_policy.py` | Result |
|---|---|---|
| A01 | `test_A01_new_person_is_announced_once` | pass |
| A02 | `test_A02_still_far_person_…` (60 s, 120 s), `test_A02_still_close_person_is_warned_once_in_60_s` | pass |
| A03 | `test_A03_box_jitter_gives_no_chatter` | pass |
| A04 | `test_A04_share_hovering_at_the_threshold_is_one_alert`, `test_A04_one_low_frame_…`, `test_leaving_close_range_then_coming_back_is_a_new_alert` | pass |
| A05/A06 | `test_A05_A06_settling_on_a_new_side_is_one_update` (left, right), `test_brief_drift_to_the_side_is_not_news` | pass |
| A07 | `test_A07_fast_approach_is_warned_then_close_range`, `test_repeated_approach_needs_a_new_episode` | pass |
| A08 | `test_A08_second_person_on_the_same_side_is_announced` | pass |
| A09 | `test_A09_short_miss_is_not_a_new_person` | pass |
| A10 | `test_A10_person_gone_long_enough_is_announced_on_return` | pass |
| A11 | `test_A11_track_recreated_after_a_longer_miss_…`, `test_reassociation_never_takes_state_from_a_person_still_in_view` | pass |
| A12 | `test_A12_head_pan_gives_at_most_one_update_per_person` | pass (bounded, not solved; see limitations) |
| A13 | `test_A13_person_dog_flicker_does_not_ping_pong`, `test_A13_class_that_settles_…` | pass (stops ping-pong; detector accuracy unmeasured) |
| A14 | `test_A14_new_close_hazard_gets_through_…`, `test_A14_second_close_person_is_warned_too` | pass |
| A15 | `test_A15_close_person_growing_markedly_is_warned_again`, `test_A15_optional_reminder_…` | pass |
| A16 | existing `test_lost_camera_is_announced_and_repeated` etc. (unchanged code) | pass |
| A17 | existing mute tests in `test_voice_pipeline.py` (unchanged code) | pass |

### Not done / still required

* Pi: 60 s stationary run with `scripts/evaluation/alert_repeat_check.py`, then controlled
  lateral move, approach, leave/re-enter. **Not run.**
* Human listening on the JBL for the single danger alert and for the escalation alert. **Not done.**
* Thresholds are provisional; not fitted to recorded Pi footage (none exists in the repo).

## 2026-12-04 23:33 — Pi install of 07e46d1 (run by the user, output pasted)

| Step | Result |
|---|---|
| `sha256sum -c`, `install_release.sh --check` | OK; first check FAILED only because basira.service was running; after `systemctl stop basira` → `inactive`, preflight passed |
| `install_release.sh --install` | backup `~/basira/backups/20261204_233341` (previous app 644541e, .env copy, SOS DB integrity ok, 1 model file); manifests match |
| `release-tool.sh --start` | HEALTHY: active and answering for 20 s |
| `/diagnostics` `alert_policy.mode` | `event` |
| `alert_repeat_check.py --seconds 60` | **INCONCLUSIVE** (script said PASS; that was a script flaw): 0 alerts in the window and `tracked_objects: 0` at the end, so no object was being detected for most of the run. Counters were totals since start (close_new 2, describe_new 1 before the run). Script fixed to report in-view share and per-run deltas. |

Pi live verified: install + service health + event mode only. Stationary P0 behaviour: not yet. Human audio: not yet.

## 2026-12-05 — Pi: YOLO11s 416 NCNN trial (run by the user, output pasted)

* Live check before the switch (YOLO11n 416): chair 0.73/0.67 confirmed, "Chair, ahead" said once; tv 0.84
  (low priority, not spoken by design); person close alerts said. Headset audio heard by the user.
* `yolo11s.pt` copied (sha256 85a76fe8…d502d5 matches PC) and exported on the Pi to
  `~/basira/models/exported/yolo11s/yolo11s_416_ncnn_model`. Ultralytics auto-installed `pnnx`
  into `~/basira/venv` during export (unplanned change to the venv).
* Switch: `BASIRA_MODEL_PATH` line in `~/basira/.env`; backup `~/basira/.env.bak_before_yolo11s`.
  Rollback: `cp -p ~/basira/.env.bak_before_yolo11s ~/basira/.env && sudo systemctl restart basira`.

| Metric (service log, live CSI) | YOLO11n 416 (02:07) | YOLO11s 416 (03:10) |
|---|---|---|
| Inference median / p95 | 44.3 / 47.4 ms | 83.5 / 86.7 ms |
| End-to-end median / p95 | 61.6 / 77.3 ms | 97.1 / 116.8 ms |
| Inference FPS (capped by the inference interval) | 7.3 | 7.4 |
| Temp / throttled | 47.4 C / no | 59.5 C / no |
| RSS | 600.6 MB | 663.5 MB |

Confirmed: status log 03:11 shows `Model: yolo11s_416_ncnn_model  Backend: ncnn  Input: 416`.
Not yet verified: a
long soak for heat, and live detection quality with yolo11s.

### 2026-12-05 ~03:15 — YOLO11s, photos shown to the camera (user-run)

Scene: photos held in front of the camera (not a real room), so not comparable with the YOLO11n
chair/person/tv run. Confirmed detections: dog 0.47–0.88, truck 0.56–0.79, car 0.62–0.86, laptop 0.76,
bus 0.56 (unconfirmed), tv 0.53–0.58 (unconfirmed). One dog→cow→dog label flip was spoken twice.
About 30 alerts logged in 20 s: every new box of a class (several cars/dogs per photo, new tracks
on each photo change) is announced separately. Open design issue: group same-class announcements.

## 2026-12-05 — Full-view camera mode + spec distance (Windows dev PC only)

| Command | Result |
|---|---|
| `pytest -q tests/test_spec_distance.py` | 25 passed |
| `pytest -q` (full) | **839 passed, 4 skipped, 0 failed** (5 min 09 s) |

Proven here: lens arithmetic (imx708: full mode focal ratio 1.306, 54.1 x 41.9 deg; 1536x864 crop
1.959, 37.6 x 28.6 deg), spec-check gating (<= 15 %), sensor-area veto, sensor mode passed to a
signature-checked fake Picamera2, distance updates (said once; >= 1 m and >= 25 % for 0.6 s; no
chatter from 0.5 m jitter). Not proven: that real libcamera reports ScalerCrop as modelled, that
spoken metres are right on the glasses, CPU cost of the 2304x1296 mode. Pi tested: no.

## 2026-12-05 — Trained distance model (Windows dev PC only)

* Pi tape check before this (user-run, `calibrate --spec --distances 3 4`, YOLO11s, 2304x1296):
  3 m → box 0.428 (lens data 5.34 m), 4 m → 0.208 (11.01 m), mean error 126.7 %, rejected.
  Physically inconsistent for one standing person on the marks; cause not established.
* KITTI training (19,614 objects, 4 recording days, leave-one-day-out): person median error 5.1 %,
  96 % within 15 %; car 6.1 %, 90 %; truck 26.5 % → excluded.
* `pytest -q`: 846 passed, 1 failed (`test_no_distance_phrases_without_calibration`, expected
  after the model was added; test updated), 4 skipped; `tests/test_voice_pipeline.py` rerun: 61 passed.

## 2026-12-05 ~05:30 — Pi: release 112ff6b, metres switched on (user-run)

* Install 112ff6b: HEALTHY; camera `sensor mode (2304, 1296) | sensor area 3456x2592`.
* First `/diagnostics` showed `direction only`, `model_classes: []`: the `basira-core` profile sets
  `BASIRA_DISTANCE_MODE=off` on purpose ("never speak metres in core"). The user chose to enable
  metres: `BASIRA_DISTANCE_MODE=auto` in `~/basira/.env` (backup `.env.bak_before_distance_on`).
* After restart: `metric (trained model + lens data): car, person`, lens focal ratio 1.306.
* Not yet done: listening at tape-measured 2 / 3 / 4 m.
