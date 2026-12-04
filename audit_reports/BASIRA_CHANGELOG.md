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
