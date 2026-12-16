# BASIRA — Mobile OCR Implementation Report

> **Superseded (2026-12-14):** the native on-device OCR described here (ML Kit / Apple Vision) was replaced by
> cloud reading through the phone. See `CLOUD_OCR_ARCHITECTURE.md`, `CLOUD_OCR_DEPLOYMENT_GUIDE.md` and
> `CLOUD_OCR_TEST_RESULTS.md`. Kept for the record; the job system it describes is still the base.

Branch `basira-mobile-ocr` (worktree `C:\Users\Mohanad sherif\dev\basira-mobile-ocr`), based on
the deployed Full edition `4020304`.

**History note.** During this work, the user committed the in-progress Pi-side files on
`basira-phase1-safety-fixes`, together with unrelated files, then switched the main checkout to
`main`: `4c28cf7` (audit/agent docs), `5dea87e` (includes `ocr_jobs.py`, `ocr_capture.py`,
camera, config, phrases, plus `server.py`, `basira-mobile-voice.zip`, `yolo26n.pt`) and
`7022fab` (API server, controller, voice assistant). The feature branch starts from `7022fab`,
and every later change is on `basira-mobile-ocr` only. The main checkout was not touched after
the switch.

## What was built and why

EasyOCR on the Pi took 8–49 s per still and read handwriting badly. Reading now becomes a
**job** that the glasses hand to the paired phone. The glasses still own everything
safety-critical: camera, detection, warnings, voice commands, authentication, speech and SOS.
The phone only converts a JPEG into text, using an on-device engine. The deployed behaviour is
unchanged until `BASIRA_OCR_PROVIDER=mobile` is set.

## Changed files

### Raspberry Pi (Python)

| File | Purpose |
|---|---|
| `src/basira/perception/ocr_jobs.py` (new) | `OcrJobManager`: states, atomic claim with random claim token, idempotent results, claim lapse + bounded retry, deadline/expiry reaper thread, cancel, one-job-at-a-time, rate limit, worker presence (heartbeat + long poll), result validation and Unicode sanitising, `on_finished` exactly once. The JPEG lives in memory only. |
| `src/basira/perception/ocr_capture.py` (new) | Quality measures (brightness, contrast, clipping, Laplacian sharpness, edges) with provisional hints; bounded JPEG encoding under a byte limit. |
| `src/basira/camera/sources.py` | `capture_still()`: fresh-frame guarantee for every adapter; CSI: bounded AF scan, focus held for the still, `switch_mode_and_capture_request` with metadata, continuous AF restored in `finally`, mode-switch pause recorded. `capture_high_resolution()` is unchanged. |
| `src/basira/control/controller.py` | `ocr_mode` (off / pi_easyocr / mobile); `_read_on_phone` (fail fast without a phone; capture + publish); `_on_ocr_finished` (single place a phone result is spoken; English-only filter for the voice assistant; spoken-length cap; failure → specific phrase); `repeat_read`, `cancel_read`, `ocr_status`; EasyOCR path unchanged except that it is recorded as a job with its own 180 s deadline. |
| `src/basira/api/server.py` | `/ocr/*` routes (see the API contract), binary JPEG reply, error codes, quiet handling of clients that disconnect during a long poll. |
| `src/basira/voice_assistant/assistant.py` | Read waits for the job's real outcome (phone mode: job deadline + 5 s); a failed reading is a **failed** session (`read_unavailable` / `read_failed` / `read_timeout`), never `done`; cancelling a voice reading cancels the phone job. |
| `src/basira/config.py` | `BASIRA_OCR_PROVIDER` (default `pi_easyocr`), job timeout, claim seconds, attempts, worker staleness, rate limit, JPEG quality/size, `BASIRA_OCR_ALLOW_CLOUD` (default false), autofocus switches, spoken-length cap; validation. |
| `src/basira/speech/phrases.py` | 8 new bilingual phrases (no phone, timeout, camera, cancelled, language, too dark, hold still, failed); pre-synthesised with the others. |
| `config/profiles/basira-full.env`, `basira-core.env`, `.env.example` | Explicit OCR keys; defaults keep the deployed behaviour (full: `pi_easyocr`; core: off, with the phone as an opt-in that needs no EasyOCR). |
| `scripts/deploy/verify_pi.sh` | New check: text-reading settings valid (both editions). |
| `scripts/evaluation/ocr_benchmark.py` (new) | Same corpus, same scoring for every provider; CER/WER/exact/detection/no-text FP, latency median/p95, init/CPU/RSS; `pi_easyocr`, `results:<json>`, `live:<url>`. |
| `benchmarks/ocr_corpus/*` (new) | Corpus manifest template and capture rules (photos are never committed). |
| `benchmarks/results/mobile_ocr/*` (new) | Measured x86 EasyOCR results on the rendered samples. |

### Phone (Expo SDK 57, React Native 0.86.3)

| File | Purpose |
|---|---|
| `mobile/modules/basira-ocr/` (new) | Local Expo module. Android: ML Kit Text Recognition v2 Latin, **bundled** model (offline), in-memory decode, no confidence invented. iOS: Apple Vision accurate, languages from `supportedRecognitionLanguages()`, real confidence. `index.js` uses `requireOptionalNativeModule`, so it is null in Expo Go and on web. |
| `mobile/src/ocrProviders.js` (new) | Provider abstraction; native provider from the module's own capabilities; HTTPS-only cloud provider with error classification. |
| `mobile/src/ocr.js` (new) | Worker (long poll → claim → raw JPEG → recognise with timeout → result with idempotent retry; provider cooldown; no busy loop; cloud never announced or used without consent on both sides); provider selection; Read Text flow; English/Arabic strings. |
| `mobile/src/ocrSettings.js` (new) | Preferences + cloud token in secure storage; private defaults; consent only valid with a cloud mode and an HTTPS service. |
| `mobile/src/OcrPanel.js` (new) | Accessible OCR section: Read Text, live status, cancel, result (per-line RTL), provider/language/duration, read aloud, retry, clear; reading settings. |
| `mobile/App.js` | Mounts the panel; runs the worker only in the foreground while connected. |
| `mobile/src/api.js` | OCR client calls; binary JPEG download with claim header, type and size checks; base64 only for the in-process hand-off to native code; error `code` passed through. |
| `mobile/app.json` | `android.package` / `ios.bundleIdentifier` = `org.basira.glasses` (needed for any native build; change before publishing). |
| `mobile/package.json` | `npm test` includes `tests/ocr.test.mjs`. |

### Tests

`tests/test_mobile_ocr.py` (66), `tests/test_mobile_ocr_contract.py` (1, runs
`mobile/tests/ocr_contract.mjs` against the real server), `tests/test_ocr_benchmark.py` (3),
`mobile/tests/ocr.test.mjs` (29); `tests/fake_picamera2.py` extended with AF metadata and
`switch_mode_and_capture_request` (signature per picamera2 main, not verified on the device).

## Bugs found and fixed during the work

1. With a still CORS header added, an existing strict CORS test failed: the header was reverted,
   since the web build runs no worker.
2. The worker spun in a busy loop when a poll returned at once with no jobs (found by a test
   running out of memory). Fixed with a minimum gap.
3. A client disconnecting during a long poll printed a traceback per occurrence. It is now handled quietly.
4. **The reaper treated a local EasyOCR job as a lapsed phone claim**, so every Pi reading's record
   would have been marked `failed` within half a second, and expired after 25 s. It was found by a
   new test. Fixed: only phone-claimed jobs can lapse, and local jobs get a 180 s deadline.
