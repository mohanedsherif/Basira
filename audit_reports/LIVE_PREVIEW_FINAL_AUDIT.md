# Live camera preview: final corrective audit

Branch `basira-mobile-ocr` (worktree `dev/basira-mobile-ocr`). Date: 2026-12-15.

**Status in one line:** the implementation is complete and passes every automated test on the
development PC. **Hardware acceptance has not happened.** Nothing has been run on:
- the Raspberry Pi;
- an Android phone;
- the real IMX708 camera;
- a real cloud OCR reading.

Those checks are listed in "Hardware validation" below, with their acceptance criteria.

## 1. Findings and resolutions

Line numbers refer to the committed revision named in section 5.

### Phase 1: frontend runtime correctness

| # | Finding | Resolution | Location |
|---|---|---|---|
| F1 | **Release blocker.** `DiagnosticsPanel.js` used `previewAllowed` and `previewShown` without declaring them. The first diagnostics answer threw `ReferenceError` and the view crashed. The bundles still built, because bundlers do not check free variables. | Both are now declared from `previewAvailability(...)`. A component test renders the panel, and it fails with exactly that ReferenceError when the two declarations are removed (6 tests fail; checked). | `mobile/src/DiagnosticsPanel.js:73-77` |
| F2 | Older firmware, a disabled preview, a disconnection and an available preview were not told apart. An old `/diagnostics` without a `preview` field counted as "allowed". | `previewAvailability()` returns `available`, `disabled` (with how to enable it), `unsupported` or `disconnected`. The switch is disabled and the reason is shown. | `mobile/src/preview.js:272`, `DiagnosticsPanel.js:73-100` |
| F3 | Only helper functions were tested. | New component tests run the real `LivePreview` and `DiagnosticsPanel` code: compiled with Babel's JSX transform and rendered by a small hook renderer (`tests/component/`). There are 17 tests, covering initial render, switching on and off at 5 and 10 FPS, and every race below. | `mobile/tests/components.test.mjs`, `mobile/tests/component/*.mjs` |
| F4 | The frame id was acknowledged when it was **received**, not when it was shown. If a picture failed to decode, the phone said it already had that frame, so the glasses replied `unchanged` from then on and the screen stayed frozen. | `after` is now the frame **on screen**. Only `loaded(seq)` (from `onLoad`) moves it. A decode error drops the picture without acknowledging it, so the next request returns a picture again. | `mobile/src/preview.js` `createPreviewSession` (`loaded` at line 203, query at line 253) |
| F5 | There was no recovery from an `onLoad` that never arrives. | A decode watchdog (3 s) drops the pending picture. After 3 failures in a row the screen says the phone cannot show the pictures. | `preview.js` `DECODE_TIMEOUT_MS`, `MAX_DECODE_FAILURES` |
| F6 | Late callbacks could replace newer pictures, and a frame id reused after a restart of the glasses was treated as the same frame. | Every received picture gets a phone-side sequence number. Callbacks for any other sequence are ignored, and the `<Image>` elements are keyed by that number. The glasses send a per-process `session`. A reply from another session drops the old picture, and the server returns `unchanged` only when the session matches as well. | `preview.js` `loaded`/`decodeFailed`/`onReply`, `LivePreview.js:84`, `api/preview.py:90` and `snapshot` |
| F7 | Pending images were not bounded: new replies could keep arriving while a picture was still decoding. | At most one picture is pending. While it decodes, `canRequest()` holds the next request back. | `preview.js:256` |
| F8 | On unmount, backgrounding and disconnection the request in flight was abandoned but kept running. | `api.js` accepts an `AbortSignal`. The loop aborts the request in flight on `stop()`, which runs on unmount, backgrounding, disconnection, an fps change and a client change. | `mobile/src/api.js:41-66, 164`, `preview.js` `startPreviewLoop.stop` |
| F9 | An `inactive` app (iOS app switcher, incoming call) still requested pictures, because only `background` paused them. | Requests run only when `AppState` is `active`. A component test starts the app in `inactive` and checks that no request is sent. | `LivePreview.js:36` |
| F10 | Frozen or disconnected pictures could be shown as live: the last picture stayed on screen with no indication. | A LIVE / PAUSED / NOT LIVE badge appears on the picture. LIVE requires an answer within 2.5 s and a shown frame under 2 s old, and is re-checked every 500 ms even when no answer arrives. Otherwise the picture is dimmed or removed. A disconnection unmounts the preview. | `preview.js` `view()`, `LivePreview.js`, `DiagnosticsPanel.js:77, 121` |
| F11 | A new connection kept the previous choice and the previous picture. | When the client changes, the switch is reset to off and the diagnostics state is cleared. The preview session belongs to the client. | `DiagnosticsPanel.js:45-50` |

