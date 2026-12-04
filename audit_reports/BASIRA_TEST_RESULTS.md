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
