# Basira (بصيرة) — Codebase Audit (Phase One)

Audit date: 7 November 2026. Machine: Windows 11 PC (x86-64, Python 3.13.7). Repository: working tree on `main`, including uncommitted changes.

> **Updated the same day after the approved preparation work.** See §7 for what changed and §8 for which gaps are migration problems and which are missing development work. Findings F2, F3, F6 and F7 are resolved. F1, the absence of a Pi, still blocks every hardware result.

> **Raspberry Pi status: BLOCKED.** No Pi was reachable from this PC: `raspberrypi.local`, `basira.local` and `raspberrypi` did not resolve, the ARP cache held no Raspberry Pi MAC address, and `~/.ssh` has no key or config. **Nothing in this document was executed on a Pi.** Every PASS below is a Windows result, and every Pi statement is analysis, labelled as such.

## How this audit was done

I treated the existing `docs/audit.md` and `docs/project_inventory.md` as claims to check, not as facts. Evidence I collected myself in this pass:

| Check | How | Result |
|---|---|---|
| Full test suite | `pytest` in `.venv` (Windows) | **375 passed, 2 skipped**, 179 s. Skips: Pi CSI hardware test, Unix-socket test |
| Runtime import chain | Read `basira.app:main` and every module it reaches; confirmed lazy imports (`display`, `api.server`, `easyocr`, `picamera2`, `gpiozero`) | See architecture map |
| Does NCNN detection need PyTorch? | Loaded `yolo11n_416_ncnn_model` through Basira's `ModelManager`, then inspected `sys.modules` | **torch loaded: yes; torchvision loaded: no; ncnn: yes** |
| Release package | Ran `scripts/deploy/build_release.py` into a scratch folder | 94 app files (720 KB) + 23 model files (605 MB), SHA-256 manifests, secret scan passed |
| Pi lock files installable? | Checked each pin's published wheels and metadata against Linux aarch64, evaluating markers for the target Python | **Bookworm (cp311, NumPy 1.24.2): 69/69 OK. Trixie (cp313, NumPy 2.2.4): 69/69 OK** |
| torch/torchvision aarch64 wheels | Listed `download.pytorch.org/whl/cpu` | `torch 2.12.1+cpu` and `torchvision 0.27.1+cpu` exist for cp310–cp314 aarch64 (a matched pair) |
| Feature presence | Code search plus reading entry points, callbacks, API routes and button bindings | See feature table |

Not re-measured by me: the accuracy, OCR, depth and voice figures in `docs/performance_report.md` and `docs/audit.md`. The test suite covers their logic, but I have not re-run those benchmarks.

---

## 1. Architecture map

```
                     ┌─────────────────────────── Raspberry Pi 5 (python -m basira) ───────────────────────────┐
                     │                                                                                            │
 CSI camera ──► camera/sources.py  Picamera2Camera ─┐                                                             │
 (or webcam,        (one owner of the device)        ├─► camera/frames.py FrameBuffer (newest frame only)          │
  video, images,  camera/streamer.py (ESP32 MJPEG) ──┘        │                     │                              │
  synthetic)                                                  ▼                     ▼                              │
                                          perception/detector.py DetectorThread   control/controller.py            │
                                            │ inference/model_manager.py            │  request_read ──► OCR        │
                                            │   └─ Ultralytics ─► NCNN (+torch)     │  (hi-res still)  (EasyOCR)    │
                                            │ alerts.py ranking + 2-of-3 confirm    │  request_description ──►      │
                                            │ distance.py (direction unless calib.) │    scene_describer ─► Ollama  │
                                            │ optional: depth, faces, colour,       │    (HTTP, off by default)     │
                                            │           emotion, currency           │  trigger_sos ──► services/sos │
                                            ▼                                       ▼          (SQLite ─► Telegram)  │
                                       speech/voice.py VoiceEngine (priority queue) ──► speech/tts.py ──► pygame ──► speaker
                                                                                                                    │
  Inputs that trigger actions:  control/buttons.py (GPIO, gpiozero)   api/server.py (HTTP :8765, bearer token)      │
  Main loop: control/headless.py (sd_notify READY + WATCHDOG)   Dev only: control/display.py (cv2 window)          │
                     └────────────────────────────────────────────────────────────────────────────────────────────┘
         ▲ HTTP over Wi-Fi                                                   ▲ MJPEG over Wi-Fi (optional adapter)
  mobile/ (Expo app: status, controls, SOS)                    hardware/esp32_camera (ESP32 CameraWebServer firmware)
```

