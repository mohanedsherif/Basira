# BASIRA — changelog

## 2026-12-04 — P0: event-based alerts instead of timer repeats

Base: `d7f57cc` on `basira-phase1-safety-fixes`. Uncommitted at time of writing.
Tests: 814 passed / 0 failed / 4 skipped (Windows). Pi tested: no. Human audio tested: no.

| File | Change |
|---|---|
| `src/basira/perception/alert_policy.py` | NEW. Per-track alert state: announce once, re-announce on change; close-range hysteresis and escalation; approach episodes; 3 s re-association of lost tracks; bounded memory (64); counters for diagnostics. |
| `src/basira/perception/detector.py` | Uses the policy when `Config.EVENT_ALERTS`; legacy timer path moved unchanged into `_announce_legacy`; shared `_speak_object`; `alert_policy` block in `/diagnostics`. |
| `src/basira/config.py` | `EVENT_ALERTS` (`BASIRA_EVENT_ALERTS`, default on), `DANGER_REMINDER_SECONDS` (`BASIRA_DANGER_REMINDER_SECONDS`, default 0) and provisional policy constants. |
| `tests/test_alert_policy.py` | NEW. 33 fake-clock tests, A01–A15 plus rollback, diagnostics, memory bound. |
| `tests/test_detection_sequences.py` | Comment only: a side change is news once it has settled. |
| `scripts/evaluation/alert_repeat_check.py` | NEW. Read-only Pi stationary check via `GET /diagnostics`; token never printed. |
| `docs/alert_policy.md` | NEW. State machine, terms, safety trade-offs, limitations. |

Behaviour change the user will notice: a still person/object is said once; "to your left/right"
updates now happen when an object settles on a new side (before: only moving *into* the path
was announced).

### Rollback

No restart-free option: both need a service restart.

1. Config only (keeps the code): add `BASIRA_EVENT_ALERTS=0` to `~/basira/.env`, then
   `sudo systemctl restart basira.service` and check `curl -s http://127.0.0.1:8765/health`.
   `/diagnostics` → `alert_policy.mode` shows `legacy timers`.
2. Code: on the dev PC `git checkout d7f57cc -- src/basira/perception/detector.py src/basira/config.py`
   and delete the new files; on the Pi reinstall the previous release with the existing
   `install_release.sh` backup flow.

## 2026-12-05 — Full-view camera mode, distance from lens data, spoken distance updates

Base: `693b235`. Pi tested: not yet. Human audio tested: not yet.

Evidence that led to it (user's Pi, `rpicam-hello --list-cameras`): camera is `imx708` (normal
lens, 4.74 mm). libcamera picked the 1536x864 mode, a centre CROP `(768, 432)/3072x1728`: the
glasses saw about 38 x 29 degrees instead of 54 x 42. A three-point tape calibration was rejected
(16.9 % error; the readings were consistent with marks measured from the wrong point).

| File | Change |
|---|---|
| `src/basira/config.py` | `CAMERA_SENSOR_SIZE` (`BASIRA_CAMERA_SENSOR_SIZE`, validated); `DISTANCE_CHANGE_M` 1.0, `DISTANCE_CHANGE_SHARE` 0.25, `DISTANCE_DWELL_SECONDS` 0.6 (provisional). |
| `config/profiles/pi.env` | `BASIRA_CAMERA_SENSOR_SIZE=2304x1296` (whole sensor, binned). |
| `src/basira/camera/sources.py` | Picamera2 gets `sensor={"output_size": ...}`; reads back the sensor mode and `ScalerCrop` into `camera.optics`; `parse_size`. |
| `src/basira/perception/distance.py` | `LENS_SPECS` (Camera Module 3 datasheet), `spec_focal_ratio`, `field_of_view`, `check_spec_calibration` (method `spec`: ratio calculated, >= 1 tape check, mean error <= 15 %); calibration records `method` and `scaler_crop`; `matches()`. |
| `src/basira/tools/calibrate.py` | `--spec` mode; waits for the camera before asking; prints "Measuring..." and the lens-data estimate per distance; says why a person could not be measured. |
| `src/basira/perception/alert_policy.py` | New descriptive event `distance`: re-announce when the estimate changed by >= 1 m AND >= 25 % for 0.6 s, at most once per 4 s per object. |
| `src/basira/perception/detector.py` | Metres off (logged) when the camera's sensor area differs from the calibrated one; `distance` block in `/diagnostics`; distance passed to the policy. |
| `tests/test_spec_distance.py`, `tests/fake_picamera2.py` | NEW tests (25); fake camera models the IMX708 modes and `ScalerCrop`. |

