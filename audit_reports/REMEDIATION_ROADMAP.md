# BASIRA — Remediation Roadmap

Audit date: 2026-11-21 · Commit `c2db1a4`

**All hours are engineering estimates for one developer who knows this codebase, tests included. They are not measurements.** Hardware tasks assume the Pi, the camera and a speaker are on the desk. **Nothing here is to be started until the plan is approved.**

## Status update — 2026-11-21 (branch `basira-phase1-safety-fixes`, HEAD `21fe27a`)

Desktop (Windows) evidence only; nothing has been deployed to or run on the Raspberry Pi.

| Task | Status | Commits |
|---|---|---|
| Phase 1, tasks 1.1–1.8 (BUG-001/002/003/004/005/006/007/008/013/014/025) | **Done** | `ceb1f73` `dc24436` `3daf114` `bd01ead` |
| Phase 1 review: SOS "unknown" was auto-resent by a reused request id (regression of the BUG-003 fix) | **Fixed**; resends after a possible delivery are labelled "POSSIBLE REPEAT" | `4ebb796` |
| Phase 1 review: SOS and system status messages could expire or be dropped by the queue cap; "Reading" cancelled obstacle alerts | **Fixed** | `d4aeb7b` |
| Phase 1 review: apt gate against representative Debian plans; `LC_ALL=C` | **Verified + hardened** | `70d1dff` |
| 2.1 Separate synthesis and playback (BUG-011) | **Done** | `377ca90` |
| 2.2 Language-change caching (BUG-010) + persisted settings | **Done** | `effa246` |
| 2.3 API on the private LAN + PIN pairing (BUG-009) | **Done** | `df3bd4d` |
| 2.7 Health gate + automatic rollback (BUG-015) | **Done** | `ff2a12d` |
| New bug found by the 2.9 contract test: `/status` sent `NaN`, so the app showed "camera lost" at start-up | **Fixed** | `35e4028` |
| 2.9 Mobile SOS cancel/history + voice/mute/speaker banner | **Done** (face-delete confirmation and an SOS countdown were not in the approved scope) | `21fe27a` |
| 2.4 Person alert vs. name cooldown (BUG-012) | Open | — |
| 2.5 Scene summary while the camera is down (BUG-016) | Open | — |
| 2.6 Monotonic clocks (BUG-017) | Open | — |
| 2.8 Smaller fixes (BUG-018/022/023/024/026/028) | Open | — |
| Phase 3, 4, 5 | Open; Phase 5 starts with `RASPBERRY_PI_CORE_DEPLOYMENT_CHECKLIST.md` once deployment is approved | — |

Test totals at `21fe27a`: Python **598 passed, 3 skipped, 1 failed**. The failure is ENV-01, the Windows Application Control block on the LiteRT DLL. The skips: Pi hardware, Unix sockets, POSIX file mode. Mobile Node tests **16/16**. Remaining open estimate: Phase 2 ≈ 8 h, Phase 3 ≈ 14 h, Phase 4 (recommended subset) ≈ 33 h, Phase 5 ≈ 30 h. Total ≈ 85 h (estimates).

## Phase 1: Critical defects and safety risks (≈ 22 h)

| ID | Task | Fixes | Files | Depends on | Est. h |
|---|---|---|---|---|---|
| 1.1 | `danger` priority and system-failure phrases bypass mute. Speak "voice muted" once when a warning is suppressed. Replace the test that asserts the old behaviour | BUG-001 | `speech/voice.py:124-160`, `tests/test_voice_pipeline.py` | — | 3 |
| 1.2 | Key the danger cooldown by `(label, direction)`, with a 1 s global gap | BUG-004 | `perception/detector.py:374-386` | — | 2 |
| 1.3 | Danger zone for every class, with per-class area thresholds | BUG-013 | `detector.py:380`, `config.py` | 1.2 | 2 |
| 1.4 | SOS: no cancel while `SENDING` (or cancel-requested); record a provider acceptance even on a terminal row | BUG-002 | `services/sos.py:166-185, 281-328`, tests | — | 3 |
| 1.5 | SOS: new alert when a `request_id` maps to `failed`/`unknown`/`cancelled`; app clears the id once the server answers | BUG-003 | `sos.py:261-279`, `mobile/App.js:160-174`, tests | — | 3 |
| 1.6 | Narrow the confidence range to 0.30-0.60, announce changes by voice | BUG-014 | `control/controller.py:51-53` | 1.1 | 1 |
| 1.7 | `setup_pi.sh`: `apt-get -s` gate (abort on `Remv`/upgrade), add `--no-remove`, print the plan | BUG-006 | `scripts/deploy/setup_pi.sh:103-114`, `tests/test_pi_migration.py` | — | 3 |
| 1.8 | Validation honesty: `voice --say` exit code; `verify_pi.sh` fails on a dummy/null sink and asks for confirmation that the sentence was heard; camera regex; Arabic voice file check; `run_pi_validation.sh` final status and exit code | BUG-005/007/008/025 | `speech/voice.py:417-436`, `verify_pi.sh`, `run_pi_validation.sh` | — | 5 |

