# BASIRA — current state (2026-12-04)

Audited on the **Windows dev checkout** `c:\Users\Mohanad sherif\dev\graduationProject`, branch
`basira-phase1-safety-fixes`, HEAD `d7f57cc` (+ uncommitted P0 change, see BASIRA_CHANGELOG.md).
**No Pi was accessed.** Nothing here is Pi-verified unless it says so, and Pi facts are
historical (handoff of 2026-12-04, release `644541e`).

The unverified "event-alert" text-replacement patch from an earlier conversation is **not in this
checkout**: `git status` showed no modified tracked files before this work, and
`_danger_alert_state` / `_approach_alert_state` do not exist. It was not used.

## Architecture (from code)

```
CSI IMX708 ─▶ camera/streamer.py ─▶ DetectorThread._tick (every INFERENCE_INTERVAL)
  ─▶ ModelManager.predict (YOLO11n NCNN, 416 px squash) ─▶ merge_cross_class_duplicates
  ─▶ ObjectTracker.update (IoU identity, label vote, direction hysteresis, box-growth TTC)
  ─▶ AlertPolicy (NEW, per-track events) ─▶ _say ─▶ speech/voice.py priority queue
     (danger interrupts; muted keeps danger) ─▶ Piper TTS ─▶ pygame ─▶ PipeWire ─▶ JBL A2DP sink
Voice: POST /voice/start ─▶ assistant._run: cue "Listening" ─▶ state=recording ─▶ recorder.record
  (pw-dump probe, pw-record spawn) ─▶ Vosk ─▶ intents.classify ─▶ action ─▶ voice.say
Currency: CURRENCY_DETECTION (off) ─▶ _scan_currency_whole_frame every 3 s: HSV colour heuristic
SOS: dry run by default (Config.SOS_DRY_RUN=True)
```

## Readiness matrix

| Area | Code | Automated tests (Windows) | Pi live | Human audio |
|---|---|---|---|---|
| P0 event alerts | implemented today | 33 new + 71 existing pass | **no** | **no** |
| Legacy timer alerts (`BASIRA_EVENT_ALERTS=0`) | kept | pass | historical | historical |
| P1 voice assistant | as before | existing pass | partly (historical) | summary heard when mic idle; voice answer **not heard** once |
| P2 currency | HSV heuristic only, no dataset, no weights | none meaningful | no | no |
| P3 low light | no change | — | no | — |
| P4 service stop timeout | not investigated today | — | historical SIGKILL | — |

## P0 root cause — PROVEN (fake-clock reproduction, real detector code)

`_check_danger_zone` is a timer: a box ≥ 30 % of the view re-fires once `DANGER_COOLDOWN` (8 s)
has passed → 8 identical danger alerts per 60 s for a still person. The descriptive path does the
same with the per-class cooldown. `(label, direction)` keys also blocked a second person on the
same side. Fixed by `alert_policy.py` (design: `docs/alert_policy.md`).

## P1 findings (read-only; nothing changed yet)

| Defect | Finding | Status |
|---|---|---|
| Wrong `read` action | `intents.classify` returns the first rule that matches, READ checked first; "what did did you see what can you see now did you read my book" → `read` although it contains the exact SUMMARY phrase "what can you see" (reproduced locally). | **proven** |
| `recording` reported early | `assistant._run` sets `state=recording` and `recording_until = now + seconds` **before** `recorder.record`, which first runs `pw-dump` (timeout 5 s) and spawns `pw-record`; the recording window starts only after `Popen`. The app's countdown starts before capture. | **proven** in code; delay size unmeasured |
| `no_speech` on 7 s sample | Consistent with speech lost while the probe/spawn/Bluetooth profile switch runs. | hypothesis |
| Answer not heard | Bluetooth headset switching between headset (mic) and A2DP profiles while pygame holds an output stream. | hypothesis, needs `pactl`/`wpctl` evidence on the Pi |

## P2 currency — BLOCKED on data

`currency_detector.py` classifies by HSV colour ranges and aspect ratio; no trained model and no
banknote images exist anywhere in the repo. No recognition claim can be made. Next step needs
consented photos of real 20 and 100 EGP notes (both sides, several physical notes and sessions).