### Phase 2: backend concurrency (`PreviewService._fresh_encoding`)

| # | Finding | Resolution | Location |
|---|---|---|---|
| B1 | The time, cached identity and rate limit were checked once, before the lock, using the request's arrival time. | After the encode lock is acquired, the OCR state, the newest detector frame, the cache and the **current** monotonic time are all checked again. | `api/preview.py` `_fresh_encoding` |
| B2 | A delayed request could overwrite a newer cached frame. | An encoding is published only if no frame with the same or a higher id is cached and the cache was not invalidated meanwhile (generation counter). Otherwise it is discarded and counted in `discarded_encodes`. | `_fresh_encoding`, publish block |
| B3 | Encodes at most one at a time. | A single non-blocking `_encode_lock`; tests check that at most one encode runs at once. | `_encode_lock` |
| B4 | The global rate limit was not guaranteed under simultaneous requests or right after the cache was dropped. | The encode slot is reserved (`_last_encode_at`) under the state lock before encoding. With no usable cache inside the interval the answer is `busy`, never an extra encode. | `_fresh_encoding` (the `busy` branch) |
| B5 | The first encode used a blocking acquire for every request that found no cache, so waiting threads were unbounded. | At most `MAX_WAITERS` (4) wait, each for at most `FIRST_ENCODE_WAIT_S` (0.5 s) and only until the current encode attempt ends. Every other request gets `busy` at once. | `_wait_for_other_encode` |
| B6 | There were no multithreaded tests. | Deterministic tests with barriers, gated encoders and controlled clocks, plus 4 authenticated HTTP clients at 10 FPS against a detector running at 15 FPS. | `tests/test_preview_concurrency.py` |

### Phase 3: camera buffer ownership

| # | Finding | Resolution |
|---|---|---|
| C1 | Zero-copy sharing relied on an unenforced assumption, and the earlier proof (`assert shared is frame`) showed sharing, not safety. | `FrameBuffer._publish` now **enforces** the contract (`camera/frames.py:28-72`). A frame that does not own its memory is copied once (`ownership_copies`), and every published frame is made **read-only**, so any consumer that writes into it raises `ValueError` instead of silently changing what the detector or the preview reads. |

Evidence that previously published arrays are never overwritten or released during an encode:
1. **Every producer allocates a new array per frame.**
   - Picamera2 (production): `Picamera2Camera._read` calls `capture_array("main")`, which calls
     `CompletedRequest.make_array`. In picamera2 0.3.39 (the current PyPI release, source read for
     this audit), that is
     `with MappedArray(self, name) as m: return np.copy(m.array)` (or `np.ascontiguousarray`),
     with the comment "We don't want to send out an exported handle to the camera buffer, so
     we're going to have to do a copy". The returned array owns its memory, and the DMA buffer
     goes back to libcamera without being shared.
   - `cv2.VideoCapture.read`, `cv2.imread` and `cv2.imdecode` (MJPEG) allocate per call.
   - The synthetic source allocates with `np.full`.
   - The installed picamera2 on the Pi has not been inspected; that is check H1 below.
2. **No consumer writes into a published frame.**
   - Every frame consumer was read: the detector `_process_frame`, `_submit_depth`,
     `_submit_face`, the currency scan, `hazard_specialist.detect`, `clothing_color._region_color`,
     `color_detector`, `depth_estimator` and `tools/calibrate`.
   - Each one reads, resizes into a new array or copies first (`frame.copy()` for faces and
     currency). Model inference receives a resized copy.
   - The read-only flag now turns any future violation into an immediate error. The full test
     suite passes with it, so nothing in the code base wrote into published frames.