## Phase 2: Stability and integration (≈ 30 h)

| ID | Task | Fixes | Files | Depends on | Est. h |
|---|---|---|---|---|---|
| 2.1 | Separate synthesis worker; playback thread never blocked; danger items pre-empt | BUG-011 | `voice.py` | 1.1 | 6 |
| 2.2 | Rebuild the cache set and prewarm in the background on a language change; persist settings (language, rate, confidence) to `~/basira/data/settings.json` | BUG-010, FR-19 | `voice.py`, `controller.py`, `config.py` | 2.1 | 4 |
| 2.3 | API bind address set at setup (Wi-Fi IP); `verify_pi.sh` checks the LAN address; pairing QR (address + token) shown in the setup output | BUG-009 | `setup_pi.sh`, `verify_pi.sh`, `.env.example` | 1.7 | 3 |
| 2.4 | Person alert never suppressed by the name cooldown | BUG-012 | `detector.py:551-556` | — | 1 |
| 2.5 | Scene summary answered immediately with the camera state; stale requests expire | BUG-016 | `detector.py`, `controller.py` | — | 1.5 |
| 2.6 | Monotonic clocks for cooldowns and TTLs | BUG-017 | `detector.py`, `voice.py`, `sos.py` | — | 1.5 |
| 2.7 | `deploy_pi.sh`: verify before restart; auto-restore `app.previous` if `/health` fails | BUG-015 | `deploy_pi.sh:142-150` | 1.8 | 3 |
| 2.8 | Smaller fixes: negative Content-Length (BUG-022), atomic face DB swap (BUG-023), lock for `_run_exclusive` (BUG-024), SQLite backup check (BUG-026), "unknown" colour (BUG-018), remove dead code (BUG-028) | | various | — | 4 |
| 2.9 | Mobile: SOS countdown with undo and Cancel button (`sosCancel`); SOS history screen (`sosList`); confirm before face delete; show `audio_output_ok` and "muted" prominently | BUG-029, FR-18 | `mobile/App.js` | 1.4, 1.5 | 6 (UI, no tests yet) |

## Phase 3: Performance (≈ 14 h + Pi time)

Do this **after** the Phase 5 baseline (5.2-5.4) has produced real Pi numbers. Each change must be measured before and after.

| ID | Task | Depends on | Est. h |
|---|---|---|---|
| 3.1 | Thermal/throttle sampling on a background thread (BUG-019) | — | 1.5 |
| 3.2 | `cv2.setNumThreads(1)` on the detector path; Piper onnxruntime threads = 1; re-measure p95 while speaking | 5.3 | 2 |
| 3.3 | Inference interval derived from measured latency; allow single-frame danger alerts for central danger-class boxes; re-measure false alerts | 5.3, 5.5 | 4 |
| 3.4 | 16:9 capture (e.g. 768×432 / 1024×576); re-run squash vs letterbox accuracy at that aspect | 5.3 | 3 |
| 3.5 | Separate "skipped" from "lost" frames in metrics (BUG-027) | — | 1 |
| 3.6 | OCR still: measure the mode-switch stall; keep the stall detector from firing during OCR | 5.6 | 2.5 |

## Phase 4: Missing required features (≈ 60-75 h; choose what to implement and what to re-scope)