Startup order in `app.py:main`: config validation → `VoiceEngine` → `SosService` → camera → `DetectorThread` (loads the model; refuses to start without one and says so aloud) → GPIO buttons → API → headless loop. Shutdown runs the reverse in a `finally` block.

---

## 2. Component audit (the ten questions)

Legend: **Runtime** = needed for the baseline assistive loop on the Pi. **Status** = what I could substantiate on Windows.

| # | Component | What it actually does | Files | Called by app? | Runtime | Runs on | Libraries / models | Windows-only parts? | Tests | Status (Windows) | Fit for Pi 5 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | Entry, config, profiles | Loads `.env` + profile, validates, starts services in order | `app.py`, `__main__.py`, `config.py`, `env.py`, `config/profiles/*.env`, `.env.example` | Yes | **Required** | Pi | stdlib | No | Yes | Implemented, tests pass | Yes |
| 2 | CSI camera | Picamera2 video config, newest-frame capture, autofocus, high-res still for OCR, reopen on failure | `camera/sources.py` (`Picamera2Camera`), `camera/frames.py` | Yes (`picamera2` profile) | **Required** | Pi | `python3-picamera2` (apt), libcamera | No | 9 tests with a fake Picamera2; 1 hardware test skipped | **Implemented, never run on a camera** | Designed for it; unproven |
| 3 | Other cameras | Webcam/video, image folder, synthetic, ESP32 MJPEG | `camera/sources.py`, `camera/streamer.py` | Yes (by backend) | Optional (`streamer.py` is imported unconditionally, so it must ship) | Pi / PC | OpenCV, requests | `CAP_DSHOW` on Windows only, guarded | Yes | Implemented, tests pass | Yes |
| 4 | Object detection | YOLO11n via Ultralytics; format-aware loader with fallback, thread pinning, health tracking | `inference/*`, `perception/detector.py` | Yes | **Required** | Pi | ultralytics, **torch** (measured), ncnn, numpy, OpenCV; `yolo11n_416_ncnn_model` (+320 fallback, `.pt` last resort) | No | Yes | Implemented; NCNN load verified this pass | Yes, with torch caveat (§5) |
| 5 | Alerts, danger zone | Ranking, 2-of-3 temporal confirmation, cooldowns, stale-frame gate, camera watchdog | `perception/alerts.py`, `perception/detector.py`, `speech/phrases.py` | Yes | **Required** | Pi | none | No | Yes | Implemented, tests pass | Yes (pure Python) |
| 6 | Distance | Metres only with a validated calibration file, otherwise direction only | `perception/distance.py`, `tools/calibrate.py` | Yes | Required (logic) | Pi | none | No | Yes | Implemented; **no calibration exists, so no metres are spoken** | Yes, once calibrated on the real lens |
| 7 | Depth (MiDaS v2.1 small) | Background relative-depth map, path-obstacle check | `perception/depth_estimator.py` | Yes, if `BASIRA_DEPTH_ESTIMATION=true` | Optional (off) | Pi | ai-edge-litert (`.tflite`) or OpenCV DNN (`.onnx`); 64 MB each. **No PyTorch** | No | Pipeline tests | Implemented, unvalidated against real scenes | Plausible at ~1 Hz; unmeasured |
| 8 | OCR | Hi-res still → CLAHE/deskew → EasyOCR (ar+en) → RTL-aware lines → read aloud | `perception/ocr_reader.py`, `control/controller.py` | Yes (button / API) | Optional but core to the project | Pi | easyocr (installed `--no-deps`), **torch + torchvision**, scikit-image, scipy, python-bidi; CRAFT 83 MB + arabic 215 MB | No | Includes a real EasyOCR read (passed) | Implemented, works on Windows | Heavy; unmeasured on Pi. **Where the `torchvision::nms` failure shows up** (§5) |
| 9 | Scene description (Qwen2.5-VL) | Sends a JPEG to local Ollama `/api/generate`; falls back to the YOLO summary | `perception/scene_describer.py` | Yes, if `BASIRA_SCENE_VLM_ENABLED=true` | Optional (off) | Pi (Ollama as a separate process) | requests; Ollama + `qwen2.5vl:3b` (not installed) | No | Mocked HTTP only | **Client only; the real model has never been called** | Doubtful on CPU; needs measurement before use |
| 10 | Face recognition | YuNet detect + SFace embed, local `.npz` store, enrol/remove | `perception/face_recognizer.py`, `tools/register_face.py`, API | Yes, if enabled | Optional (off) | Pi | OpenCV DNN; 0.2 + 37 MB | No | Yes | Implemented, works with real models on Windows | Likely fine on request |
| 11 | Colour naming | Dominant colour of a detected object | `perception/color_detector.py` | Yes, if enabled | Optional (off) | Pi | OpenCV | No | Basic | Implemented, solid colours only | Yes |
| 12 | Currency | Colour/shape heuristic | `perception/currency_detector.py` | Yes, if enabled | Optional (off) | Pi | OpenCV | No | Basic | **Implemented but unreliable** (prior: 8.4% false positives on photos with no money) | Runs, but should stay off |
| 13 | Emotion | TFLite classifier hook on face crops | `perception/emotion_detector.py` | Yes, if enabled | Optional (off) | Pi | LiteRT; `models/emotion_model.tflite` | No | Missing-model path | **Broken: the model file does not exist** | Unknown |
| 14 | Voice output | Priority queue, interruption, audio cache, reading mode; Piper → espeak-ng → SAPI | `speech/voice.py`, `speech/tts.py`, `speech/phrases.py` | Yes | **Required** | Pi | piper-tts, pygame (SDL mixer), espeak-ng (apt); Piper voices 2×61 MB | SAPI engine is Windows-only, selected only when available | Yes | Implemented; Arabic/English verified on Windows | Piper/pygame have aarch64 wheels; audio under systemd unproven |
| 15 | Speech recognition, voice commands, push-to-talk | — | none | — | — | — | — | — | — | **Not implemented**: no microphone input exists anywhere | — |
| 16 | Low-light / night vision | — | none (only CLAHE inside OCR) | — | — | — | — | — | — | **Not implemented** | — |
| 17 | SOS | SQLite-first state machine, history, retry/backoff, restart recovery, Telegram transport; dry run by default | `services/sos.py`, `control/controller.py`, `control/buttons.py`, API | Yes | Required (service), sending optional | Pi | sqlite3, requests | No | ~40 tests with a scripted transport and a tripwire against real sends | **Implemented; no Telegram message has ever been sent** | Yes |
| 18 | Local API | stdlib HTTP server, bearer token (except `/health`), status/detections/settings/SOS/faces | `api/server.py` | Yes, if `BASIRA_API_ENABLED` (on in the `pi` profile) | Required for the app | Pi | stdlib | No | Real sockets + mobile client | Implemented, tests pass | Yes; **plain HTTP** (token readable on shared Wi-Fi) |
| 19 | GPIO buttons | Read / describe / mute; SOS on hold | `control/buttons.py` | Yes, if `BASIRA_GPIO_ENABLED` | Optional (no pins wired by default) | Pi | gpiozero, lgpio (apt) | No | Yes | Implemented, never run on GPIO | Yes |
| 20 | Headless loop + systemd | Signals, camera-ready announcement, sd_notify READY/WATCHDOG while the detector is alive | `control/headless.py`, `deployment/basira.service` | Yes | **Required** | Pi | stdlib | No | 1 skipped on Windows (Unix sockets) | Implemented, never run under systemd | Yes |
| 21 | Debug window | `cv2.imshow` overlay and keyboard controls | `control/display.py` | Only with a display | Dev only | PC | OpenCV GUI | No | Yes | Implemented | Not needed (headless) |
| 22 | Performance monitor | Latency, staleness, CPU temperature, thermal back-off | `utils/performance_monitor.py` | Yes (detector imports it) | **Required** | Pi | psutil | No | Yes | Implemented | Yes |
| 23 | Mobile app | Connection setup, live status, controls, face removal, SOS tracking | `mobile/App.js`, `mobile/src/api.js` | Separate client | — | **Phone** | Expo SDK, React Native | — | Node contract tests vs the real server | Client logic tested; **never opened on a phone** | Not deployed to the Pi |
| 24 | ESP32 firmware | Stock CameraWebServer (MJPEG `:81/stream`, `/capture`) | `hardware/esp32_camera/CameraWebServer/*` | Via the `mjpeg` adapter | Optional | **ESP32** | Arduino ESP32 core | — | Fake MJPEG server only | Board set to AI-Thinker; XIAO ESP32-S3 pins present but commented out | Not deployed to the Pi |
| 25 | Smart glasses (Omi / XIAO ESP32-S3) control link | — | none | — | — | — | — | — | — | **Not implemented**: no Omi protocol, no BLE, no control channel. Only the generic MJPEG path could carry XIAO video | — |
| 26 | CLIP, GPS | — | none | — | — | — | — | — | — | **Not implemented**. SOS accepts lat/long fields, but nothing supplies them | — |