3. **Lifetime.** The detector keeps `(frame, frame_id, boxes, info)` in one tuple, and the encoder
   holds a Python reference, so the array cannot be freed while it is encoded. The boxes list is
   never modified after publication; the clothing write happens before it.
4. **Tests.**
   - Published frames are read-only, while copies stay writable.
   - A frame on foreign memory (a `bytearray`) is copied, and changing that memory afterwards does
     not change the published pixels.
   - The real image-folder, synthetic and `imdecode` paths produce owned arrays.
   - Concurrency: a camera thread publishes as fast as it can, the real `DetectorThread` processes
     the frames, and 4 threads encode previews at the same time for 1.5 s. Every served JPEG is
     decoded, and its grey level must match its `frame_id`; its box (from a model whose box
     depends on the pixels) must match the same frame. No mismatch occurred, with
     `ownership_copies == 0`.
   - The zero-copy path is therefore kept: on all real adapters it costs no copy.

### Phase 4: OCR and danger-warning priority

| # | Finding | Resolution |
|---|---|---|
| O1 | Check-then-encode race: OCR could begin after the check and before the encode or the reply. | OCR is checked at admission, again under the encode lock, again after the encode (an overlapping encode is discarded) and again before the reply (`snapshot`). Tests cover OCR starting **during** a gated encode and **after** the encode but before the reply. |
| O2 | An exception while reading the OCR state meant "not active" (fail open). | It now means `paused: "ocr_unknown"` (fail closed). |
| O3 | Old pictures survived OCR, camera loss or a detector stop. | Any non-busy pause drops the cached JPEG and bumps the generation counter. Frames older than `BASIRA_PREVIEW_STALE_S` are refused as `stale`, or as `camera` when the camera says it is disconnected. Recovery is tested: a fresh frame is served again. |
| O4 | Running work was not bounded. | The encode runs outside every detector and OCR lock, at nice +10 on Linux, one at a time, at most 10 per second, at 480 px. An encode that has started cannot be interrupted; its cost is measured as `encode_median_ms`. |
| O5 | The three-image `mobile_cloud` OCR, SOS, speech and the hazard policies are untouched by this work (the diff touches none of those files). | Tests with real `OcrJobs` cover cancellation and a capture failure followed by preview resumption. |

### Phase 5: privacy and resource protection

