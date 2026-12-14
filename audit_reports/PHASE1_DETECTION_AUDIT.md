# BASIRA Phase 1 — Detection and alert audit

Date: 2026-12-11 · Code audited: commit `75e6230` (development checkout) · Method: reading the code
and running deterministic tests on Windows. **No live camera, Pi or headset was used for this audit.**
BASIRA is a student prototype, not a certified mobility or collision-avoidance device.

## Summary

| Area | Finding | Action in Phase 1 |
|---|---|---|
| Repeated "Danger! Person is very close" | Already fixed on 2026-12-04 (`07e46d1`): the timer rule (`DANGER_COOLDOWN`, 8 s) was replaced by the per-object event policy `perception/alert_policy.py`, on by default (`BASIRA_EVENT_ALERTS=true`). Tests confirm one alert for a person standing still and close for 60 s. | Kept. No second system added. |
| Alert state machine | Present, matching the requested states (mapping below). | Kept; coverage confirmed. |
| Persistent imminent hazard | Explicit policy: an unchanged close object is said once; escalation (box share x1.5 for 2 frames) is said again; optional timed reminder `BASIRA_DANGER_REMINDER_SECONDS` (default 0 = off), tested. | Kept. Default is a product decision for you (see "Decisions"). |
| Camera/model failure vs. "nothing ahead" | Automatic alerts: honest (`CAMERA_DOWN`/`DETECTION_DOWN` at danger priority). **Gap:** a scene-summary request while the camera or detector was down got no answer, stayed pending, and was answered late with a different scene after recovery. | **Fixed.** |
| Spoken metres | **Gap (safety):** with no validated on-device check, metres came from the KITTI model + lens data, which has never passed a check on the glasses. The only on-device check (2026-12-05) failed at 127 % error; a failed check was ignored and the KITTI metres were still spoken. | **Fixed:** metres only from a validated on-device check; KITTI only as explicit opt-in, never after a failed check. |
| Audio priority | Danger interrupts and drains lower-priority speech, bypasses the queue cap and mute, has its own synthesis lane; readings resume; device loss reported and retried. All tested. | Kept; nothing changed. |
| Direction, flicker, duplicates, two people, re-appearance | Implemented in `tracking.py` + `alert_policy.py` with hysteresis and dwell; tested. | Kept. |

## Stage 1 — alert state machine

Requested states vs. the implementation (`AlertState`, one per track id):

| Requested | Implemented as |
|---|---|
| UNSEEN | no `AlertState` for the track |
| CONFIRMED | track confirmed by the tracker (weak objects need two sightings) |
| ANNOUNCED | `spoken_at` set (`described()`), `close_announced` for close range |
| STABLE | `describe_reason()` returns None → counted in `suppressed["describe: unchanged, already said"]` |
| CHANGED | `relabel`, `relabel_urgent`, `moved_ahead`, `moved_side` (after `DIRECTION_DWELL_SECONDS` 0.6 s, at most one per 4 s), `distance` |
| ESCALATED | `close_update()` → `"escalation"`; approach episode (`approach_update`) |
| EXPIRED | state dropped `ALERT_REASSOC_SECONDS` (3 s) after the object is gone; a track re-created within that time inherits the state |

Requirement check (test ids from `tests/test_alert_policy.py` / `test_detection_sequences.py`):

| Requirement | Evidence |
|---|---|
| One announcement for a stable object | A01, A02 (60 s and 120 s, far and close) |
| No repeat on a timer | A02; reminder off by default (`test_A15_optional_reminder…` shows the opt-in) |
| New objects announced independently | A08, A14 (new close hazard while a person stays close) |
| Real changes re-announced | A05/A06 side change, `moving_into_the_path`, A13 class settles, A15 growth |
| Track-id changes and box jitter silent | A03, A04, A09, A11, `direction_boundary_jitter_for_60_s` |
| Escalating hazard overrides ordinary speech | A07 (approach → close), A15; voice: danger drains lower priority |
| Camera/model failure not shown as safe | `test_stale_frames_still_never_speak`, camera/detection-down phrases; **new** scene-summary tests |

Known limits (unchanged): thresholds are provisional, not fitted to recorded walks; head movement
is bounded (one lateral update per object per 4 s) but not separated from object movement;
box share is a proxy for closeness, never metres.

## Stage 2 — accuracy and direction

Deterministic coverage exists for: thirds with hysteresis (`test_third_has_hysteresis`, boundary
jitter), class flicker car/truck and person/dog, cross-class duplicates (merge keeps the more
dangerous label), overlapping different objects kept apart (IoU < 0.7), two people of one class as
two tracks, head pan, short and long disappearance, cut-off boxes (no fake approach).
**Not measured:** model accuracy on footage from the glasses (none exists in the repository).

## Stage 3 — distance

* Enabled before this phase (`BASIRA_DISTANCE_MODE=auto`): (1) a validated tape calibration if
  one exists; otherwise (2) the KITTI pinhole model (person, car; truck failed) × the lens focal
  ratio from libcamera's `ScalerCrop`. A failed tape check was treated like no check, so (2) ran.
* Absolute metres: (1) and (2). Relative/proximity: box share of the frame (close range,
  approach/time-to-contact). MiDaS depth: Full edition only, off by default.
* Optics: the focal ratio follows the sensor mode and crop (`spec_focal_ratio`); a calibration is
  invalidated when the camera's `ScalerCrop` differs. The 180° Transform is a flip and does not
  change the crop or the focal ratio.
* Geometry (calculated, not measured): a whole-body box needs the feet in view. With a level
  camera about 1.6 m high, feet enter the frame from about 4.2 m (standard IMX708, vertical
  field of view about 42°) or 2.4 m (wide lens, about 67°). Height-based metres for a standing
  person at 1–2 m are therefore not possible; near objects get close-range warnings instead.
  This may contribute to the unexplained 127 % check (not proven).
* KITTI evaluation (held-out by recording day): person 5.1 % median error, car 6.1 % — on a
  car-mounted camera, not on the glasses. The model file and its evaluation are kept unchanged.

## Stage 4 — audio

Verified by existing tests (`tests/test_voice_pipeline.py`): danger interrupts lower-priority
playback, a lower priority never interrupts, identical text never queued twice, queue cap never
drops danger or system messages, expired alerts are dropped instead of spoken late, readings
yield and resume, slow synthesis does not delay danger, mute never silences danger, a missing
audio device is reported (`pygame` player) and retried after a delay. Bluetooth disconnect /
reconnect on the real JBL headset: **not tested** (hardware).

## Decisions for you

1. **Reminder for a persistent, unchanged close hazard** — currently off (you asked for an end to
   repeated "very close"). Enable with `BASIRA_DANGER_REMINDER_SECONDS` (for example 20) if your
   supervisor prefers periodic reminders for a hazard that does not change.
2. **Spoken metres** — now off until `python -m basira.tools.calibrate` passes on the glasses.
   `BASIRA_DISTANCE_MODE=model` restores the unverified KITTI metres for experiments only.
