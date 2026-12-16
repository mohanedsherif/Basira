# BASIRA mobile OCR: test results

> **Superseded (2026-12-14):** the native on-device OCR described here (ML Kit / Apple Vision) was replaced by
> cloud reading through the phone. See `CLOUD_OCR_ARCHITECTURE.md`, `CLOUD_OCR_DEPLOYMENT_GUIDE.md` and
> `CLOUD_OCR_TEST_RESULTS.md`. Kept for the record; the job system it describes is still the base.

Branch `basira-mobile-ocr`. Commits tested: `54c8b16`, `aecd366`, `b40e8eb`. Machine: Windows 11
development PC, repository Python venv, Node from the mobile project. **No test in this file ran on
the Raspberry Pi or on a phone.**

## Summary

```
                      before (4020304)        after (b40e8eb)
 Python (pytest)      940 pass / 4 fail / 4 skip   1010 pass / 4 fail / 4 skip  (940 + 70 new; 351 s)
 Mobile (node:test)   58 / 58                 87 / 87
 Android JS bundle    -                       604 modules, OK
 Web bundle           -                       217 modules, OK
 Native Android       -                       NOT COMPILED (NDK download failed)
 Release archive      -                       basira-full-b40e8eb.tar.gz built, 496 MB
 Hardware             not run                 not run (pending, see deployment guide sect. 5)
```

The 4 Python failures, before and after, are the same 4 NCNN tests:
`test_exported_model_matches_pytorch[224]`, `[320]`, `[416]` and
`test_thread_settings_survive_ultralytics_reset`. Windows App Control blocks the ncnn DLLs on this
PC, so they cannot run here; they run on the Pi. No other test failed.

## New tests

| File | Tests | Covers |
|------|------:|--------|
| `tests/test_mobile_ocr.py` | 66 (44 functions, some parametrised) | Job state machine (create, claim, lapse, retry, max attempts, expiry, cancel, idempotent and conflicting results, history), result parsing and limits, text cleaning (bidi controls, control characters, ZWNJ/ZWJ kept), script detection, rate limit, worker heartbeat and staleness, long poll, the reaper (incl. the regression where local EasyOCR jobs were reaped as lapsed claims), still capture with autofocus on the fake Picamera2 (AF settles / never settles / lens position held / AF mode restored / pause recorded), capture quality hints, controller modes (off, pi_easyocr unchanged, mobile, no phone online, timeout, cancel, repeat, English-only filtering, spoken-length budget), voice assistant mobile path and failure states, untrusted text never triggering SOS or commands, API routes with auth, claim header and error codes, config validation |
| `tests/test_mobile_ocr_contract.py` | 1 | Runs the JS worker contract (`mobile/tests/ocr_contract.mjs`) against a real Pi API server in-process: poll → claim → image → result → spoken |
| `tests/test_ocr_benchmark.py` | 3 | CER/WER with Arabic normalisation, summary with pending markers, results-file provider |
| `tests/test_mobile_contract.py` | (changed) | Now also runs `mobile/tests/ocr.test.mjs` |
| `mobile/tests/ocr.test.mjs` | 29 | Provider choice and consent gating (cloud never chosen without Pi permission + phone consent + https endpoint + token), line normalisation, failure codes, worker loop (claim, submit retries, no retry on 4xx, provider cooldown, minimum poll gap so instant empty polls cannot busy-loop), settings sanitising, RTL detection, job descriptions |

## Integration

- The JS↔Python contract test drives the real `ThreadingHTTPServer` with the real mobile `api.js` and
  `ocr.js` code: passed.
- Simulated phone thread against the controller (inside `test_mobile_ocr.py`): end-to-end job
  completes, the result is spoken once, a duplicate submit is idempotent, and of concurrent claims
exactly one wins.

## Regression

- Full Python suite: see the summary. Existing OCR tests for Pi EasyOCR pass unchanged; the default
  provider `pi_easyocr` keeps the old path.
- `test_cors_preflight` caught an early change (adding `x-basira-claim` to CORS headers). That
  change was reverted; the web build runs no worker.
- Mobile suite: all 58 earlier tests still pass.

## Builds

- `npx expo export --platform android`: 604 modules bundled.
- `npx expo export --platform web`: 217 modules bundled; the native module is optional, so web and
  Expo Go load without it.
- Native Android: `npx expo prebuild --platform android` succeeded and autolinked `basira-ocr`.
  `gradlew :basira-ocr:compileDebugKotlin` then **failed before compiling anything**. Configuring
  `:app` tried to auto-install Android NDK 27.1.12297006, and the download failed with "Connection
  reset". The NDK is not installed on this PC. **The Kotlin module has not been compiled.** To
  retry, install "NDK (Side by side) 27.1.12297006" in Android Studio's SDK Manager, then run
  `npx expo run:android`. Kotlin compile errors are still possible.
- iOS: not built (needs a Mac). The Swift module is unverified by any compiler.
- `build_release.py --edition full --archive` from `b40e8eb`: 151 app files, 19 model files,
  archive 496 MB, sha256 `24859a2d350ae4d8d16f360007bee92de3975d04b0b1e0e7640aee58a8d0cfc5`.

## Measured OCR accuracy (x86 only)

See `MOBILE_OCR_PERFORMANCE_BENCHMARK.md`: Pi EasyOCR code on this PC, 6 rendered samples, CER 0.
Rendered samples are clean and say nothing about camera photos. Phone accuracy and all Pi timings
are pending.

## Not tested

- Anything on the Raspberry Pi 5 or the IMX708 (real autofocus, real still-capture pause).
- Anything on a real phone (ML Kit or Apple Vision output, timings, battery, backgrounding).
- Arabic recognition on a phone: Android has no offline Arabic model in ML Kit; iOS untested.
- Cloud provider against a real endpoint (none exists; it is disabled by default).
- Vosk "read" voice command on real audio.