| # | Finding | Resolution |
|---|---|---|
| P1 | The server-side preview was on by default. | `BASIRA_PREVIEW_ENABLED` now defaults to **false** (`config.py:490`); the app switch still starts off. Enabling it for demonstrations is documented in `LIVE_PREVIEW.md` and `.env.example`. |
| P2 | The documentation said that disabling the preview stops every camera image from leaving the glasses. That was wrong: the OCR routes send the reading photographs. | Corrected in `config.py`, `api/preview.py`, `.env.example` and `LIVE_PREVIEW.md`. Disabling the preview closes **only** `/preview`. |
| P3 | Security controls. | Unchanged and tested: bearer token (401), private-network filter, strict CORS (allowed origin passes, unknown origin gets 403), `Cache-Control: no-store`. The new `session` parameter is validated (`[0-9a-f]{1,32}`, otherwise 400). |
| P4 | Logs and files. | `server.py` suppresses request logging (`log_message`). The only preview log line is "A phone is viewing". No `imwrite` or file write exists in `api/`, `camera/` or `detector.py`. The app has no file API on the preview path. |
| P5 | Native image caching was not examined. | Investigated without a phone: the pictures are `data:` URIs held in JS memory. Fresco (Android) uses its disk cache for network fetches; data URIs go through its in-memory pipeline, so decoded bitmaps may stay in its memory cache while the app runs. Browsers keep data-URI images in memory. Disk persistence is **not claimed absent**; it is check H7 below. |
| P6 | Memory bounds. | Server: one retained frame (the detector's tuple), one cached JPEG, at most 4 waiting threads. Phone: one shown and one pending picture. |
| P7 | Public exposure. | Nothing in this work adds a tunnel or relaxes a check. The documentation repeats: private networks only. |

### Phase 6: benchmark corrections (`scripts/benchmarks/benchmark_preview.py`)

| Required change | Done |
|---|---|
| Separate HTTP sessions per thread | The sampler, every poller and the OCR reader each create their own `requests.Session`. |
| Validate every response and metric | Status code, JSON and required keys are checked. Failures are counted per phase, with examples, and the script exits 1. |
| Actual elapsed duration | Each phase measures its own elapsed time. Rates divide by the elapsed time minus the paused seconds. |
| OCR does not distort the denominators | Paused (OCR or stale) seconds are tracked and excluded. Busy replies are counted separately. |
| Raw JPEG, base64 and HTTP body throughput | Three separate kbit/s figures. |
| Loopback labelled; LAN procedure | Reported as `"loopback": true` with a note. The LAN run is in section 6. |
| Phase-specific latency | Per-frame `inference_ms` and `frame_age_ms` sampled once a second (phase-specific). The glasses' rolling windows are reported as `rolling_*`. |
| Speech-start versus obstacle-to-audio | Labelled in the script and here; obstacle-to-audio is a physical test (H4). |
| Warm-up, repeats, reverse order | `--warmup`, `--repeat`, `--reverse` (off, 5, 10, 10, 5, off). |
| Argument ranges | Validated: `--seconds` 5–3600, `--fps` 1–10, `--warmup`, `--settle`, `--repeat`, `--base` scheme. Tested. |
| Paths of the installed release | `~/basira/app` and `~/basira/venv/bin/python`. |
| The priority test must not renice pytest | The test runs `lower_thread_priority` in a throwaway thread and checks that the runner's niceness is unchanged. |

## 2. New regression tests

- `tests/test_preview_concurrency.py`: 19 tests.
  - Simultaneous requests cause a single encode.
  - Bounded first-encode admission, and the time bound on waiting.
  - The global rate limit under 8 simultaneous clients, and right after the cache was dropped.
  - An older frame never replaces a newer one.
  - OCR during an encode, and OCR after the encode but before the reply.
  - Fail-closed OCR state.
  - OCR cancellation and capture failure, each followed by resumption.
  - Stale frame, camera loss and recovery; a missing timestamp.
  - Frame ownership (5 tests), including the concurrent pixel-and-box test.
  - 4 HTTP clients at 10 FPS.
- `tests/test_preview.py`: now 28 tests. New: opt-in default, session handling over HTTP, session
  validation, stale-threshold bounds, the non-runner priority test.
- `tests/test_benchmark_preview.py`: 12 tests (argument ranges, denominators, byte counts).
- `tests/test_mobile_contract.py` and `mobile/tests/contract.mjs`: the real Node client against
  the real server, now with the opt-in, `session`, and a frame id from another run.
- `mobile/tests/components.test.mjs`: 17 component tests (see F3).
- `mobile/tests/preview.test.mjs`: 16 unit tests:
  - cancellation;
  - the decode gate;
  - `busy`;
  - session acknowledgement and late callbacks;
  - clean stop;
  - availability;
  - 401.

## 3. Test results (development PC, Windows 11, Node 22.19, Python venv of the main checkout)

| Suite | Result |
|---|---|
| Full Python suite (`pytest`, worktree code, main checkout's venv) | **1109 passed, 5 skipped, 0 failed** (6 min 19 s). Of the skips: 1 is the Windows App Control policy blocking the LiteRT DLL, 2 are POSIX-only (unix sockets, file permissions), 1 needs Pi hardware, and 1 needs a Vosk model and a recording. |
| Earlier full run, same code before two small final edits | 1097 passed, **1 failed**, 4 skipped. The failure was `test_mobile_ocr.py::test_only_the_claim_holder_gets_the_image_or_posts_a_result`, an existing flaky test that this work does not touch. It builds a "wrong" token as `token[:-1] + "x"`. `token_urlsafe` ends in `x` about 1 time in 64, and then the "wrong" token is the real one. That file then passed 3 runs out of 3. The test is not fixed here, because the fix is outside this feature. |
| Preview tests alone (`test_preview.py` + `test_preview_concurrency.py`) | 45 passed, 3 runs out of 3 |
| Benchmark script tests | 12 passed |
| Cloud OCR backend (`cloud/ocr_backend`, its own venv) | **63 passed** |
| Mobile (`npm test`, in a clean `npm ci` copy) | **114 passed**: api 16, components 17, connection 13, credentials 12, diagnostics 7, ocr 23, preview 16, voice 10 |
| Component-test sensitivity | With the two missing declarations removed again, 6 component tests fail with `previewAllowed is not defined` |
| `npm ci` from `package-lock.json` | succeeds in a clean copy. The lockfile is unchanged (byte-identical), and `npm ls --all` reports 0 extraneous, 0 invalid and 0 missing packages. |
| Expo Doctor (`npx expo-doctor`) | 20/20 checks passed |
| `expo export --platform android --platform web` | both succeed: Android Hermes bundle 1.6 MB (621 modules), web 510 KB (223 modules). The preview code is present in both bundles. |
| End-to-end benchmark on the PC (real `python -m basira`, image-folder camera, YOLO PyTorch on CUDA, preview enabled, loopback, 20 s per phase, order off/5/10/10/5/off, one EasyOCR reading per phase) | 0 preview errors, 0 sampler errors, 0 speech failures. Detector 6.95–7.43 FPS in every phase. Preview 4.9 frames/s at 5 FPS and 6.6–6.95 at 10 FPS (capped by the detector). JPEG 8.4–8.8 KB. HTTP body 430 kbit/s at 5 FPS and 630–658 kbit/s at 10 FPS. Encode 0.27–0.32 ms. The preview paused during every reading (`paused_for_ocr` 2–5). No `read-only` error and no traceback in the application log. **PC numbers: they say nothing about the Pi.** |

## 4. Remaining risks

1. **Not run on hardware.** All numbers are from a PC; Pi CPU cost, real JPEG sizes and Wi-Fi
   behaviour are unknown until H2–H5.
2. **The picamera2 copy is verified only in the published 0.3.39 source**, not in the version
   installed on the Pi (H1). If an older version returned a shared buffer, `_publish` would still
   copy it (it would show up in `ownership_copies`), so correctness holds, at the cost of one copy
   per frame.
3. **The read-only frames are a behaviour change for every consumer.** The full suite passes, but
   a code path that no test reaches and that writes into a frame would now raise. On the
   detector thread such an error is caught per frame (`_run`), and repeated failures are
   announced ("detection down"). Watch the Pi log for `ValueError: assignment destination is
   read-only` during H2.
4. **An encode that has started cannot be stopped.** It is bounded by size (480 px), by priority
   (nice +10) and by count (one at a time).
5. **Component tests use a test renderer, not React Native.** They prove the components'
   logic, state and effects. They do not cover native decoding, layout or flicker; that is H6.
6. **The native image memory cache** may hold decoded pictures while the app runs (P5, H7).
7. **Plain HTTP on the private network**, like the rest of the API.
8. **Mobile dependency drift in the worktree.**
   - `npm ci` from `package-lock.json` is reproducible (verified in a clean copy).
   - The worktree's own `mobile/node_modules` was left half-removed, because a running Expo dev
     server holds `ngrok.exe`. Run `npm ci` there after stopping that server.
   - `expo start --tunnel` reinstalls `@expo/ngrok` outside the lockfile.

## 5. Commits and release

This section was filled in after the commits (a file cannot contain the id of the commit that
contains it). In the committed copy of this report it is a placeholder.

| Item | Value |
|---|---|
| Preview commit | `93aa981` feat: add authenticated live camera preview with OCR priority |
| RTL commit | `74fb463` fix: correct Arabic RTL layout in OCR panel |
| Branch | `basira-mobile-ocr` (not merged, not pushed) |
| Archive | `dist/basira-full-74fb463.tar.gz` (519 994 238 bytes, about 496 MB) |
| SHA-256 | `2a26558005f65123b7ffe9bb53e1ba1eb65150ec8c7f6e30c7fb8ed388840d76` |
| Manifest | `dist/basira-full-74fb463.manifest.json`: source commit `74fb463317da4d11ed44b533fc2c405b1b033f0d`, edition full, profile basira-full, built 2026-12-15T12:46:06Z |
| Builder | `scripts/deploy/build_release.py --edition full --out dist/release-74fb463 --archive`, written to a new output folder; earlier archives and `dist/release` untouched |

Package verification (done on the PC by reading the archive):
- The `.sha256` file matches an independent `sha256sum`.
- The embedded `RELEASE_MANIFEST.json` is identical to the outer manifest.
- All 179 files listed (160 app files, 19 model files) match their SHA-256 values.
- `models/MODEL_MANIFEST.json` lists:
  - YOLO11n 416 and 320 NCNN (production and fallback detector), plus 224 for validation;
  - Piper `en_US-lessac-medium` and `ar_JO-kareem-medium`;
  - EasyOCR (CRAFT and Arabic);
  - YuNet and SFace;
  - MiDaS;
  - the KITTI distance model.
- Present, by feature:

  | Feature | Files |
  |---|---|
  | Live preview | `api/preview.py`, `camera/frames.py` (ownership), `scripts/benchmarks/benchmark_preview.py`, the preview test files |
  | Three-image mobile cloud OCR (`OCR_CAPTURE_COUNT` default 3) | `ocr_jobs.py`, `ocr_capture.py` |
  | Offline YOLO and danger warnings | `detector.py`, `alert_policy.py` |
  | Voice assistant | `voice_assistant/assistant.py` |
  | SOS | `services/sos.py` |
  | Installing and running the release | `install_release.sh`, `deployment/basira.service` |

- The preview defaults to off in the packaged `config.py`.
- No `.env` is in the archive, and the mobile app is not in it (the app runs from Expo).
- The packaged default `BASIRA_OCR_PROVIDER` is still `pi_easyocr`. `mobile_cloud` is chosen in
  `~/basira/.env`, as before.

## 6. Hardware validation (to be done by the user; none of it has been done)

H1. **Picamera2 ownership on the Pi:**
```bash
~/basira/venv/bin/python -c "import picamera2, inspect, picamera2.request as r; print(picamera2.__file__); print(inspect.getsource(r.CompletedRequest.make_array))"
```
Pass if the source contains `np.copy(m.array)` or `np.ascontiguousarray`. With
`BASIRA_PREVIEW_ENABLED=true` and the service running for 10 minutes, both of these must be 0:
```bash
curl -s -H "Authorization: Bearer $BASIRA_API_TOKEN" http://127.0.0.1:8765/diagnostics   | python3 -c "import sys, json; print(json.load(sys.stdin)['preview']['camera_ownership_copies'])"
journalctl -u basira -n 300 | grep -c "read-only"
```

H2. **Before and after performance** (installed release, preview enabled, service running, nobody
touching the phone). Run it twice: once on the Pi (loopback) and once from a laptop on the same
Wi-Fi.
```bash
export BASIRA_API_TOKEN=$(sed -n 's/^BASIRA_API_TOKEN=//p' ~/basira/.env)
cd ~/basira/app
~/basira/venv/bin/python scripts/benchmarks/benchmark_preview.py --base http://127.0.0.1:8765 \
    --seconds 60 --warmup 10 --fps 5 10 --reverse --out ~/basira/data/preview_loopback.json
~/basira/venv/bin/python scripts/benchmarks/benchmark_preview.py --base http://127.0.0.1:8765 \
    --seconds 60 --warmup 10 --fps 5 10 --ocr-read --out ~/basira/data/preview_ocr.json
```
Acceptance, comparing each preview phase with the `preview_off` phase next to it (the reverse
order guards against heat trends):

| Metric | Accept if |
|---|---|
| `detector_fps_measured` | drop below 5 % |
| `inference_ms_sampled_p95` | rise below 10 % |
| `rolling_e2e_p95_ms` | rise below 10 % |
| `cpu_system_percent` | rise below 10 percentage points at 10 FPS |
| `rss_max_mb` | rise below 30 MB |
| `temperature_max_c` | below 80 °C; `throttled_any` false in every phase |
| `speech_failed_delta` | 0 in every phase |
| `preview_errors`, `sampler_errors` | 0 |
| `encode_median_ms` | below 15 ms at 480 px |
| `jpeg_bytes_per_frame_median` | recorded (expect 15–40 KB for real scenes) |
| `http_body_kbit_per_live_s` at 10 FPS (LAN run) | recorded; the phone must keep up (H6) |
| `ocr_camera_pause_ms` with the preview on | within 10 % of the same reading with the preview off |
| `paused_for_ocr_on_glasses` | above 0 during the OCR phase |

H3. **OCR with the preview on (real cloud OCR):**
1. Set the preview to 10 FPS on the phone.
2. Press Read with the `mobile_cloud` provider.
3. Expect: the badge shows PAUSED, three photographs arrive, the reading completes, and the
   picture comes back (LIVE) afterwards.
4. Compare `still_capture_pauses_ms` in `/diagnostics` with the same reading done with the preview
   off.

H4. **Obstacle-to-audio latency (walk test).**
1. Film the glasses and the obstacle together with sound, or log `voice.status()`.
2. Approach the same obstacle 5 times with the preview off and 5 times at 10 FPS.
3. Accept if the median time from the obstacle entering the frame to the start of the warning
   rises by less than 100 ms and no warning is missed.
4. This is not the same as `rolling_speech_start_*`, which only covers say() → audio.

H5. **Camera loss and recovery.**
1. With the preview on, cover the lens. Nothing should change.
2. Then stop the camera (unplug the ribbon only with the Pi powered off; otherwise
   `sudo systemctl restart basira` while watching).
3. Expect: NOT LIVE or PAUSED within 2–3 s, never a frozen picture marked LIVE, and LIVE again
   after recovery.

H6. **Android Expo Go and Expo Web.**
- Android:
  - no flicker at 5 and 10 FPS;
  - boxes on the right objects;
  - switching away from the app (home button, notification shade) stops the `/preview` requests:
    `preview.active` becomes false in `/diagnostics` within 3 s;
  - battery drain over 10 minutes at 10 FPS recorded.
- Expo Web: start with `BASIRA_API_DEV_CORS_ORIGINS=http://localhost:8081` and run the same
  checks.

H7. **Image persistence on the phone.**
1. Run the preview for 2 minutes.
2. On Android, check the app's cache folder (`adb shell run-as host.exp.exponent du -a cache | tail`)
   before and after: it must not grow with picture files.

## 7. Deployment commands

Replace `<pi-user>` and `<pi-ip>` with the Pi's login and address. Nothing here runs
automatically.

**Windows CMD (development PC): check and copy**

```bat
cd /d "C:\Users\Mohanad sherif\dev\basira-mobile-ocr\dist"
certutil -hashfile basira-full-74fb463.tar.gz SHA256
type basira-full-74fb463.tar.gz.sha256
scp basira-full-74fb463.tar.gz basira-full-74fb463.tar.gz.sha256 basira-full-74fb463.manifest.json <pi-user>@<pi-ip>:~/
```

The `certutil` hash must equal `2a26558005f65123b7ffe9bb53e1ba1eb65150ec8c7f6e30c7fb8ed388840d76`.

**Raspberry Pi Bash: verify, extract, preflight**

```bash
cd ~
sha256sum -c basira-full-74fb463.tar.gz.sha256           # must print: OK
mkdir -p ~/releases
tar -xzf basira-full-74fb463.tar.gz -C ~/releases
bash ~/releases/basira-full-74fb463/app/scripts/deploy/install_release.sh --check
```

**Before measurements, on the old release (still installed and running)**

```bash
export BASIRA_API_TOKEN=$(sed -n 's/^BASIRA_API_TOKEN=//p' ~/basira/.env)
cat ~/basira/app/RELEASE
curl -s -H "Authorization: Bearer $BASIRA_API_TOKEN" http://127.0.0.1:8765/status > ~/basira/data/before_status.json
vcgencmd measure_temp; vcgencmd get_throttled
```

The old release has no `/preview`, so the benchmark script cannot run against it. Its
`preview_off` phases on the new release are the like-for-like baseline. The status snapshot above
records the old release's detector FPS and latency for reference.

**Install (backs up first; never deletes)**

```bash
sudo systemctl stop basira
bash ~/releases/basira-full-74fb463/app/scripts/deploy/install_release.sh --install
cat ~/basira/app/RELEASE                                 # source_revision=74fb463
cd ~/basira/app
bash scripts/deploy/verify_pi.sh
```

This release adds no Python package (the preview uses OpenCV and NumPy, which are already
installed). Run `bash scripts/deploy/setup_pi.sh --edition full` only if `verify_pi.sh` reports a
missing package.

**Tests on the Pi (service stopped)**

```bash
cd ~/basira/app
~/basira/venv/bin/python -m pytest -q tests/test_preview.py tests/test_preview_concurrency.py \
    tests/test_benchmark_preview.py tests/test_camera_adapters.py tests/test_detector_logic.py \
    tests/test_mobile_ocr.py tests/test_cloud_ocr.py
~/basira/venv/bin/python -m pytest -q -m hardware tests/test_camera_adapters.py    # with the CSI camera
~/basira/venv/bin/python -c "import picamera2, inspect, picamera2.request as r; print(inspect.getsource(r.CompletedRequest.make_array))"
```

**Start with the health gate (rolls back automatically if unhealthy)**

```bash
bash ~/basira/release-tool.sh --start
journalctl -u basira -n 50 --no-pager
```

**Enable the preview for the demonstration and benchmark**

```bash
grep -q '^BASIRA_PREVIEW_ENABLED=' ~/basira/.env || echo 'BASIRA_PREVIEW_ENABLED=true' >> ~/basira/.env
sudo systemctl restart basira
export BASIRA_API_TOKEN=$(sed -n 's/^BASIRA_API_TOKEN=//p' ~/basira/.env)
cd ~/basira/app
~/basira/venv/bin/python scripts/benchmarks/benchmark_preview.py --base http://127.0.0.1:8765 \
    --seconds 60 --warmup 10 --fps 5 10 --reverse --out ~/basira/data/preview_loopback.json
~/basira/venv/bin/python scripts/benchmarks/benchmark_preview.py --base http://127.0.0.1:8765 \
    --seconds 60 --warmup 10 --fps 5 10 --ocr-read --out ~/basira/data/preview_ocr.json
curl -s -H "Authorization: Bearer $BASIRA_API_TOKEN" http://127.0.0.1:8765/diagnostics \
  | python3 -c "import sys, json; print(json.load(sys.stdin)['preview'])"
journalctl -u basira --since "-30 min" --no-pager | grep -cE "read-only|Traceback"     # must be 0
vcgencmd get_throttled                                                                 # must be 0x0
```

**LAN measurement (Windows CMD, laptop on the same Wi-Fi as the glasses)**

```bat
cd /d "C:\Users\Mohanad sherif\dev\basira-mobile-ocr"
set BASIRA_API_TOKEN=<the token from ~/basira/.env>
..\graduationProject\.venv\Scripts\python.exe scripts\benchmarks\benchmark_preview.py --base http://<pi-ip>:8765 --seconds 60 --warmup 10 --fps 5 10 --reverse --out preview_lan.json
```

Then run H3–H7 in section 6 and compare against the acceptance table in H2.

**Turn the preview off again after the demonstration, or roll back**

```bash
sed -i '/^BASIRA_PREVIEW_ENABLED=/d' ~/basira/.env && sudo systemctl restart basira
bash ~/basira/release-tool.sh --list-backups
bash ~/basira/release-tool.sh --rollback          # puts the previous app back (newest backup)
```