### Feature status summary (Windows evidence only)

| Status | Features |
|---|---|
| Implemented, tests pass on Windows | Config/profiles, camera adapters (non-CSI), YOLO detection, alerts, distance logic, voice (ar/en), OCR, face recognition, colour, SOS state machine (dry run), API, mobile client logic, release build |
| Implemented but never run on real hardware/service | CSI camera, GPIO buttons, systemd/watchdog, Telegram sending, Ollama/Qwen, ESP32 stream, mobile app on a phone |
| Implemented but unreliable or broken | Currency (unreliable), emotion (no model) |
| **Not implemented** | Speech recognition / voice commands / push-to-talk, low-light/night vision, Omi/XIAO glasses link, CLIP, GPS |

---

## 3. File classification

| Class | Path | Size | Notes |
|---|---|---|---|
| **REQUIRED** | `src/basira/` except the items below | 0.8 MB | All reachable from `basira.app:main` |
| **REQUIRED** | `config/profiles/pi.env`, `.env.example`, `deployment/basira.service`, `deployment/requirements-pi-*.lock`, `requirements*.txt`, `pyproject.toml` | small | `.env` itself is per device and never transferred |
| **REQUIRED** | `scripts/deploy/{setup_pi.sh, verify_pi.sh, camera_check.py, inspect_raspberry_pi.py}` | small | Run on the Pi |
| **REQUIRED** (models) | `models/exported/yolo11n/yolo11n_416_ncnn_model/` (production), `.../yolo11n_320_ncnn_model/` (fallback), `models/piper/*` (voice) | 10 + 10 + 121 MB | |
| OPTIONAL (feature, keep) | `models/easyocr/*` (OCR), `models/face_*.onnx` (faces), `models/midas_v21_small_256.tflite` (depth), `models/yolo11n.pt` (last-resort fallback) | 298 + 37 + 64 + 5 MB | OCR is a core feature but on demand only |
| OPTIONAL | `src/basira/perception/{depth_estimator, face_recognizer, color_detector, scene_describer}.py`, `control/buttons.py`, `camera/streamer.py`, `tools/*` | — | Imported unconditionally (except `tools/`), so they must ship even when off |
| OPTIONAL (questionable) | `src/basira/perception/{currency_detector, emotion_detector}.py` | — | Reachable; one unreliable, one without a model. **Your decision**; I have not removed anything |
| OPTIONAL (validation only) | `tests/`, `scripts/benchmarks/`, `scripts/evaluation/`, `benchmarks/ocr_samples/`, `models/exported/yolo11n/yolo11n_224_ncnn_model/` | ~1 MB + 10 MB | Needed for on-Pi tests; can be dropped after acceptance |
| UNCERTAIN (duplicate) | `models/midas_v21_small_256.onnx` | 64 MB | Fallback when LiteRT is missing. Both are shipped; once LiteRT is confirmed on the Pi, the `.onnx` is redundant |
| **PC ONLY** | `.venv/` (3.9 GB, Windows CPython + CUDA torch), `datasets/` (447 MB), `scripts/models/`, `scripts/dev/`, `requirements-dev.txt`, `models/exported/**/*.onnx`, `*_int8.onnx`, `docs/report/`, `docs/system_design/`, `benchmarks/results/` | ~4.4 GB | Must never go to the Pi |
| **MOBILE ONLY** | `mobile/` (293 MB, mostly `node_modules`) | 293 MB | |
| **HARDWARE FIRMWARE** | `hardware/esp32_camera/CameraWebServer/` | 0.2 MB | `wifi_secrets.h` is git-ignored |
| **UNUSED** | `prototypes/seesay/` (nothing imports it), `models/yolo26n.pt` + `models/exported/yolo26n/` (evaluated, not adopted), `runs/`, `.agents/`, `.git-template/`, `.nested-git-backups/` (old seesay history), `.runtime/` (generated caches, 64 MB), `.pytest_cache/`, all `__pycache__/` | ~90 MB | Confirmed by import graph and config references, not by file name |

