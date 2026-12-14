# Basira full audit

Audit date: 5 November 2026. Machine: Windows 11, Ryzen 7 8700F, RTX 5060, 32 GB.

## Summary

- **No Raspberry Pi was reachable, so nothing here has run on Pi hardware.** There was no SSH key,
  no mDNS answer and no Pi on the local network. Every status below is from Windows.
- **Several expected components did not exist anywhere on this machine:** SOS, Telegram, SQLite, an
  HTTP API, Ollama/Qwen, CLIP, Picamera2, GPIO, speech commands and Omi/XIAO integration. The mobile
  app was a static mock with invented data. `~/dev/omi` is an unmodified fork and `~/dev/mobileApp`
  is an unrelated fitness app. The report (TM471 Part A) describes a Spring Boot and Firebase
  design; none of that was built either.
- **The shipped detector was nearly silent.** At `conf=0.85` and 224 px it missed about 80% of near hazards.
  The defaults are now 0.40 and 416 px on the Pi, which find about 73% at 87% precision. It still misses about one in
  four near hazards per frame, so it must not be relied on for safety.
- **Spoken distances were wrong by up to a factor of three,** and changed with camera resolution.
  Basira now speaks direction only unless a validated calibration exists.
- **On the Pi, nothing would have worked as shipped.** `cv2.imshow` aborts without a display, all
  controls were keyboard-only, offline speech only existed on Windows, and there was no CSI support.

Test baseline before any change: 79 passed, in 62 s. After the work: see `docs/test_report.md`.

## Status words

| Word | Meaning |
|---|---|
| **Verified** | Ran for real on this PC with real inputs |
| **Simulated** | Logic tested against fakes; the real device or service has never been used |
| **New** | Did not exist before this audit |
| **Pending** | Needs the Raspberry Pi or another item I do not have |

## Findings reproduced on the original code

Run before any fix. Output: `benchmarks/results/pre_fix_evidence/reproduced_defects.txt`.

| # | Defect | Observed |
|---|---|---|
| E1 | Reading aloud cut off | 10 OCR lines queued, 3 spoken; the rest expired after 2 s |
| E2 | Failed playback deleted the cached audio | File gone after `mixer not initialized` |
| E3 | No speech off Windows | Only SAPI, pyttsx3 and PowerShell paths existed |
| E4 | Distance wrong | A person 2 m away announced as 6.0, 4.5, 1.5 or 1.0 m depending on resolution |
| E5 | One exception ended detection for good | Thread died, no warning spoken |
| E6 | Dead camera silent | No warning; indistinguishable from an empty path |
| E7 | Recognised name never expired | The next person on that side could be given the same name |

Found later, by testing rather than reading:

| # | Defect | Evidence |
|---|---|---|
| E8 | MiDaS ONNX path normalised twice | The graph begins with `Sub(mean)`, `Div(std)`. Agreement with TFLite rose from 0.88 to 1.00 after the fix, and stability under darkening from 0.79 to 0.98 |
| E9 | `pip` on Pi would install untested OpenCV 5 | Resolver output |
| E10 | Bookworm install impossible | OpenCV 4.13 needs NumPy 2; Picamera2 needs the system NumPy 1.24 |
| E11 | Old accuracy figures contaminated | COCO128 comes from train2017, which the weights were trained on |
| E12 | Danger alert followed by a duplicate | "Danger! Car..." then "Warning, car, ahead" on the next frame |

## Feature audit

### 1. CSI camera (Picamera2)

| | |
|---|---|
| Implementation | **New.** `Picamera2Camera`: video config, newest-frame capture, autofocus where supported, high-resolution stills, reopen after failure |
| Files | `src/basira/camera/sources.py`, `camera/frames.py`, `scripts/deploy/camera_check.py` |
| Status | **Simulated, Pending.** Signatures checked against the picamera2 source; 9 tests use a fake with those signatures |
| Problems found | Did not exist. All capture assumed an ESP32 stream |
| Remaining | Run on the real camera. The `RGB888` = BGR order is from the library's documentation and has not been seen on a real sensor; `camera_check.py` tests it |
| Test coverage | Good for logic, none on hardware (1 hardware test, skipped) |
| Pi compatibility | Designed for it, unproven |
| Priority | P0, critical |

### 2. Other camera sources

| | |
|---|---|
| Implementation | `OpenCVCamera` (webcam, video), `ImageFolderCamera`, `SyntheticCamera`, all **New**; `StreamerThread` (ESP32 MJPEG), existing and hardened |
| Files | `camera/sources.py`, `camera/streamer.py`, `camera/frames.py` |
| Status | **Verified** for video, images, synthetic and MJPEG against a fake server. No webcam on this PC, so webcam capture is untested. Real ESP32 not tested |
| Problems found | Hardcoded IP, response never closed, unbounded buffer on garbage input, tight reconnect loop, `stop()` did not wait |
| Fixed | All of the above |
| Test coverage | Good |
| Pi compatibility | Should work; ESP32 path stays available as a separate adapter |
| Priority | P1, high |

