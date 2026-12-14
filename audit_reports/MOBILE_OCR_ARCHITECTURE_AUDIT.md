# BASIRA — Mobile OCR Architecture Audit

> **Superseded (2026-12-14):** the native on-device OCR described here (ML Kit / Apple Vision) was replaced by
> cloud reading through the phone. See `CLOUD_OCR_ARCHITECTURE.md`, `CLOUD_OCR_DEPLOYMENT_GUIDE.md` and
> `CLOUD_OCR_TEST_RESULTS.md`. Kept for the record; the job system it describes is still the base.

Date: 2026-12-14 · Audited revision: `4020304` (the deployed Full edition) · Branch with the
changes: `basira-mobile-ocr` (worktree `C:\Users\Mohanad sherif\dev\basira-mobile-ocr`).
Everything below was read from the code. Nothing was run on the Raspberry Pi or a phone.

## 1. How "read text" worked before this change

```mermaid
sequenceDiagram
    participant U as Trigger (button / app / voice)
    participant C as Controller.request_read
    participant P as on-demand pool (1 thread)
    participant Cam as Picamera2Camera
    participant E as EasyOCR (lazy)
    participant V as VoiceEngine
    U->>C: request_read()
    C->>C: _run_exclusive (one slow task at a time)
    C->>V: say "Reading" (medium)
    C->>P: submit task
    P->>Cam: capture_high_resolution()
    Note over Cam: switch_mode_and_capture_array under _device_lock<br/>live frames stop during the switch
    P->>E: read(image) — first call loads models (7.7–8.1 s on the Pi)
    Note over E: 8–49 s per still on the Pi 5 (user measurements)
    P->>V: read_aloud(line) per line ("reading" priority 2.5)
```

| # | Question | Finding (at `4020304`) |
|---|---|---|
| 1 | How the read action executes | Every trigger (GPIO `buttons.py:26`, window key `display.py:78`, `POST /commands/read`, voice) calls `Controller.request_read` (`controller.py:115`). It runs on a single-thread `ThreadPoolExecutor` (`controller.py:32`) via `_run_exclusive` (`:100`): capture (`:124`) → `OcrReader.read` (`:125`) → `voice.read_aloud` per line (`:139`). |
| 2 | Does OCR block object detection? | Not the detector thread (separate pool), but EasyOCR/PyTorch competes for the Pi's 4 cores with NCNN (3 inference threads, `pi.env`). The effect on detection rate was never measured. EasyOCR also needed ≈1.33 GB of extra RAM (measured on x86 by this work, `benchmarks/results/mobile_ocr/`). |
| 3 | Does high-res capture pause the live camera? | **Yes.** `switch_mode_and_capture_array` (`sources.py:333`) runs under `_device_lock` (`:240`), so the reader thread cannot publish frames during the mode switch. |
| 4 | Mode-switch duration | **Never measured.** Now recorded per capture (`Picamera2Camera.still_interruptions_ms`, exposed as `ocr.still_capture_pauses_ms` in `GET /diagnostics`). |
| 5 | Timeout and cancellation | `BASIRA_OCR_TIMEOUT` (12 s, `config.py:123`) is used **only** by the ESP32 HTTP still (`streamer.py:72`). EasyOCR inference had **no timeout and no cancellation**. The voice assistant waited `READ_WAIT = 90 s` (`assistant.py:37`) and then said "it may still be spoken" (`:251`). |
| 6 | Can stale frames be returned? | CSI: no (the still is taken after the mode switch). Other adapters: `CaptureCamera.capture_high_resolution` (`sources.py:58`) returned a copy of whatever frame was in the slot, **with no age check** — a frozen webcam/stream would give an old picture. |
| 7 | How voice completion is tracked | `Controller.result_count` / `last_result` polled by the assistant. A failed reading ended the session as **`done` with no response** (`assistant.py:164`), i.e. reported as success. |
| 8 | Are mobile requests authenticated? | Yes: one shared bearer token (constant-time compare), private-network clients only, 6-digit one-time pairing PIN, 64 KiB body cap. All paired phones share the same token: there is no per-device identity. |
| 9 | Can a paired device process background jobs? | No job mechanism existed. The app polls `/status` etc. every 2 s **in the foreground only**. |
| 10 | Native OCR compatible with the Expo app? | Expo SDK 57.0.34, React Native 0.86.3, React 19.2.3. Expo Go cannot load custom native modules, so ML Kit / Apple Vision need a **development build** (`expo prebuild` + Gradle/Xcode, or EAS). Web has no native module. |

Other observations:
* Autofocus: only `AfMode=2` (continuous) is set when the camera opens (`sources.py:277`). No focus
  scan was triggered before the OCR still, and the lens state was never reported.
* The capture's quality (darkness, blur) was not checked, so "No readable text found" gave no reason.
* The user's handwriting samples (`plag`, `٥٥` for "play good") and the 32 s no-text capture show
  EasyOCR on the Pi is both slow and weak on handwriting; the existing evaluation
  (`scripts/evaluation/evaluate_ocr.py`) used only clean rendered text.

## 2. Target architecture (implemented on `basira-mobile-ocr`)

```mermaid
flowchart LR
    subgraph Pi[Raspberry Pi 5 — safety-critical, always local]
        CAM[IMX708 camera] --> DET[YOLO11n NCNN detector] --> ALERTS[Hazard alerts]
        VOSK[Vosk intent] --> CTRL[Controller]
        CTRL -->|fresh AF still| JOBS[OcrJobManager<br/>in-memory jobs + JPEG]
        JOBS -->|on_finished, once| TTS[Piper TTS queue]
        ALERTS -->|danger/high priority| TTS
        API[Local API :8765<br/>bearer token + claim token]
        JOBS --- API
    end
    subgraph Phone[Android / iOS app — foreground]
        W[OCR worker] -->|long poll, claim, GET JPEG| API
        W --> MLK[ML Kit Latin<br/>Android, offline]
        W --> VIS[Apple Vision<br/>iOS, offline]
        W -. consent on phone AND glasses .-> CLOUD[Cloud OCR service<br/>owner-run, HTTPS]
        W -->|POST result| API
        UI[OCR panel] --> API
    end
    TTS --> BT[Bluetooth headphones]
```