The release allow-list in `scripts/deploy/build_release.py` already matches this classification. A test build produced 720 KB of code and 605 MB of models, with no PC-only, mobile or firmware files and no secrets.

---

## 4. Findings

Severity: **P0** blocks a working Pi deployment · **P1** must fix before relying on it · **P2** worth fixing · **P3** minor.

### F1 (P0) — No Raspberry Pi access
Every Pi phase (inspection, transfer, install, camera, audio, performance, end-to-end) is blocked until the Pi is reachable over SSH. See §6 for exactly what I need.

### F2 (P0) — The whole restructure is uncommitted — **RESOLVED**: baseline commit `aa23ef6` on branch `pi-migration-baseline`, after a secret scan
`git status`: 48 entries; the tracked diff alone is 19 files, +659 / −3,535 lines. Most of the new code (`src/basira/{api,camera,control,inference,perception,services,speech,tools}`, `tests/`, `scripts/`, `deployment/`, `mobile/` changes) is untracked. There is **no rollback point** for this codebase today. Before any transfer, commit it, or at least put it on a branch. I have not done this, because commits are your call.

### F3 (P0) — Root cause of `RuntimeError: operator torchvision::nms does not exist` — **FIXED on the PC side** (§7); not yet run on the Pi
What the code and packages show:
- This error is raised **when `import torchvision` runs**: torchvision's compiled extension did not load against the torch in the same environment, then its Python side tries to register `nms` and fails. **It always means the torch and torchvision binaries do not match.** It is not a missing feature, and installing an "nms" package cannot fix it.
- Ultralytics 8.4.84 reads torchvision's *version metadata* when it is imported (`ultralytics/utils/__init__.py:57`), so torchvision must be installed. It only *imports* torchvision for streams, videos and large batches (`engine/predictor.py:273`). Single-frame predict uses its pure-torch `TorchNMS`. Basira passes single frames, so **detection does not import torchvision** (measured: `torchvision` absent from `sys.modules` after NCNN predict).
- **EasyOCR imports torchvision** (`easyocr/model/modules.py`, `recognition.py`). With a mismatched pair, Basira's detector would start, then OCR would fail when used. `verify_pi.sh` imports `easyocr`, so it would report this.
- The old code (`git show HEAD:src/basira/core/detector.py`) used an unpinned `ultralytics` from PyPI. That lets pip pull torch and torchvision from different sources or at different times. That is the most likely cause on the previous Pi.
- The new setup pins a **matched** pair (`torch==2.12.1+cpu`, `torchvision==0.27.1+cpu`), and both exist for aarch64 cp311/cp313. One remaining risk: the venv uses `--system-site-packages` (needed for Picamera2). If Debian's `python3-torch` or `python3-torchvision` is ever installed through apt and a venv install fails part-way, the venv can mix the two. `setup_pi.sh` does not check for this.
- **Recommended fix (needs your OK):** add a check to `verify_pi.sh` that prints `torch.__file__`, `torchvision.__file__` and both versions, and runs `torchvision.ops.nms` on a tiny tensor. Also have `setup_pi.sh` refuse to continue if apt's `python3-torch*` is installed. **Not yet changed.**

