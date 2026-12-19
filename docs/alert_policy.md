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

## Delivery: queued is not heard

`GET /diagnostics` gives every entry of `alerts` a `status`, an `outcome` (the voice engine's reason)
and `attempts`; `alert_policy.delivery` and `alert_policy.discarded` hold the totals.

| Status | Meaning |
|---|---|
| queued | handed to the voice engine, not yet audible |
| started | its audio began |
| completed | played to the end; the only one that counts as said |
| interrupted | cut off by a more urgent message |
| expired | too old before it could start (2 s; danger 5 s) |
| discarded | never played: superseded, queue_full, muted, invalid (no longer true) or failed (no audio) |

An alert is marked as said when it is queued, so it is not queued twice. If it is not completed, the
object goes back to what was last heard about it and the rules above decide again. A retry is
therefore worded from the current frame, never a replay, and needs all of:

* the object detected in a fresh frame (captured at most `BASIRA_MAX_FRAME_AGE` ago);
* the same rule still met: still close, still approaching, or still not described;
* the pause over: `BASIRA_ALERT_RETRY_SECONDS` (1 s), doubling to 4 s for descriptions. Danger and
  approach warnings keep the short pause. A changed object (moved, other class) does not wait.

An ordinary sentence cut off three times counts as said. Two objects with the same sentence share one
playing, and both stay due if it is lost. The colour and emotion details follow only after the object
itself was heard. Only one repeated description is on its way at a time, over all objects. Priorities, queue
size and expiry times are unchanged.

Right before playback the voice engine asks again whether the sentence is still true. A description is
dropped when the object moved, changed class or was not seen in a fresh frame. A **first** danger or
approach warning is dropped only on evidence (seen to be away, approach over, or replaced by the danger
warning), never because the object was not detected: something that fills the view is easily lost. A
**repeated** one also needs a fresh sighting. Descriptions queued before a close-range warning that is
still waiting are dropped and decided again, so "stop immediately" does not wait behind them.
A close-range "stop immediately" also **cuts off** a vehicle description or approach warning that is
already playing (they share the danger priority, and Piper's longest vehicle description lasts 3.9 s).
It never cuts off another close-range warning, an SOS or system message, or anything below danger
priority, which any danger alert already interrupts. The cut-off sentence follows the normal retry rules.

While muted, ordinary alerts are discarded, so after unmuting, objects still in view are described,
one at a time. Measurements and limitations: `audit_reports/OBSTACLE_ALERT_DELIVERY.md`. The timer rules (`BASIRA_EVENT_ALERTS=0`) report a status but do not retry.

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
