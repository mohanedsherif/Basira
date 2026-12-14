# BASIRA Phase 1 — Implementation

Base: commit `75e6230` (test fix, offline OCR, camera rotation; see `BASIRA_TEST_FIX_REPORT.md`).
Phase 1 commit: `519e731`.
Scope kept deliberately small: the existing event-based alert policy, tracker and voice engine
were audited and left as they are (`PHASE1_DETECTION_AUDIT.md`); two real gaps were fixed.

## 1. Distance safety — metres only after an on-device check passes

**Root cause.** `DetectorThread.__init__` loaded the KITTI model unconditionally
(`load_distance_model()`), and `_distance()` used it whenever no *validated* calibration existed.
A calibration that FAILED validation is returned as `None` by `load_calibration()`, which is the
same as "no calibration", so after the 127 % tape check of 2026-12-05 the glasses kept speaking
the never-verified KITTI metres. `tools/calibrate.py` meanwhile printed "NOT validated. Basira will
keep speaking direction only" — which was not true.

**Implementation** (`src/basira/perception/distance.py`):

* `load_calibration()` now also records the state: `validated`, `failed`, `unreadable`,
  `missing` or `off` (`calibration_state()`).
* `spoken_distance_model()`: the only route from the trained model to speech. Returns `{}` unless
  `BASIRA_DISTANCE_MODE=model`, and `{}` even then when the saved check failed or is unreadable.
  `load_distance_model()` is unchanged (evaluation, tests, diagnostics).
* `metres_status()`: one diagnostics line (`/diagnostics` → `distance.metres`) naming the source
  or why there is none.
* `detector.py`: `_distance_model = {} if calibration else spoken_distance_model()`.
  `voice.py`: metre phrases are pre-synthesised only when metres can actually be spoken.
* `config.py`: `BASIRA_DISTANCE_MODE` documented (`auto` / `model` / `off`) and validated.
* Docs: `docs/distance_model.md`, `.env.example`.

**Behaviour change on the Pi:** "Someone is 3 meters ahead of you" becomes "Someone is ahead of
you". Direction, close-range ("very close") and approach warnings are unchanged (they never used
metres). The trained model file and its evaluation are untouched.

## 2. Scene summary when the glasses cannot see

**Root cause.** `request_scene_summary()` only set a flag; the summary was produced in
`_process_frame()` on the next fresh frame. With the camera down, the detector failing or frames
stale, the button/API request got no answer at all (the voice assistant waited 8 s and then said
it got none), and the flag stayed set: after recovery, the old request was answered with a scene
the user had not asked about. A dead camera was never reported as "nothing ahead" (that part was
already correct).

**Implementation** (`src/basira/perception/detector.py`, `speech/phrases.py`, `config.py`):

* `request_scene_summary()` first checks `_scene_unavailable_reason()` — detector not running,
  camera lost (`_camera_down`), detection down (`_unhealthy_announced` or model unhealthy) — and
  answers at once with `SCENE_UNAVAILABLE`: "I can't see right now: the camera or obstacle
  detection is not working" (Arabic included), priority `high`, mute-exempt (device status).
* A pending request is timed: `_tick()` answers the same sentence and clears the request when no
  fresh, checked frame arrived within `BASIRA_SCENE_SUMMARY_TIMEOUT` (default 3 s; the voice
  assistant waits 8 s), or when the camera/detector fails while it is pending.
* `last_summary` gains `ok` (and `reason` on failure); `summary_count` increases, so the voice
  assistant and app receive the honest answer immediately.

## 3. Alert policy, tracking, audio

No production change. Coverage was mapped requirement by requirement in the audit; every
Stage 5 scenario that is testable without hardware already had a test except the two gaps above,
which now have tests (section "Tests added" in `PHASE1_TEST_RESULTS.md`).

## Files changed

| File | Change |
|---|---|
| `src/basira/perception/distance.py` | gate, state, status (see 1) |
| `src/basira/perception/detector.py` | uses the gate; diagnostics line; scene-summary availability (see 2) |
| `src/basira/speech/voice.py` | metre phrases cached only when speakable |
| `src/basira/speech/phrases.py` | `SCENE_UNAVAILABLE` (en + ar), in system/assistant/mute-exempt sets |
| `src/basira/config.py` | `DISTANCE_MODE` doc + validation; `SCENE_SUMMARY_TIMEOUT` |
| `tests/test_spec_distance.py` | 7 tests (distance gate) |
| `tests/test_detection_sequences.py` | 5 tests (scene summary) |
| `tests/test_voice_pipeline.py` | old "model ⇒ metres cached" test split into default (none) and opt-in (cached) |
| `docs/distance_model.md`, `.env.example` | documented switches |

Performance: no change to camera, model, inference or threads. Added work per detector tick is
two flag checks and one subtraction. Pi latency/RAM/CPU were **not re-measured** (no Pi access);
the baseline (7.3 FPS, 45 ms median inference, 61 ms end-to-end, 604 MB) stands until measured.

## Rollback

`git revert <phase-1 commit>`; pre-change copies in `.runtime/backup_phase1_2026-12-11/`.
To restore only the old distance behaviour without a code change: `BASIRA_DISTANCE_MODE=model`
(still refused after a failed check: under the service that file is
`~/basira/data/camera_calibration.json`, from `BASIRA_RUNTIME_DIR` in `basira.service`; it would
have to be moved aside deliberately — not recommended).

Note: `python -m basira.tools.calibrate` run by hand without `BASIRA_RUNTIME_DIR` writes to
`~/basira/app/.runtime/`, which the service never reads. `PHASE1_DEPLOYMENT.md` sets it explicitly.