### 3. Object detection

| | |
|---|---|
| Implementation | YOLO11n through `ModelManager` (PyTorch, ONNX, NCNN, LiteRT) with fallback; existing and sound |
| Files | `inference/`, `perception/detector.py` |
| Status | **Verified.** 2,000 held-out COCO images; NCNN matches PyTorch exactly at 416 px (mAP50 0.456) |
| Problems found | `conf=0.85` default; 224 px default; `door`, `stairs` and `motorbike` configured though the model has no such classes; everyday objects dropped from the scene summary; no ranking, so the 2-slot voice queue took whichever came first |
| Fixed | Default 0.40 and 320 px, 416 px on Pi; unsupported labels logged at startup; everyday objects kept for summaries; alerts ranked |
| Remaining | No door, stairs, kerb, pothole, wall or pole detection: it needs a custom model and labelled data. Chairs and other furniture are weak. No head-mounted evaluation data exists |
| Test coverage | Good |
| Pi compatibility | NCNN loads through the same path; speed Pending |
| Priority | P0, critical |

### 4. Alert logic and priority

| | |
|---|---|
| Implementation | Danger zone (box area), cooldowns, frame-age gate existing; ranking, 2-of-3 confirmation and camera watchdog **New** |
| Files | `perception/alerts.py`, `perception/detector.py`, `speech/phrases.py` |
| Status | **Verified** on recorded video and scripted models |
| Problems found | E5, E6, E12; phrases built in two places so urgent alerts always missed the cache |
| Remaining | 2-of-3 confirmation and the 0.70 instant threshold are design choices, not tuned on real walking footage. The 30% danger-zone rule was never validated |
| Test coverage | Good |
| Pi compatibility | Pure Python |
| Priority | P0, critical |

### 5. Distance

| | |
|---|---|
| Implementation | Metres now need a calibration file passing a leave-one-out check of 15% or better, and only for people and vehicles. Otherwise direction only |
| Files | `perception/distance.py`, `tools/calibrate.py`, `perception/detector.py` |
| Status | **Verified** logic. No real calibration exists, so **no metres are spoken today** |
| Problems found | E4; `FOCAL_LENGTH=600` was never measured and did not scale with resolution; the MiDaS fusion mixed a per-frame-normalised relative map into metres; old `tools/calibrate.py` ran at import and needed the ESP32 |
| Fixed | All of the above; MiDaS metric fusion is off by default and unvalidated |
| Remaining | Calibrate on the real lens, then validate against tape-measured distances |
| Test coverage | Good |
| Pi compatibility | Yes, once calibrated |
| Priority | P0, critical |

### 6. Depth (MiDaS v2.1 Small)

| | |
|---|---|
| Implementation | Background thread, 3x3 path grid; TFLite preferred, ONNX fallback. Existing |
| Files | `perception/depth_estimator.py` |
| Status | **Verified** model pipeline. **Off by default**, and should stay off |
| Problems found | E8. The obstacle check fired on 61% of general photos. Those are not head-mounted views, but it has no validation at all. It assumes a fixed downward tilt |
| Remaining | Needs labelled head-mounted footage before anyone relies on it. Drop-offs read as far, not near |
| Test coverage | Good for the pipeline, none for real-world correctness |
| Pi compatibility | TFLite runtime resolves for aarch64; speed Pending |
| Priority | P2, medium |

### 7. Voice

| | |
|---|---|
| Implementation | Priority queue, interruption, audio cache existing; offline engines (Piper, espeak-ng, SAPI), reading mode, device recovery **New** |
| Files | `speech/voice.py`, `speech/tts.py`, `speech/phrases.py` |
| Status | **Verified** on Windows, including real Arabic and English through the sound card. espeak-ng path not run |
| Problems found | E1, E2, E3; race on the shared queue set; 353 leftover `.tmp` files in the cache; no Arabic fallback; PowerShell text built by string concatenation |
| Fixed | All of the above. Text now reaches PowerShell on stdin |
| Remaining | No native speaker has judged the Arabic. Audio from a systemd service on the Pi is Pending |
| Test coverage | Good |
| Pi compatibility | Piper and pygame have aarch64 wheels. Synthesis speed Pending; fixed phrases are pre-rendered at setup |
| Priority | P0, critical |

### 8. OCR

