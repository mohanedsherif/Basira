# BASIRA — Graduation Readiness

Audit date: 2026-11-21 · Commit `c2db1a4`

## 1. Required vs actual (summary of `FEATURE_GAP_MATRIX.md`)

| Group | Requirements | Implemented and tested in simulation | Partial | Disabled / broken | Missing | Run on the Pi |
|---|---|---|---|---|---|---|
| AI detection (FR-01…09) | 9 | FR-01, FR-08 | FR-02, FR-04, FR-07 | FR-03, FR-06, FR-09 | FR-05 | 0 |
| Voice (FR-10…14) | 5 | FR-10, FR-14, FR-12 (with defects) | FR-11, FR-13 | — | — | 0 |
| Mobile (FR-15…20) | 6 | — | FR-15, FR-17, FR-18, FR-19, FR-20 | — | FR-16 | 0 |
| NFR-01…10 | 10 | NFR-03, NFR-07 | NFR-08 | — | NFR-05, 06, 09, 10 | 0 (NFR-01/02/04 untested) |

## 2. Demo blockers (must be resolved before any live demonstration)

| # | Blocker | Why it blocks | Fix |
|---|---|---|---|
| D1 | **No speaker on the Pi** (ENV-04) | The product's only output channel; nothing can be heard | Connect a USB or Bluetooth speaker; verify the PipeWire sink (Roadmap 5.1) |
| D2 | **Basira is not installed on the Pi; nothing has been measured there** | Any claim of real-time on-device operation is unsupported | Roadmap 5.2-5.4 |
| D3 | **Mute silences danger warnings** (BUG-001) | A visible safety defect if an examiner presses Mute | Roadmap 1.1 |
| D4 | **SOS state inconsistencies** (BUG-002, BUG-003) | The app can show "Cancelled" for a delivered SOS, or do nothing on a repeat press | Roadmap 1.4, 1.5 |
| D5 | **Danger-alert suppression** (BUG-004, BUG-013) | With two hazards, the second one gets no "stop"; close furniture is never "danger" | Roadmap 1.2, 1.3 |
| D6 | Phone cannot reach the API by default (BUG-009) | The mobile part of the demo fails at pairing | Roadmap 2.3 |
| D7 | Validation can report PASS for a silent speaker and failed tests (BUG-005/007) | You could demonstrate on a configuration that looks verified but isn't | Roadmap 1.8 |

## 3. What can be demonstrated safely today

On the **Windows development machine**, labelled as such:
- **Object detection with direction:** YOLO11n NCNN on webcam or recorded video. Desktop 15.5 ms per frame at 416 px. **This is a desktop measurement, not Raspberry Pi performance.**
- **Spoken alerts with priority and interruption, in English and Arabic** (Piper voices), as long as Mute is not used (BUG-001).
- **Temporal confirmation, stale-frame suppression, camera-lost warning** (simulation / unplugging a webcam).
- **OCR in Arabic and English** (full feature set on Windows), **face recognition** with enrolled, consenting people.
- **SOS in dry-run mode** from the API: record, history, wording that does not claim delivery. Do not use cancel during the demo (BUG-002).
- **Mobile app connected to the Windows backend** (bind to the LAN IP manually): status, detections, mute/language, SOS dry run.
- **Deployment engineering:** release build with checksums, lock files, torch/NMS gate, emulated ARM64 install log, test suite (474 passed / 2 skipped / 1 environment failure; mobile 8/8).

## 4. Demonstrable only after further testing

- The full loop on the Raspberry Pi with the IMX708 (after D1, D2): live detection, spoken warnings, measured FPS and latency.
- systemd auto-start, watchdog and restart after a crash.
- GPIO buttons (code exists; needs wiring and a test on the Pi).
- One consented real Telegram SOS.
- Distance in metres (needs IMX708 calibration; keep it off otherwise).
- OCR and faces on the Pi (time and memory unknown).

## 5. Cannot be demonstrated yet

- Night-vision enhancement (FR-05): no code.
- Emotion recognition (FR-06): no model file.
- GPS navigation (FR-16), SMS/push SOS and SOS with location (FR-17), app face enrolment (FR-20).
- Voice commands / microphone (no code; no microphone on the Pi).
- XIAO ESP32-S3 glasses integration, Bluetooth, battery management, AI HAT+, CLIP.
- Stairs or door detection: the COCO model has no such classes.
- HTTPS/JWT security (NFR-05/06), Spring Boot backend (NFR-10), 4 h battery (NFR-09).

## 6. Remaining work before a safe graduation demonstration

Minimum set, from `REMEDIATION_ROADMAP.md`:

| Order | Item | Est. h |
|---|---|---|
| 1 | Re-scope document for requirements that will not be built | 3 |
| 2 | Phase 1 (1.1-1.8) | 22 |
| 3 | API binding / pairing (2.3), person-alert fix (2.4), voice worker and language cache (2.1, 2.2) | 14 |
| 4 | Speaker + Pi install + verify + baseline measurement (5.1-5.4) | 14 |
| 5 | Failure injection (5.5) and mobile on a device (5.7) | 6 |
| 6 | Low-light (4.1) and SOS location (4.2): these close two visible report requirements cheaply | 11 |
| 7 | Rehearsal with fallbacks (5.9) | 4 |
| | **Minimum to a safe demo** | **≈ 74 h** |

## 7. Readiness verdict

**Not ready for a live demonstration on the glasses hardware. Ready for a supervised desktop demonstration**, provided Mute and SOS-cancel are avoided and every performance figure shown is labelled "desktop".

The software foundation is strong: architecture, tests, honest safety wording, deployment integrity. The gap is hardware validation and roughly a dozen focused fixes. Several report requirements must be formally re-scoped rather than silently left unmet.

Suggested demo narrative: "Desktop-validated pipeline → Pi deployment with verified integrity → measured Pi numbers (once V1-V8 are done) → known limitations and re-scoped requirements."