Safety trade-off: the wider view makes every box smaller, so the box-share "very close" rule
(>= 30 % / 40 % of the view) fires at a closer real distance than before. Estimated from the lens
data (not measured): a person at about 1.9 m instead of about 2.9 m; a chair at about 1.2 m.
Must be checked on the Pi before relying on it.

### Rollback

* Camera mode only: add `BASIRA_CAMERA_SENSOR_SIZE=` (empty) to `~/basira/.env`, restart.
  A spec calibration made in the full mode then switches itself off (sensor area differs).
* Metres only: `BASIRA_DISTANCE_MODE=off` in `~/basira/.env`, restart.
* Code: reinstall the previous release from `~/basira/backups/`.

## 2026-12-05 — Distance model trained on real data (KITTI)

Asked by the user: metres from a model trained on real data. After `d4e5023`.

| File | Change |
|---|---|
| `scripts/models/train_distance_model.py` | NEW. Trains per-class effective box height (pinhole) on KITTI labels + calibration (laser-measured depth); leave-one-recording-day-out evaluation; pass rule median <= 15 % and >= 80 % within 25 %. |
| `models/distance/distance_model.json` | NEW, trained: person H 1.830 m (held-out median error 5.1 %), car 1.704 m (6.1 %); truck failed (26.5 %) and is excluded. |
| `src/basira/perception/distance.py` | `load_distance_model`, `model_distance`. |
| `src/basira/perception/detector.py` | Without a validated tape calibration, metres = trained model + lens data of the running camera; `distance.mode` in status/diagnostics names the source. |
| `src/basira/speech/voice.py` | Distance sentences cacheable when the model is present (3.5–8 m added). |
| `scripts/deploy/build_release.py` | Ships `distance/distance_model.json` (required, both editions). |
| `docs/distance_model.md` | NEW. Data, method, evaluation, limits. |
| tests | 8 new tests in `test_spec_distance.py`; voice cache test split into with/without model. |

Not verified on the glasses. Rollback: `BASIRA_DISTANCE_MODE=off` in `~/basira/.env`, restart.

## 2026-12-05 — Omi Glass as a camera (Bluetooth LE)

Asked by the user ("start implement omi"); Omi use accepted by Omi's CEO. Device type was not
confirmed, so Omi Glass (camera) was assumed. Protocol from the open-source firmware 2.3.2.

| File | Change |
|---|---|
| `src/basira/camera/omi.py` | NEW. `OmiPhotoAssembler` (pieces → JPEG, drops photos with gaps), `BleakOmiTransport` (bleak, own asyncio thread), `OmiGlassCamera` (one photo at a time, rotation from the orientation byte, battery, measured transfer time and rate). |
| `src/basira/camera/frames.py` | `_publish(frame, captured_at=None)`: Omi frames are stamped at their first piece, so the stale-frame rule sees the transfer delay. |
| `src/basira/camera/sources.py` | `omi` backend; `source_mode` reports LIVE / omi-glass. |
| `src/basira/config.py` | `BASIRA_OMI_ADDRESS`, `_NAME`, `_CONNECT_TIMEOUT`, `_PHOTO_TIMEOUT`; validation accepts `omi`. |
| `src/basira/control/controller.py` | `/status` `camera.link`: device, battery, photos/s, last transfer ms, too-old flag. |
| `src/basira/perception/detector.py` | A camera with `distance_supported = False` (Omi) never gets metres, not even from an IMX708 tape calibration. |
| `src/basira/tools/omi_check.py` | NEW. `--scan`; `--photos N --save x.jpg` prints measured figures only. |
| `docs/omi_glass.md`, `.env.example` | NEW guide (Pi steps, rollback, limits); settings. |
| tests | `tests/test_omi_camera.py` (22, fake glasses that send pieces as the firmware does); 1 in `test_spec_distance.py`. |

Not verified with real glasses or on the Pi. `bleak` is not in the pinned Pi lock files (manual install).
Not built: Omi microphone (Opus) for voice commands, Omi button.