### F4 (P1) — PyTorch is a hard runtime dependency, even with NCNN
Measured: loading the NCNN model through `ModelManager` imports `torch`, because Ultralytics is built on torch and `_pin_torch_threads` imports it directly. On Windows the process grew by about 600 MB (torch plus model); the Pi figure is unmeasured. Removing torch from the Pi would mean:
1. Replacing Ultralytics at runtime with direct `ncnn` inference plus NumPy/OpenCV decoding and NMS, which is an architecture change.
2. Replacing EasyOCR, which needs torch and torchvision anyway.

Without (2), (1) saves nothing on disk and only some memory, since EasyOCR loads torch when used. **Recommendation: keep torch (CPU wheels, matched pair) for now, fix F3, and measure on the Pi before deciding.** Removing it is a change I will not make without your approval.

### F5 (P1) — NCNN threading is sensitive to CPU contention (not conclusive)
On this PC, `yolo11n_416_ncnn_model` medians were about 30 ms with 0, 1 or 4 threads but **214 ms with 3 threads**, and p90 latency reached 200–500 ms. The PC was at **100% CPU from other programs** (Docker, Chrome, OneDrive) during the run, so these numbers are not a valid benchmark and do not reproduce the 18 ms in `docs/audit.md`. They do show that multi-threaded NCNN degrades badly when it shares cores. On the Pi, detection shares four cores with camera capture, TTS and OCR, and the `pi` profile uses 3 threads. **The thread count must be chosen from Pi measurements under the combined load.**

