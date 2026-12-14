# Spoken distance: trained on real data

> **2026-12-11: not spoken by default.** This model has not passed a check on the glasses (the
> only on-device check failed, see below). Basira now speaks metres only after
> `python -m basira.tools.calibrate` passes on the device; the model below is an explicit,
> experimental opt-in (`BASIRA_DISTANCE_MODE=model`). See "Precedence and switches".

With the opt-in, Basira says metres ("Someone is 3 meters ahead of you") from two measured things:

1. **A distance model trained on real, laser-measured data.** KITTI 3D object benchmark:
   7,481 street photos, every car/truck/pedestrian with a human-drawn 2D box and a 3D position
   from a Velodyne laser scanner. Licence CC BY-NC-SA 3.0 (non-commercial).
   Script: `scripts/models/train_distance_model.py`; output `models/distance/distance_model.json`.
2. **The lens data of the running camera.** Raspberry Pi Camera Module 3 datasheet (4.74 mm,
   1.4 um pixels) and the sensor area libcamera reports (`ScalerCrop`), giving the focal length in
   pixels of every frame (`perception/distance.py: spec_focal_ratio`).

    depth_m = H_class * focal_ratio / (box_height / frame_height)

`H_class` (the effective box height) is the only learned number per class. The pinhole form is
physically exact at short range, where KITTI has almost no people (pedestrians start at 5 m).
A first version with a free exponent (distance = a * h^-b) fitted b = 0.93 for people and was
about 20 % off when extended to 3 m, so it was replaced.

## Evaluation (no leakage)

KITTI photos come from a few drives on 4 recording days (told apart by their camera
calibration); neighbouring frames are near copies. Every object is predicted by a model fitted on
the OTHER days only (leave-one-day-out). Filters: truncation <= 0.15, occlusion <= 1 (fully or
partly visible), box >= 25 px. Pass rule: median error <= 15 % and >= 80 % within 25 %.

| Class | Objects | H | Held-out median error | Within 15 % | 90th pct error | Status |
|---|---|---|---|---|---|---|
| car | 15397 | 1.704 m | 6.1% | 90% | 15.0% | used |
| person | 3502 | 1.830 m | 5.1% | 96% | 12.1% | used |
| truck | 715 | 3.660 m | 26.5% | 0% | 40.3% | NOT used |

Data files: labels sha256 `4efc76220d867e1c…`, calib sha256 `8f7777c2221d79fc…`.

## What this does NOT prove

* KITTI is a car-mounted camera outdoors. Boxes were drawn by people; YOLO's boxes on the Pi
  may be a little tighter or looser. Not measured on the glasses yet.
* A sitting, crouching or partly hidden person is reported FARTHER than they are.
* Cut-off boxes (touching the top/bottom of the frame) get no distance.
* Only person and car pass. Truck failed and is never used. Bus, bicycle, motorcycle: no data.
* On the user's Pi, a tape check with `calibrate --spec` gave 127 % error on 2026-12-05. That
  result is physically impossible for one standing person on the marks (setup problem
  suspected, unresolved). Listen at known distances before trusting the metres.

## Precedence and switches

`BASIRA_DISTANCE_MODE`:

* `auto` (default): metres only from a validated on-device check
  (`python -m basira.tools.calibrate`, tape fit or `--spec`). Otherwise direction and close-range
  warnings only. A failed check is saved but never used.
* `model`: additionally the trained model + lens data once the camera has reported its optics.
  UNVERIFIED on the glasses; refused while a saved on-device check has failed or is unreadable.
* `off`: never metres.

`GET /diagnostics` → `distance.metres` says which source is in use, or why there is none.