| ID | Task | Requirement | Est. h | Note |
|---|---|---|---|---|
| 4.1 | Low-light: mean-luminance check → CLAHE on the L channel (or gamma) before inference; test on dark footage, comparing recall with and without | FR-05 | 6 | Small, demonstrable, in the report |
| 4.2 | Phone location in SOS (`expo-location`, permission flow, timeout fallback) | FR-17 | 5 | Location is the core of an SOS |
| 4.3 | SMS fallback via the phone (`expo-sms` opens a pre-filled message) | FR-17 | 4 | Avoids a paid SMS gateway |
| 4.4 | Face enrolment from the app: capture on the Pi on request, consent text, name EN/AR | FR-20 | 8 | |
| 4.5 | Live updates via Server-Sent Events, or formally accept 2 s polling | FR-15 | 5 / 0.5 | Re-scope recommended |
| 4.6 | Calibrate distance on the IMX708 (`tools/calibrate.py`), validate at 1-5 m, enable in full only | FR-02 | 6 + field time | Keep core direction-only |
| 4.7 | Emotion: obtain a licensed FER model, add it to the full release, validate; **or** formally drop it | FR-06 | 8 / 0.5 | Re-scope recommended |
| 4.8 | Colour validation on real frames, then enable in full | FR-03 | 4 | |
| 4.9 | Physical glasses input: either GPIO buttons on the Pi (code exists; wiring + test) or an XIAO ESP32-S3 BLE/Wi-Fi button protocol (new) | hardware brief | 4 (GPIO) / 20+ (XIAO) | Use GPIO for the demo |
| 4.10 | TLS + token rotation for the API | NFR-05/06 | 8 | Or document as a known limitation |
| 4.11 | GPS navigation, Spring Boot backend, 100-client WebSocket, battery life, CLIP, voice commands, AI HAT+ | FR-16, NFR-09/10, brief | — | **Re-scope formally** in the report as future work; not feasible before graduation |

## Phase 5: Hardware validation and final demonstration (≈ 30 h, most on the Pi)

| ID | Task | Depends on | Est. h |
|---|---|---|---|
| 5.1 | Connect and verify a speaker (USB/Bluetooth) | — | 1 |
| 5.2 | Install core with `--keep-system-torch`; `verify_pi.sh` (fixed version) all PASS | 1.7, 1.8, 2.3, 5.1 | 3 |
| 5.3 | `PERFORMANCE_AUDIT.md` §5 steps V1-V5 (model sweep, accuracy parity, camera, live pipeline) | 5.2 | 4 |
| 5.4 | V6 audio latency, V7 walk-toward trials, V8 soak (1 h + overnight) | 5.3, 1.1, 2.1 | 6 |
| 5.5 | V9 failure injection (camera power-off, kill -STOP, speaker unplug, Wi-Fi down during dry-run SOS) | 5.2 | 3 |
| 5.6 | Full edition: OCR on 20 real signs (AR/EN), faces with consenting people (false-accept count) | 5.2, 4.4 optional | 5 |
| 5.7 | Mobile on one Android device: pairing, status, SOS dry run, reconnect after a Pi reboot | 2.3, 2.9 | 3 |
| 5.8 | One consented live Telegram SOS (P-12), then return to dry run | 1.4, 1.5, written consent | 1 |
| 5.9 | Demo script rehearsal ×3, with a scripted fallback for each failure | all above | 4 |

## Totals and critical path

| Phase | Estimate |
|---|---|
| 1 Critical | ≈ 22 h |
| 2 Stability/integration | ≈ 30 h |
| 3 Performance | ≈ 14 h |
| 4 Missing features (recommended subset 4.1-4.4, 4.6, 4.9-GPIO, re-scope the rest) | ≈ 33 h |
| 5 Hardware + demo | ≈ 30 h |
| **Recommended total** | **≈ 130 h** (≈ 3-4 weeks full time) |

Critical path to a safe demo:
1. Phase 1 (1.1-1.8) and 2.3.
2. Then 5.1 → 5.2 → 5.3 → 5.4.
3. 2.1 and 2.2 must be done before 5.4, so latency numbers reflect the final voice design.

Everything in Phase 4 except 4.1-4.2 can run in parallel with Phase 5.

Re-scope document (≈ 3 h, write first): list FR-06, FR-09, FR-15 (WebSocket), FR-16, NFR-05, NFR-06, NFR-09, NFR-10 with what exists instead and why, so the examiners see deliberate decisions rather than gaps.