### F6 (P1) — Installed lock files (verified installable on paper) — **UPDATED**: the original locks were *not* closed. `ultralytics` requires `nvidia-ml-py` on every platform and it was not pinned, so pip would have added it unpinned. It is now pinned, and `scripts/deploy/pi_locks.py` checks closure as well (§7)
Both `deployment/requirements-pi-bookworm.lock` and `...-trixie.lock` resolve completely for Linux aarch64, with markers evaluated for the target Python and the system NumPy pinned the way `setup_pi.sh` pins it.
- pip's own `--platform` dry-run is **not** a valid check here: it evaluates environment markers against this PC's Python 3.13. That produced a false Bookworm NumPy conflict (`ml-dtypes ... python_version >= "3.12"`).
- Limits: my check covers the 69 pinned packages, not undeclared transitive ones. It also assumes Bookworm ships NumPy 1.24.2 and Trixie 2.2.4. `setup_pi.sh` reads the real value on the device.

### F7 (P1) — Release builder can silently omit the production model — **FIXED** (§7)
`build_release.py` stages models with `optional=True`. A missing `yolo11n_416_ncnn_model` prints `not included (absent)` and the build still succeeds. The Pi would then start on the fallback, or refuse to start. Suggest making the production model, its fallback and the Piper voices mandatory. Minor: the docstring mentions a `--with-faces-dir` option that does not exist. **Not yet changed.**

### F8 (P1) — EasyOCR on ARM uses dynamic quantization
With `gpu=False`, EasyOCR calls `torch.quantization.quantize_dynamic`. On this PC (torch 2.12) it works, with a warning that the API is deprecated. On aarch64 it needs the QNNPACK engine. That has not been tested and has to be confirmed by the OCR check on the Pi.

### F9 (P1) — Features in the project description that do not exist in code
Speech recognition / voice commands / push-to-talk, low-light or night-vision handling, the Omi / XIAO ESP32-S3 glasses link, CLIP and GPS. These are **unimplemented**, not broken. Adding any of them is new development, and I need your direction on scope before building them (see §6).

### F10 (P2) — API is plain HTTP on the LAN
The `pi` profile enables the API. Any device on the same Wi-Fi can read the bearer token. This is fine on a private hotspot and not on shared Wi-Fi.

### F11 (P2) — Optional models shipped twice
MiDaS ships as both `.tflite` and `.onnx` (64 MB each) for a feature that is off by default. Once LiteRT is confirmed on the Pi, the `.onnx` copy can be dropped. The release is then about 540 MB.

### F12 (P3) — Unreliable or empty features still reachable
Currency (unreliable) and emotion (no model) are off by default but can be switched on. Options: leave them as is, hide them behind a clear "experimental" flag, or remove them. **Your decision.**

### Confirmed sound (no action needed)
- **One camera owner.** A single adapter thread owns the device and publishes into a size-one `FrameBuffer`; OCR stills go through the same object under a device lock. No feature opens the camera a second time.
- **CSI capture does not use `cv2.VideoCapture(0)`.** It goes through Picamera2 `RGB888`, which is B,G,R in memory and so matches OpenCV.
- **Slow work stays off the detection thread.** OCR and scene description run on a single-worker pool; depth, face and currency run on their own single-worker pools.
- **Safe startup and shutdown.** A model failure stops startup with a spoken warning, shutdown runs in a `finally` block, and SOS cannot send in the simulation profile or in dry run.
- **No hardcoded paths or IPs.** There are no Windows paths or IP addresses in `src/` (a test enforces this). Windows-only code (SAPI, `CAP_DSHOW`) is guarded and never selected on Linux.

---

## 5. Dependency picture (summary; full audit is the Phase Three deliverable)

| Dependency | Needed by | On the Pi? | Notes |
|---|---|---|---|
| ultralytics 8.4.84 | detection | Yes | Brings torch; `YOLO_AUTOINSTALL=false` and `YOLO_OFFLINE` set by Basira |
| torch 2.12.1+cpu / torchvision 0.27.1+cpu | Ultralytics (always), EasyOCR | Yes, as a **matched pair from the CPU index** | See F3/F4. PyPI aarch64 torch pulls about 2.5 GB of CUDA libraries, hence the CPU index |
| ncnn | production detector | Yes | |
| onnxruntime | ONNX models (benchmark/fallback only) | Questionable | Production uses NCNN. Removable if no `.onnx` model is configured; needs your OK |
| ai-edge-litert | MiDaS `.tflite` | Only if depth is used | |
| opencv-python | everything | Yes | 4.11 on Bookworm (NumPy 1.x), 4.13 on Trixie |
| numpy | everything | **System version** | Must match the apt Picamera2 build |
| picamera2, libcamera, gpiozero, lgpio | camera, buttons | Yes, **apt only** | Reached through `--system-site-packages` |
| piper-tts, pygame, espeak-ng (apt) | voice | Yes | |
| easyocr (`--no-deps`) + scikit-image, scipy, shapely, pyclipper, python-bidi | OCR | Yes if OCR is wanted | `--no-deps` avoids `opencv-python-headless` overwriting OpenCV |
| edge-tts, gTTS | optional cloud voices | Questionable | Off by default (`BASIRA_TTS_ALLOW_CLOUD=false`); about 10 small packages with aiohttp |
| pytest | on-device tests | Until acceptance | |
| Ollama + Qwen2.5-VL 3B | scene description | **Not installed; not proposed yet** | Several GB of RAM; needs a measured decision |
| CUDA / GPU packages | — | **Never** | |