| | |
|---|---|
| Implementation | EasyOCR, Arabic and English, on request only. Existing |
| Files | `perception/ocr_reader.py`, `control/controller.py` |
| Status | **Verified** on rendered signs: 48 reads, Arabic and English, clean, rotated 5 degrees and degraded. Two had an error, both the same degraded Arabic sign with one wrong letter. Not tested on photos of real signs, or on the CSI camera |
| Problems found | E1 made long text unreadable; only reachable by keyboard; EasyOCR's dependency on headless OpenCV conflicts with the window build; models needed internet on first use |
| Fixed | All of the above. EasyOCR is installed without that dependency, and its models now ship in `models/easyocr/` |
| Remaining | Photos of real signs, in real light. EasyOCR adds about 1.3 GB of memory while loaded and is never unloaded |
| Test coverage | Good for line handling |
| Pi compatibility | Dependencies resolve for aarch64. Speed and memory Pending |
| Priority | P1, high |

### 9. Face recognition

| | |
|---|---|
| Implementation | YuNet and SFace, embeddings stored locally. Existing, sound. Models were missing and are now downloaded |
| Files | `perception/face_recognizer.py`, `tools/register_face.py`, `api/server.py` |
| Status | **Verified** with real models on sample photos. Different people scored 0.04 to 0.12 against a 0.363 threshold |
| Problems found | E7; names reducing to one filename overwrote each other; enrolment was tied to the ESP32 |
| Remaining | No false-match rate on a real population. Face data is biometric: consent and retention need a decision |
| Test coverage | Good |
| Pi compatibility | Runs through OpenCV. Speed Pending |
| Priority | P2, medium |

### 10. Emotion detection

| | |
|---|---|
| Implementation | TFLite classifier hook. Existing |
| Status | **Not working: the model file does not exist,** and the download link in the code is unverified. Off by default; fails quietly |
| Fixed | Now also looks for the LiteRT runtime |
| Remaining | Find and license a model, or remove the feature. Reading emotions from a face is unreliable, so it should be worded carefully |
| Test coverage | Missing-model path only |
| Pi compatibility | Unknown |
| Priority | P3, low |

### 11. Currency

| | |
|---|---|
| Implementation | Colour and shape heuristic. Existing |
| Status | **Verified to be unreliable.** Off by default. It claimed a banknote on 42 of 500 COCO photos (8.4%) that contain no money |
| Problems found | Cannot identify a value, and only says "possibly red". A person could be misled about money |
| Remaining | Needs a trained classifier and real banknote photos. Keep it off |
| Test coverage | Basic |
| Pi compatibility | Yes |
| Priority | P3, low |

### 12. Colour naming

Existing, works on solid colours (7 test cases), off by default. Priority P3. Never tested on real
scenes under coloured lighting.

### 13. Scene understanding (Qwen2.5-VL through Ollama)

| | |
|---|---|
| Implementation | **New,** small client. On request only, off by default, in a worker thread, falls back to the object summary |
| Files | `perception/scene_describer.py`, `control/controller.py` |
| Status | **Simulated only.** Ollama is not installed here, so the real model has never been called |
| Remaining | Install Ollama on the Pi and measure memory and time per description. It must never run in the detection loop, and it does not |
| Pi compatibility | Pending. Expect tens of seconds or more per image on a Pi CPU; this is an estimate, not a measurement |
| Priority | P2, medium |

### 14. CLIP and 15. speech commands

Neither exists. I added neither: nothing in Basira needs CLIP, and speech recognition is a project
of its own. Control comes from buttons and the app instead. Priority P3.

### 16. SOS

| | |
|---|---|
| Implementation | **New.** SQLite-first state machine, append-only history, retry with backoff, duplicate protection, restart recovery, Telegram transport |
| Files | `services/sos.py` |
| Status | **Simulated. No Telegram message has ever been sent.** Dry run by default; 40 tests against a scripted transport, with a tripwire that fails any test reaching the real API |
| States | `pending`, `sending`, `retrying`, `accepted`, `failed`, `unknown`, `dry_run`, `cancelled`. There is no "delivered": Telegram only says it accepted the message |
| Remaining | One real test send to a consenting person. No GPS: the Pi has no receiver and the app does not send location yet. Should not be anyone's only way to get help |
| Pi compatibility | Pure Python and SQLite |
| Priority | P1, high |

### 17. Local API

| | |
|---|---|
| Implementation | **New.** Standard-library HTTP server, bearer token on all routes except `/health`, loopback by default |
| Files | `api/server.py` |
| Status | **Verified** over real sockets |
| Remaining | Plain HTTP: the token can be read by anyone on the same network. Fine for a private link, wrong for shared Wi-Fi |
| Test coverage | Good, including the real mobile client |
| Priority | P1, high |

### 18. Mobile app

