# BASIRA — Mobile OCR Readiness Matrix

> **Superseded (2026-12-14):** the native on-device OCR described here (ML Kit / Apple Vision) was replaced by
> cloud reading through the phone. See `CLOUD_OCR_ARCHITECTURE.md`, `CLOUD_OCR_DEPLOYMENT_GUIDE.md` and
> `CLOUD_OCR_TEST_RESULTS.md`. Kept for the record; the job system it describes is still the base.

Status legend:
**Tested**: implemented and covered by automated tests (deterministic stand-ins for OCR engines).
**HW pending**: implemented; needs the Pi, the phone, or both to validate.
**Partial**: some of the requirement is done (what is missing is stated).
**Blocked**: cannot be done without a decision or a resource.
**Not done**: deliberately not implemented.

| Area | Requirement | Status | Evidence / what is missing |
|---|---|---|---|
| Audit | Repository audit, 10 questions | Tested | `MOBILE_OCR_ARCHITECTURE_AUDIT.md` |
| Providers | Evaluation A–D, selection, abstraction | Tested | `OCR_PROVIDER_COMPARISON.md`, `mobile/src/ocrProviders.js` |
| Pi jobs | States, ids, timestamps, attempts, failure codes | Tested | `perception/ocr_jobs.py`, 40+ unit tests |
| Pi jobs | Atomic claim, one claimer, idempotent result, claim lapse, cancel, timeout, retries, busy, rate limit, stale-result rejection | Tested | `tests/test_mobile_ocr.py` |
| Pi jobs | Restart recovery | Tested | by design: in-memory jobs and images are forgotten (no retention); phone gets 404/409 |
| Camera | Fresh-frame verification (all adapters) | Tested | `CaptureCamera.capture_still`; frozen camera refused |
| Camera | IMX708 autofocus scan, bounded wait, focus held for the still, continuous AF restored on error | HW pending | logic tested against the picamera2 fake; `switch_mode_and_capture_request` signature not verified on the device |
| Camera | Mode-switch pause measured and exposed | HW pending | `still_interruptions_ms` → `/diagnostics`; no Pi measurement yet |
| Camera | Resolution comparison 1280×720 / 1920×1080 / 2304×1296 | Blocked (hardware) | configurable via `BASIRA_CAMERA_STILL_WIDTH/HEIGHT`; benchmark procedure in the performance doc |
| Camera | Quality checks (dark, overexposed, blur, low contrast) | Partial | measured and stored; advice only after no-text; thresholds provisional, not validated on IMX708 text photos |
| API | Authenticated `/ocr/*` routes, claim tokens, binary JPEG, no-store, size limits, path validation | Tested | `MOBILE_OCR_API_CONTRACT.md`; 10 routes × 401 tests |
| Mobile | Provider capability detection, worker, consent, retries, cancellation, network loss | Tested | `mobile/tests/ocr.test.mjs` (29), OCR contract test against the real server |
| Mobile | Native module: ML Kit Latin (Android) | Dev, not compiled | written; prebuild autolinks it, but the Gradle compile stopped at a failed NDK download (environment), so the Kotlin is **not compiled**; never run on a phone |
| Mobile | Native module: Apple Vision (iOS) | HW pending | written, **not compiled** (needs macOS + Xcode) |
| Mobile | Temporary image cleanup | Tested | no files are ever written; the picture is held in memory only |
| Mobile | Background execution | Not done | **foreground only**, by design and documented; the glasses detect a missing phone within 20 s |
| UI | OCR panel: Read, status, provider, text, language, duration, cancel, retry, read aloud, clear | HW pending | `mobile/src/OcrPanel.js`; JS bundles for Android and web; not seen on a device |
| UI | Arabic interface, RTL | Partial | OCR panel only (follows the glasses' language); the rest of the app stays English |
| UI | Dark and light themes | Not done | the app has one (dark) colour scheme; the OCR panel matches it. A light theme is an app-wide redesign |
| UI | Screen readers, labels, large targets, dynamic type | HW pending | labels, hints, live regions, ≥ 52 px targets, system font scaling; TalkBack/VoiceOver not tested |
| Settings | Worker on/off, offline-only, cloud consent, preferred language, privacy text | Tested | `mobile/src/ocrSettings.js` |
| Settings | "Automatic spoken results" toggle | Not done | the glasses always speak a result (as before); mute exists. "Read aloud" repeats on request |
| Voice | "Read this text / Can you read this / Read the text in front of me" end to end | Tested | simulated phone; acknowledgement first, single result, failures = failed session |
| Voice | No phone / timeout / cancellation / Arabic with English voice / unsupported language | Tested | `test_voice_question_*` |
| Voice | Vosk transcription and Bluetooth recording issues | Not done | out of scope by the brief; not investigated here |
| Safety | Danger warnings interrupt OCR narration, narration resumes, no duplicate | Tested | real `VoiceEngine` queue test |
| Safety | OCR text cannot trigger SOS / settings / commands | Tested | `test_recognised_text_never_triggers_sos_or_settings` |
| Safety | Distance off, SOS dry run, no new perception features enabled | Tested | profiles unchanged except OCR keys; tests run in dry run |
| Fallback | Modes off / pi_easyocr / mobile; never silent cloud; no automatic EasyOCR fallback | Tested | `Config.OCR_PROVIDER`; `chooseProvider` |
| Cloud | Owner-run HTTPS OCR service | Blocked | needs a GCP project, billing and a reviewed service; client + consent implemented |
| Arabic | Offline Arabic on Android | **Blocked** | ML Kit has no Arabic; needs an evaluated offline engine (Tesseract / PaddleOCR) or cloud |
| Benchmark | Reproducible tool, CER/WER/exact/detection/FP, latency median/p95 | Tested | `scripts/evaluation/ocr_benchmark.py`, `tests/test_ocr_benchmark.py` |
| Benchmark | Real corpus results on Pi + phone | Blocked (hardware) | only x86 EasyOCR on 6 rendered images measured |
| Deployment | Profiles, `.env.example`, verify check, rollback | Tested | `test_deployment.py`, `test_pi_migration.py` |
| Deployment | Release build of this branch | HW pending | built and validated after commit (see test results); not installed on the Pi |

## Verdict

| Level | Reached? |
|---|---|
| Development ready | **Yes.** Pi and app logic complete, tested, documented |
| Integration ready | **Yes, in software.** Real API server + real app client + real voice queue tested together, with a scripted OCR engine |
| Ready for supervised hardware testing | **Not yet.** First the Android native build must compile (install NDK 27.1.12297006). Then English on Android is ready for supervised testing with the checklist in `MOBILE_OCR_DEPLOYMENT_GUIDE.md`. Arabic on Android: no offline path |
| Validated on real hardware | **No.** Nothing in this work has run on the Pi or a phone |

BASIRA is not validated for unsupervised mobility assistance; software tests cannot establish that.