---

## 6. What I need from you to continue

1. **Raspberry Pi access** (unblocks F1). Power on the Pi on the same network as this PC and give me its hostname or IP and the username. Then either:
   - install an SSH key: `ssh-keygen -t ed25519` on this PC, then `ssh-copy-id <user>@<pi>`; or
   - run `python3 scripts/deploy/inspect_raspberry_pi.py` on the Pi and paste the output, and I will carry on remotely through you.
2. **Rollback point** (F2). May I commit the current working tree to a new branch, for example `pi-migration-baseline`?
3. **Approvals for the small safe fixes** listed above: F3 diagnostics in `verify_pi.sh`/`setup_pi.sh`, and F7 mandatory models in `build_release.py`. Each would come with a test.
4. **Scope decisions:**
   - Do you want any of the unimplemented features (F9) built for the graduation demo, especially voice commands / push-to-talk and the XIAO glasses link?
   - What should happen to currency and emotion (F12)?
   - Should Qwen/Ollama be evaluated on the Pi at all, or stay off?
5. **AI HAT+ 2**: is one physically fitted? Nothing in the code uses it today. I will only integrate it if it is present and the models are supported on it.

---

## 7. Preparation work done after the audit (approved 7 Nov 2026)

Nothing below touched the Raspberry Pi.

| # | Change | Files | Evidence |
|---|---|---|---|
| 1 | **Rollback point.** Branch `pi-migration-baseline`, commit `aa23ef6` with the whole audited tree. Before committing, the 226 new/changed files were scanned for tokens, keys, credentials and private data: no hits; the only IPs are a UI placeholder and a LAN example in a docstring | git | `git log` |
| 2 | **F3: torch/torchvision cannot be silently mixed.** New `check_torch.py`. It reports versions and binary locations, refuses copies outside the venv, duplicate installs of different versions, and mismatched pairs (version or `+cpu`/`+cu` tag), and **calls the real `torchvision.ops.nms`**. `setup_pi.sh` now: refuses apt `python3-torch*`; refuses to run without a lock (the unpinned fallback is gone); installs with `--no-deps --only-binary=:all:`; runs `pip check` and a duplicate-OpenCV guard; stops if `check_torch.py --expect-cpu` fails. `--fresh-venv` moves an old venv aside rather than reusing its leftovers. `verify_pi.sh` runs the same check | `scripts/deploy/check_torch.py`, `setup_pi.sh`, `verify_pi.sh` | Passes on this PC (matched cu130 pair, NMS kept `[0, 2]`); `--expect-cpu` correctly fails on the PC's CUDA build. 23 tests, including sandboxed runs of `setup_pi.sh` that confirm the refusals happen before any `sudo`/`apt` call |
| 3 | **F7: mandatory models.** `build_release.py` has an explicit model table (files, owning feature, edition, mandatory). It refuses to build if a YOLO 416/320 NCNN file or a Piper voice is missing, empty, an LFS pointer, a bad NCNN `.param` or invalid JSON. In `full`, the OCR, face and depth models are mandatory too. It writes `MODEL_MANIFEST.json` (bytes, SHA-256, feature) and a `RELEASE` file (edition, git revision); both are listed in the checksum manifests | `scripts/deploy/build_release.py`, `deploy_pi.sh --edition` | 24 tests; both editions build from this repository |
| 4 | **Two editions.** Profiles `basira-core` and `basira-full` extend `pi` (new `BASIRA_PROFILE_EXTENDS`). An unknown profile name is now a startup error instead of silently loading nothing. Unreliable features (currency, emotion, colour, depth, metric depth fusion, scene VLM, cloud voices) are off in both; full turns on OCR and faces. **No feature code was removed** (a test checks that every perception module still exists) | `config/profiles/basira-{core,full}.env`, `src/basira/env.py`, `config.py`, `deployment/basira.service` (`__PROFILE__`) | 8 tests |
| 5 | **Per-edition locks.** `pi_locks.py` reads the exact aarch64 wheel metadata of every pin and checks: wheel exists, Requires-Python including upper bounds, system NumPy, closure (every dependency pinned and in range, nothing unneeded). It derives the core locks from the full ones. Result: **all four locks OK**. Core: 47 pins; full: 70 | `scripts/deploy/pi_locks.py`, `deployment/requirements-pi-{bookworm,trixie}{,-core}.lock` | 26 offline tests; live check against PyPI and the PyTorch index |
| 6 | **Read-only first inspection** for the Pi, piped over SSH; nothing is copied to the Pi | `scripts/deploy/pi_readonly_inspect.sh` | 2 tests (syntax; no state-changing commands) |
| 6b | **Emulated ARM64 install** (Docker/QEMU Debian Trixie with the Raspberry Pi apt repo, not a Pi): the real `setup_pi.sh --edition core` installed all 47 pinned wheels with `--no-deps`; `pip check` was clean; `check_torch.py --expect-cpu` passed with **`torchvision.ops.nms` running on aarch64**. It also found `$USER` unset under `set -u` in non-login shells, now fixed | `setup_pi.sh` | `BASIRA_TEST_RESULTS.md` §3 |
| 7 | **Leaner releases.** Not shipped any more: `yolo11n.pt` (no Pi profile loads it), `midas_v21_small_256.onnx` (duplicate of the `.tflite`), and the export helper `model_ncnn.py`. The 224 px model is now full-only, as a validation aid | `build_release.py` | core 141 MB, full 536 MB (was 605 MB for everything) |

