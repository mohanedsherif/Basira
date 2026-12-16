# BASIRA: Distance — Physical Validation Procedure and Sensor Integration (Phase 2, Task 9)

Date: 2026-12-16. Status: **procedure only; nothing measured.** Spoken metres stay off
(`BASIRA_DISTANCE_MODE=off` in `config/profiles/basira-full.env`). No hardware was bought. The
options, ranges and the acceptance gate are in `BASIRA_DISTANCE_FEASIBILITY.md` (§3, §6); this
document adds the exact steps, and how a sensor would be wired in.

Labels: **measured** = recorded in this repository; **datasheet** = must be re-checked on the
manufacturer's current datasheet; **estimate** = reasoned, not measured.

## 1. What can and cannot be validated with the current camera

* Person-height ranging needs head **and** feet in view. With a level camera at about 1.6 m this is
  possible only beyond about **4.2 m** (geometry, `closest_whole_body_distance(1.6, 41.9)`).
  The walking-relevant range (0.5-3 m) cannot be validated by this method at all.
* The procedure below therefore validates the **corrected calibration tool at 4.5-6.5 m** (does
  the pinhole model hold on this camera, with the runtime model and preprocessing?) and measures
  the **monocular alternatives without full bodies** (face size, partial bodies) for comparison.
  Passing it would allow metres for whole people beyond 4.2 m only, and only after your approval.

## 2. Session plan (user-run on the Pi; service stopped)

Materials: a 10 m tape, floor tape for marks, one adult of measured standing height (barefoot
height + shoe sole, to the nearest cm), a second adult for session 2-3, a chair, a door frame.

| Session | Place | Purpose |
|---|---|---|
| S1 | indoor corridor, LED light | fit / tune only |
| S2 | different room, warm light | report |
| S3 | outdoors, shade (and one run in direct sun) | report |

Never report on S1, never tune on S2-S3.

### 2.1 Mark the floor

Marks at 0.5, 1, 1.5, 2, 3, 4, 4.5, 5, 5.5, 6, 6.5 m from the **lens** (not the face of the
wearer), straight ahead, plus 2 m and 4 m at ±20° (tape a protractor line from the lens point).

### 2.2 Corrected calibration tool (whole bodies, 4.5-6.5 m)

```
sudo systemctl stop basira
cd ~/basira/app
# spec mode: focal ratio from the lens data; tape distances only CHECK it
~/basira/venv/bin/python -m basira.tools.calibrate --spec --person-height 1.75 \
    --distances 4.5 5.5 6.5 --camera-height 1.6
# fit mode on the same session, for comparison (needs 3+ distances)
~/basira/venv/bin/python -m basira.tools.calibrate --person-height 1.75 \
    --distances 4.5 5.5 6.5 --camera-height 1.6
```

Replace 1.75 and 1.6 with the measured person height and lens height. The tool:
uses `runtime_predict` (same model and squash as the service), refuses boxes within 4 % of the
top/bottom edge, refuses samples that disagree with the pinhole model by > 15 %
(`pinhole_spread`), and writes evidence to `RUNTIME_DIR/calibration_evidence/<time>/`
(annotated frame per distance, every accepted and rejected box with its reason).

Repeat in S2 and S3 with the same command. Copy every `calibration_evidence/<time>/` folder off the
Pi; that is the raw record.

**Do not** set `BASIRA_DISTANCE_MODE` to anything but `off` afterwards. A passing calibration is
recorded, not spoken, until you approve it after reading the report.

### 2.3 Monocular methods without a full body (measurement only)

At 0.5, 1, 1.5, 2, 3, 4 m, record 10 s of video per mark (`rpicam-vid -t 10s --width 640
--height 480 --framerate 30 --codec libav -o S2_face_2m.mp4`) for:

* the adult facing the camera (face-size method, option C);
* the adult turned 45° (face-size failure case);
* the adult with only the upper body in view (partial body);
* a chair and a door frame (class-height method, option B).

These clips are scored offline: the YuNet eye distance in pixels and the YOLO box height per
frame against the tape distance. No runtime code uses them.

### 2.4 Record per reading

`session, target, true_m, angle_deg, light, method, estimate_m, frame_file, rejected_reason`.
Ten readings per target × distance × condition (§6 of the feasibility study).

### 2.5 Report

Per method and distance bin: mean absolute relative error, worst error, share of readings the
method refused (refusing is allowed; a wrong number is not), and on the Pi: latency per reading.
Gate (unchanged): MARE ≤ 15 % per bin; no error > 30 % below 2 m; 0 false readings in 200 empty
corridor frames.

## 3. Monocular alternatives without full bodies (theoretical, not measured)

| Method | Works when | Expected limit (**estimate**) | Compute on the Pi |
|---|---|---|---|
| Face size (inter-ocular distance from YuNet landmarks) | frontal face, 0.5-3 m | ±6 % human variation plus ±1-2 px landmark error: about 10-15 % at 480 rows, 5 % at 1296 rows | YuNet already in the face pipeline (face recognition is off; this would run YuNet alone) |
| Shoulder width / upper-body box width | upper body in view, frontal | shoulder width varies more than eye distance (about ±10 %); pose and clothing change the box | none extra (YOLO box) or a pose model (unmeasured) |
| Ground contact point + camera height | feet visible on level floor | needs the camera pitch; no IMU on the glasses, so pitch error dominates (1° at 1.6 m → about 10 % at 3 m) | none extra |
| Class-specific heights | whole object in view | real-size spread 20-40 % for most classes | none extra |
| Metric depth networks | anything | scale learned on other cameras; unmeasured here; seconds per frame on a Pi CPU (**estimate**) | heavy |

None of these reaches the gate across 0.5-3 m without hardware, on current evidence.

## 4. External ranging sensors: integration (theoretical; nothing bought)

| Sensor | Bus / wiring on the Pi 5 | Software | CPU | Integration in Basira |
|---|---|---|---|---|
| Multizone ToF (ST VL53L5CX / VL53L8CX, 8 × 8) | I2C (3.3 V, SDA GPIO2 / SCL GPIO3); LPn and INT pins optional | Python driver exists (e.g. Pimoroni `vl53l5cx-python`, **verify**); firmware is uploaded to the sensor at every power-up (takes seconds over I2C, **datasheet**) | negligible | New `perception/ranging.py` thread reads frames at 10-15 Hz; for each YOLO box, take the minimum valid zone distance among zones that overlap the box after a one-time camera-to-sensor alignment (both are rigidly mounted; align with a board at 1 m and 2 m). Zone status flags reject invalid readings. A reading older than 200 ms is discarded (same rule as depth freshness) |
| Single-point LiDAR (Benewake TF-Luna) | UART (GPIO14/15) or I2C | a few lines of serial parsing | negligible | Only "straight ahead": used for the box that covers the image centre |
| Stereo camera (OAK-D Lite) | USB 3 | `depthai` | on-camera | Replaces or supplements the Pi camera; too heavy for glasses |
| Ultrasonic (HC-SR04) | GPIO; 5 V echo needs a level shifter | gpiozero `DistanceSensor` | negligible | Obstacle cue only, not metres |

Any sensor path would ship behind its own flag, off by default, and would need §2 repeated with the
sensor (including direct sun outdoors, where ToF range drops, **datasheet**).

## 5. Blockers

* The walking range (0.5-3 m) cannot be validated with person height on this camera: geometry.
* Pitch is unknown without an IMU or a fixed mount angle.
* Face-size ranging needs face detection running; face recognition is off by design, and running
  YuNet alone for distance is an unmeasured CPU cost on the Pi.
* Sensor options need a purchase decision (yours) before any measurement.