Responsibilities stay as the brief requires: the Pi keeps the camera, detection, hazard warnings,
voice commands, capture, authentication, Piper speech and SOS; the phone only turns a JPEG into
text. The Pi never needs EasyOCR loaded in `mobile` mode.

### Request lifecycle

```mermaid
stateDiagram-v2
    [*] --> capturing: request (voice / app / button)
    capturing --> pending: fresh still attached
    capturing --> failed: camera_failed
    pending --> claimed: phone claims (claim token)
    claimed --> processing: phone downloads JPEG
    processing --> completed: text
    processing --> no_text
    processing --> failed: provider failure code
    claimed --> pending: claim lapsed (attempts left)
    claimed --> failed: worker_timeout (no attempts left)
    capturing --> cancelled
    pending --> cancelled
    processing --> cancelled
    pending --> expired: job deadline (25 s default)
    processing --> expired
    completed --> [*]
    no_text --> [*]
    failed --> [*]
    cancelled --> [*]
    expired --> [*]
```

On every terminal state the JPEG is dropped and `on_finished` runs exactly once — the only place
a phone result is spoken.

### Voice command sequence

```mermaid
sequenceDiagram
    participant User
    participant VA as VoiceAssistant (Vosk)
    participant C as Controller
    participant J as OcrJobManager
    participant Ph as Phone worker
    participant V as VoiceEngine (Piper)
    User->>VA: "Read this text"
    VA->>C: request_read(english=True, origin="voice")
    alt no phone polled in the last 20 s
        C->>V: "Text reading needs the Basira app open on your phone"
        VA-->>User: session failed (read_unavailable)
    else phone online
        C->>J: create job (capturing)
        C->>V: "Reading"
        C->>J: attach fresh JPEG (pending)
        Ph->>J: long poll → claim → GET image
        Ph->>Ph: on-device OCR
        Ph->>J: POST result (claim token)
        J->>C: on_finished(job) — once
        C->>V: read_aloud(lines) — yields to danger alerts
        VA-->>User: session done (response = text) or failed (read_failed)
    end
```

### Error recovery

| Failure | Detected by | What the user hears | Job end state |
|---|---|---|---|
| No phone running the app | `worker_online()` at request time | "Text reading needs the Basira app open on your phone" (at once) | not created |
| Camera error / frozen frames | `capture_still` exception or no new frame in 5 s | "The camera could not take a picture for reading" | failed `camera_failed` |
| Phone leaves Wi-Fi / app backgrounded mid-job | claim lapses after 15 s | retried once, then "The phone did not finish reading in time" | failed `worker_timeout` |
| Phone never answers | job deadline 25 s | "The phone did not finish reading in time" | expired `timeout` |
| Phone cannot read the language | provider capability | "The phone cannot read this language" | failed `unsupported_language` |
| No text / dark / blurred | phone result + provisional quality hints | "No readable text found" (+ "too dark" / "hold still" if measured) | no_text |
| User cancels | `POST /ocr/cancel` or voice cancel | "Reading cancelled"; late result refused (409) | cancelled |
| Duplicate / replayed result | same claim token + identical body | nothing (answered as duplicate) | unchanged |

### Privacy and image retention

```mermaid
flowchart LR
    A[IMX708 still] -->|in memory, never on SD card| B[Job JPEG]
    B -->|claim token holder only, Cache-Control: no-store| C[Phone RAM]
    C -->|offline provider| D[ML Kit / Vision on the phone]
    C -. only if allow_cloud on glasses AND consent in app .-> E[Owner-run HTTPS OCR service]
    B -->|job ends: completed/failed/expired/cancelled| X[(deleted)]
    C -->|provider finished| X
    R[Process restart] --> X
```

### Safety-critical audio interaction

OCR text uses the existing `read_aloud` path (priority 2.5, `persist=True`). Danger (0) and high
(1) warnings interrupt it, and the interrupted line is replayed afterwards
(`test_danger_interrupts_ocr_narration_which_then_resumes`). The OCR mode-switch pause is now
measured; it can only trigger the existing "camera lost" warning if it exceeds
`BASIRA_CAMERA_STALL_SECONDS` (3 s), and frames older than `BASIRA_MAX_FRAME_AGE` never produce
alerts, so no stale detection is presented as live.

## 3. Acceptance targets (engineering targets, none yet demonstrated on hardware)

| Metric | Target | Status |
|---|---|---|
| Printed-text CER (controlled samples) | ≤ 5 % | pending on phone; EasyOCR x86 on 6 rendered images: 0 % |
| Warm OCR inference | < 3 s | pending (phone) |
| End-to-end response | < 5 s median | pending |
| English | required | ML Kit Latin (Android), Vision (iOS) — implemented, unvalidated |
| Arabic | required | **not available offline on Android** (ML Kit has no Arabic); iOS only if Vision reports it; cloud opt-in |
| Handwriting | set after first measurement | pending; ML Kit is not designed for handwriting |
| Duplicate spoken results | 0 in tested scenarios | 0 in automated tests |
| Unauthorized image access | 0 | 0 in automated tests |
| Safety-warning suppression | 0 | 0 in automated tests |
| Core regression failures | 0 | see `MOBILE_OCR_TEST_RESULTS.md` |