Windows test suite after the changes: **461 passed, 2 skipped, 0 failed** (was 375 passed, 2 skipped). See `BASIRA_TEST_RESULTS.md`.

## 8. Migration problems vs missing development work

The migration's job is to make what **exists** run correctly on the Pi. Features that were never built are **development work**. They stay graduation requirements, and none of them is hidden or counted as a migration failure.

**Migration problems (get existing code running on the Pi):**

| Item | State |
|---|---|
| torch/torchvision mismatch (`torchvision::nms`) | Prevented and detected (§7.2); confirm on the Pi |
| Incomplete lock (`nvidia-ml-py`) | Fixed |
| Release could ship without its detector | Fixed |
| CSI camera, colour order, autofocus | Code exists; **needs the Pi** |
| Audio output under systemd (PipeWire, linger) | Code exists; **needs the Pi** and a speaker |
| NCNN thread count under real load | **Needs the Pi** (F5) |
| OCR (EasyOCR quantization on ARM), memory | **Needs the Pi** (F8) |
| GPIO buttons, systemd watchdog | **Needs the Pi** |
| First real Telegram send | Needs your authorization and a consenting recipient |

**Missing development work (never implemented; still required by the project description):**

| Feature | What exists today | What is missing |
|---|---|---|
| Speech recognition / voice commands / push-to-talk | Nothing (no microphone code) | Speech-to-text engine (offline, Arabic and English), command grammar, push-to-talk input, tests |
| Low-light / night vision | Nothing (only CLAHE inside OCR) | Low-light detection, camera exposure/gain control or enhancement, a spoken warning when the image is too dark |
| Omi / XIAO ESP32-S3 glasses link | Generic MJPEG adapter; XIAO pins in the firmware (commented out) | XIAO build and test of the firmware, control channel (buttons, audio), pairing |
| GPS location for SOS | SOS stores latitude/longitude if given | A source: phone GPS through the app, or a GPS module |
| CLIP | Nothing | Not needed by any current feature; scope decision |
| Scene description with Qwen2.5-VL | Client written, never called | Ollama on the Pi, measured (deferred by your decision until core is measured) |
| Emotion recognition | Hook; **no model file** | A licensed model, and validation |
| Currency recognition | Colour heuristic; **unreliable** | A trained classifier and banknote photos |

## Overall status

**NOT READY.** The remaining mandatory blocker is F1: no Pi access, so no hardware, integration or end-to-end test has ever run on the Raspberry Pi. On the PC, F2, F3 (PC side), F6 and F7 are resolved, both editions build, all four locks check out, and 461/463 Windows tests pass (2 skipped). Nothing has been installed on or transferred to the Pi. Next steps: `BASIRA_RASPBERRY_PI_SETUP.md`.
