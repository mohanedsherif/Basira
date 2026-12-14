# BASIRA (بصيرة) — Executive Audit

Audit date: 2026-11-21 · Branch `pi-migration-baseline` · Commit `c2db1a4` (clean) · Auditor: Claude (AI-assisted audit for the project owner)

## Scope and method

- **Read in full:**
  - every module in `src/basira`;
  - the deploy scripts (`setup_pi.sh`, `install_release.sh`, `deploy_pi.sh`, `verify_pi.sh`, `run_pi_validation.sh`, `pi_preinstall_checks.sh`, `check_torch.py`, `camera_check.py`, `build_release.py`, `inspect_raspberry_pi.py`);
  - the profiles, the systemd unit, the Trixie lock files, the requirement files;
  - the mobile app (`App.js`, `src/api.js`, `app.json`);
  - `tests/conftest.py`;
  - the ESP32 firmware entry point and route table;
  - the graduation report's requirements chapter;
  - the two read-only Pi inspection outputs.
- **Run:**
  - the Python and mobile test suites;
  - a desktop model benchmark and a 1-minute desktop pipeline benchmark;
  - four bug reproductions with fake transports (nothing was sent).
- **Not done (by instruction):** no code, configuration or docs changed outside `audit_reports/`; no installs; no Pi access; no SOS sent.
- **Not fully reviewed:**
  - `scripts/evaluation/*`, `scripts/models/*`, `scripts/benchmarks/*` (only the two benchmark drivers used);
  - `pi_locks.py` beyond its header; `pi_readonly_inspect.sh`;
  - `app_httpd.cpp` beyond its routes; `prototypes/` beyond a secret scan;
  - the bodies of most test functions (names reviewed);
  - `docs/*.md` and the earlier `BASIRA_CODEBASE_AUDIT.md` / `BASIRA_PI_DEPLOYMENT_HANDOFF.md` (not re-read in full);
  - the `.pptx` and `.docx` reports beyond the requirements chapter.

## Overall health

**Software foundation: good. Safety logic: needs targeted fixes. Hardware validation: not started. Requirements coverage: partial.**

Reasons:
- **Code quality is above typical student level.** Modules are clear (camera / inference / perception / speech / control / services), every hardware library is optional, and configuration is validated. Stale frames, a lost camera and a failed model are announced. SOS has durable state and honest wording. Releases are pinned and checksummed with a torch/NMS gate. There are 477 tests.
- **Four confirmed defects undermine the safety story** (mute silences danger; SOS cancel and retry states; a global danger cooldown), plus validation checks that can report PASS for things that are not working.
- **Nothing has run on the Raspberry Pi**, and the Pi currently has **no speaker**, so the core loop (see → warn aloud) has never been demonstrated on the target.
- **Of 30 report requirements (FR-01…20, NFR-01…10):** 7 implemented in simulation (one with confirmed defects), 11 partial, 3 disabled or broken, 6 missing, 3 not testable without hardware, **0 verified on the Pi.**

## Critical blockers

| # | Blocker | Type | Reference |
|---|---|---|---|
| 1 | Mute drops danger, camera-lost and detection-down warnings | CONFIRMED BUG, P0 | BUG-001 (`speech/voice.py:124-126`) |
| 2 | No audio output on the Pi | ENVIRONMENT ISSUE | ENV-04 |
| 3 | Basira never installed or measured on the Pi | NOT TESTED | `PERFORMANCE_AUDIT.md` §1.3 |
| 4 | SOS: cancel during a send shows "cancelled" for an accepted alert; a repeat with an old `request_id` never resends | CONFIRMED BUG, P1 | BUG-002, BUG-003 (`services/sos.py`) |
| 5 | Danger-alert suppression: a global 8 s cooldown; medium-priority obstacles never "danger" | CONFIRMED BUG, P1/P2 | BUG-004, BUG-013 (`perception/detector.py:374-386`) |
| 6 | Deployment safety: `apt-get install -y` without a removal/upgrade gate; validation checks that cannot fail (speaker, Arabic voice, SOS mode) or hide failures (`\|\| true`) | DEPLOYMENT RISK, P1/P2 | BUG-005/006/007/008/025 |
| 7 | Phone cannot reach the API with default settings | CONFIRMED BUG, P2 | BUG-009 |

## Test and benchmark facts

- **Python:** 474 passed, 2 skipped, 1 failed. The failure is ENV-01: Windows Application Control blocks the LiteRT DLL, and the application falls back correctly. This is **not an application defect**.
- **Mobile:** 8 / 8 passed (API client only; the UI is untested).
- **Desktop benchmark:** YOLO11n NCNN 416 px, 3 threads, **15.5 ms median, p95 18.4 ms**. **Desktop only, not a Raspberry Pi measurement.** In the full pipeline, inference runs at 7.1/s, capped by configuration (0.132 s interval), and frame-to-detections takes a 40 ms median.

## Strengths worth keeping

- Single-slot frame buffer; stale-frame (>1 s) suppression; inference-timeout → stale.
- Format-aware model loading with a validated fallback (NCNN 416 → 320); thread pinning.
- Temporal confirmation against single-frame false positives; ranking by hazard class, then centrality, then size.
- Metres spoken only with a validated calibration, and forced off in core.
- SOS: SQLite WAL + FULL sync, append-only history, idempotency, retries with backoff, "accepted ≠ delivered" wording, dry run by default, Telegram tripwire in tests.
- Deployment: allow-list releases with a secret scan, SHA-256 manifests, exact aarch64 locks, `--no-deps --only-binary`, torch/torchvision NMS proof, non-destructive backups.

## Graduation readiness

**Ready for a supervised desktop demonstration** (avoid Mute and SOS-cancel; label all numbers "desktop"). **Not ready for a live glasses / Pi demonstration.** Estimated **≈ 74 h** of focused work to a safe Pi demo; ≈ 130 h for the full recommended roadmap. See `GRADUATION_READINESS.md` and `REMEDIATION_ROADMAP.md`.

## Report index

| File | Content |
|---|---|
| `FEATURE_GAP_MATRIX.md` | FR-01…20 and NFR-01…10 traceability, extra features, core release contents |
| `BUG_REPORT.md` | 29 bugs (BUG-001…029) and 7 environment issues (ENV-01…07) |
| `PERFORMANCE_AUDIT.md` | Desktop measurements, bottlenecks, Pi validation plan |
| `SECURITY_REVIEW.md` | API, credentials, SOS, privacy, deployment |
| `TEST_COVERAGE_REPORT.md` | Results, coverage map, misleading mocks, missing tests |
| `RASPBERRY_PI_DEPLOYMENT_READINESS.md` | Pi facts, 8 deployment requirements, false-PASS constructs, install sequence |
| `GRADUATION_READINESS.md` | Demo blockers, what can and cannot be shown |
| `REMEDIATION_ROADMAP.md` | 5 phases with dependencies and hour estimates |