| | |
|---|---|
| Implementation | Expo SDK 57. Was a mock; now a real client with connection setup, live status, controls, face removal and honest SOS tracking |
| Files | `mobile/App.js`, `mobile/src/api.js` |
| Status | Client logic **Verified** against the real server under Node, and the app bundles with Metro. **Never opened on a phone** |
| Problems found | Invented detections, including a fake "Door, 1.4 metres"; "Online" always shown; SOS button wired to nothing; tiles for features that do not exist |
| Remaining | Try on a real phone with TalkBack or VoiceOver. No GPS, no caregiver mode, no face enrolment from the app |
| Pi compatibility | Talks to the API over Wi-Fi |
| Priority | P1, high |

### 19. Smart glasses hardware (XIAO ESP32-S3, Omi)

No integration exists. Only classic ESP32-CAM firmware is in `hardware/`. CSI stays the production
camera, and any glasses link would be another adapter behind the same interface. Priority P3.

### 20. Configuration and environment

| | |
|---|---|
| Implementation | Profiles `dev`, `simulation`, `pi`; `.env`; validated at startup. **New** |
| Files | `env.py`, `config.py`, `config/profiles/`, `.env.example` |
| Status | **Verified.** A test fails if an IP address or user path appears in `src/` |
| Problems found | Hardcoded camera IP; unpinned versions; PC-style paths in the README; `.env` not ignored by git |
| Priority | P1, high |

### 21. Data storage

SOS uses SQLite in WAL mode, `synchronous=FULL`, with a schema version that refuses newer databases.
Faces are `.npz` embeddings. Runtime data can live outside the code directory
(`BASIRA_RUNTIME_DIR`). **Verified.** There was no database before.

### 22. Deployment

| | |
|---|---|
| Implementation | **New.** Allow-listed release, secret scan, SHA-256 manifests, verified backups, resumable transfer, systemd unit with watchdog |
| Files | `scripts/deploy/build_release.py`, `deploy_pi.sh`, `setup_pi.sh`, `verify_pi.sh`, `deployment/` |
| Status | `deploy_pi.sh` **Verified in a sandbox** with a fake `ssh`. `setup_pi.sh`, `verify_pi.sh` and the service have only been syntax-checked. **Never run on a Pi** |
| Remaining | First real run. Expect to fix something |
| Priority | P0, critical |

### 23. Tests and documentation

The 79 original tests covered inference and streaming only. Voice, detector logic, depth, OCR and
face code had none. The README referred to hardcoded paths, and `docs/raspberry_pi_optimization.md`
still contained unfilled `RESULTS_PLACEHOLDER` markers. Both are fixed. `benchmarks/README.md` listed
result folders that do not exist; that is corrected too.

## AI models on the Pi 5 (8 GB)

| Component | Model | Size | Runs on this PC | Pi 5 outlook | Decision |
|---|---|---|---|---|---|
| Detection | YOLO11n NCNN 416 | 11 MB | Yes, 18 ms | Expected fine, Pending | Production |
| Detection fallback | YOLO11n NCNN 320 | 11 MB | Yes, 11 ms | Expected fine, Pending | Fallback |
| Alternative | YOLO26n | 5.5 MB | Yes | No accuracy gain measured | Not adopted |
| INT8 | YOLO11n ONNX INT8 | 3 MB | Yes | Rejected: mAP50 fell to about 0.15 | Rejected |
| Depth | MiDaS small TFLite | 64 MB | Yes, 68 ms | Plausible at 1 Hz, Pending | Optional, off |
| Faces | YuNet, SFace | 37 MB | Yes | Likely fine on request, Pending | Optional, off |
| Speech | Piper medium x2 | 121 MB | Yes, about 150 ms | Pre-rendered phrases are safe; live text Pending | Production |
| OCR | EasyOCR (CRAFT, Arabic) | 298 MB | Yes, about 0.5 s per sign on CPU | Heavy; on request only, Pending | On request |
| Scene | Qwen2.5-VL 3B | Not downloaded | Not run | Slow and memory-heavy, Pending | Optional, off |

Detection peak memory on this PC was about 400 MB, including PyTorch, which Ultralytics imports
even for NCNN. Run everything together only after measuring it on the Pi: the service caps memory
at 6 GB.

## Priority list

**P0, before anyone walks with this:**
1. Run the deployment on the real Pi and fix what breaks.
2. Measure speed, thermals and the full camera-to-audio path on hardware.
3. Record real head-mounted footage, label it, and re-evaluate. Everything measured so far is on
   photographs.
4. Calibrate distance on the real lens, or leave direction-only in place.

**P1:** a real SOS test; OCR on the Pi; the mobile app on a real phone with a screen reader; TLS or
a private link for the API.

**P2:** a custom model for doors, stairs and kerbs; depth validation; a Bluetooth or wired audio decision.

**P3:** emotion, currency and speech commands, or remove them.

Basira is a prototype and is not a certified mobility or safety device.
