# Event-based alert policy (P0)

Code: `src/basira/perception/alert_policy.py` (pure logic), wired in
`src/basira/perception/detector.py` (`_check_close_event`, `_check_approach_event`,
`_announce_event`). Tests: `tests/test_alert_policy.py`. Switch: `BASIRA_EVENT_ALERTS` (default on;
`0` restores the earlier timer rules unchanged).

## Problem (reproduced 2026-12-04, fake clock, commit d7f57cc)

| Scene, 60 s, nothing changes | Timer rules (before) | Event rules (after) |
|---|---|---|
| Person still, box 45 % of view | 8 × "Danger! Person is very close, stop immediately" | 1 |
| Person still, far, ahead | 8 × "Someone is ahead of you" | 1 |
| 2nd person appears ahead while 1st is ahead | 2nd never announced (`person_ahead` key) | announced |

Cause: `_check_danger_zone` re-fired whenever `DANGER_COOLDOWN` (8 s) had passed and the box
was still big; the descriptive path re-fired whenever the per-class cooldown (8 s) had passed.
Both were keyed on `(label, direction)`, which also hid a second object of the same class on the
same side.

## What each word means here

| Term | Source | Not |
|---|---|---|
| object exists | YOLO detection this frame | — |
| tracked identity | `ObjectTracker` (IoU match, forgets after 1 s) + policy re-association (3 s) | a person's identity |
| direction | thirds of the image with 5 % hysteresis | a compass bearing |
| "very close" | box covers ≥ 30 % (people, vehicles, dogs) / 40 % (furniture) of the view | a distance in metres |
| approach | box area growing → time-to-contact ≤ 2.5 s, in the walking corridor | speed in units |

## State machine (per tracked object)

```
unseen ─confirmed─▶ announced ─(nothing changes)─▶ silent
                        │  ▲
                        │  └── re-announce on: class settles on another label (0.4 s; at once
                        │      if more urgent) · moves into the path ahead (at once) · settles
                        │      on a new side (0.6 s dwell, ≤ 1 per 4 s per object) · distance
                        │      changed ≥ 1 m and ≥ 25 % for 0.6 s (only with validated metres;
                        │      ≤ 1 per 4 s per object)
                        └── lost: state kept 3 s; a new track of the same class overlapping
                            (IoU ≥ 0.2) inherits it; never from an object still in view

close range (hysteresis):
 outside ─share ≥ T─▶ close (due) ─spoken─▶ close (said) ─share ≥ 1.5 × said share, 2 frames─▶ escalation (spoken again)
                                                │
                                                └─ share < 0.8 T for 1 s ─▶ outside (re-entry = new alert)
approach: one warning per episode; a new episode needs 1 s without growth (and 8 s guardrail).
```

Arbitration per object per frame: close range > approach > descriptive. A close or approach
alert counts as the object's announcement (no "Someone is ahead of you" right after "Danger!").
Two boxes of one class at the same moment wait `DANGER_MIN_GAP` (1 s) for the second close
alert (often one object seen twice); the alert stays due and is said then. A different class is
never held back. Stale frames never speak (unchanged).

## Safety trade-offs (explicit)

* **No timed repeat of an unchanged close object (default).** The user asked for one alert per
  unchanged scene. An unchanged box means unchanged relative geometry; the wearer walking
  towards the object grows the box and IS spoken again (escalation), and so is re-entry after
  leaving close range. `BASIRA_DANGER_REMINDER_SECONDS=N` adds a reminder every N s for
  deployments that want one (tested).
* **Escalation cannot fire once a box fills most of the frame** (share cannot grow 1.5× beyond
  ~0.67). The object was already announced as very close.
* **Head movement is not separated from object movement.** A pan moves every box. Side updates
  are bounded (dwell + one per 4 s per object) and never produce close/approach alerts (test
  A12), but a deliberate head turn can still produce one "to your left/right" update per
  person. Needs IMU or global-motion estimation to do better.
* **Abrupt jumps split tracks.** A box that moves or shrinks by more than the tracker's IoU match
  in one frame (≈130 ms) becomes a new object. If an old track's state is inherited after such
  a split, an exit from close range can be missed and a quick return not re-alerted. Gradual
  movement (tested) is handled; recorded Pi footage must show how often splits happen.
* **Person/dog confusion is not fixed by the policy.** The tracker's confidence vote decides the
  label; the policy only stops a flickering label from being re-announced back and forth (A13).
  Detector accuracy for this pair is unmeasured on Pi footage.
* All thresholds are provisional (chosen from the 7.6 Hz detector rate), not fitted to data.
