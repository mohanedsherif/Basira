# Basira Smart Glasses

Basira is an AI-powered smart glasses prototype for visually impaired users. It takes video from
a Raspberry Pi CSI camera (or a webcam, a recording, or an ESP32-CAM), detects objects with YOLO,
works out their direction, and announces them in English or Arabic using offline speech.

Basira is a student prototype. It is not a certified mobility or safety device, and it misses
obstacles. See `docs/performance_report.md` for measured results and `docs/audit.md` for
the status of each feature.

## Project Structure

```text
src/basira/              Python application
  camera/                Camera sources (CSI, webcam, recordings, ESP32)
  inference/             Model loading and fallback
  perception/            Detection, alerts, distance, depth, faces, text
  speech/                Phrases, speech engines, voice queue
  control/               Controller, GPIO buttons, run loops
  api/  services/        Local HTTP API, SOS
  tools/                 Camera calibration, face enrolment
config/profiles/         Settings for the three operating modes
deployment/              systemd service and Raspberry Pi lock files
scripts/
  deploy/                Build, transfer, set up and verify on the Pi
  benchmarks/            Speed and stability measurements
  evaluation/            Accuracy, depth and OCR measurements
  models/                Model export and calibration data
  dev/                   Windows development setup
tests/                   Automated tests
mobile/                  Expo React Native client
hardware/esp32_camera/   ESP32-CAM firmware (copy wifi_secrets.example.h to wifi_secrets.h)
models/                  Local AI model weights
docs/                    Deployment guide, audit, reports, design documents
prototypes/              Older experiments, not used by the application
```

See [docs/project_inventory.md](docs/project_inventory.md) for what is used and what ships to the Pi.

## Operating modes

`BASIRA_PROFILE` selects a file in `config/profiles/`. Values in `.env` override it, and real
environment variables override both. All three modes run the same detection and alert code.

| Profile | Mode | Camera | Speech | Window |
|---|---|---|---|---|
| `dev` | A: development | webcam, or ESP32 with `BASIRA_CAMERA_BACKEND=mjpeg` | offline | yes |
| `simulation` | B: recorded testing | test pattern, video or image folder | none | no |
| `pi` | C: production | CSI through Picamera2 | offline | no |

## Run on Windows

```powershell
powershell -ExecutionPolicy Bypass -File scripts\dev\setup_windows.ps1 -Cuda -Ocr -Voices
$env:PYTHONPATH="src"
.\.venv\Scripts\python.exe -m basira
```

Leave out `-Cuda` on a PC without an NVIDIA GPU. To replay a recording with no hardware:

```powershell
$env:BASIRA_PROFILE="simulation"
$env:BASIRA_CAMERA_BACKEND="opencv"
$env:BASIRA_CAMERA_SOURCE="path\to\walk.mp4"
.\.venv\Scripts\python.exe -m basira
```

Keys in the window: `R` read text, `S` describe the scene, `M` mute, `L` language, `+`/`-`
confidence, `Q` quit.

## Run on Raspberry Pi 5

See [docs/deployment.md](docs/deployment.md). There is no window there; control
comes from GPIO buttons (`BASIRA_GPIO_*`) and the mobile app.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q               # everything
.\.venv\Scripts\python.exe -m pytest tests -q -m "not slow"  # skip the memory test
cd mobile; npm test                                          # mobile client
```

Tests marked `hardware` are skipped away from a Raspberry Pi. See `docs/test_report.md`.

## Settings

Copy `.env.example` to `.env`. Common ones:

```powershell
$env:BASIRA_INPUT_SIZE="416"          # model input; exported models keep their own size
$env:BASIRA_CONFIDENCE="0.40"         # chosen from measurements, see the performance report
$env:BASIRA_DETECT_OBJECTS="all"      # announce everyday objects too
$env:BASIRA_LANGUAGE="both"           # en, ar or both
$env:BASIRA_VOICE_RATE="+10%"
$env:BASIRA_COLOR_DETECTION="true"
$env:BASIRA_EMOTION_DETECTION="true"
$env:BASIRA_FACE_RECOGNITION="true"
$env:BASIRA_CURRENCY_DETECTION="true"
```

Clothing colour of people (`BASIRA_CLOTHING_COLOR_ENABLED`, off by default) is a prototype not yet
validated on the Pi camera: see [docs/clothing_color.md](docs/clothing_color.md).

What the model can see: the 80 COCO classes. It has no class for doors, stairs, kerbs, potholes,
walls or poles. `door` and `stairs` are in the phrase table for a future custom model, and the
app logs at startup which configured labels the loaded model cannot produce.

Basira speaks distances in metres only after `python -m basira.tools.calibrate` has validated your
camera; otherwise it gives direction only.

## Offline speech

Speech is synthesised on the device with Piper, falling back to espeak-ng on Linux and SAPI on
Windows. Voices go in `models/piper/` (`setup_windows.ps1 -Voices` fetches them). Fixed phrases
are cached as audio. Set `BASIRA_TTS_ALLOW_CLOUD=true` to let edge-tts improve the cached phrases
when online. Piper's current releases are GPL-licensed; check that suits how you distribute
Basira.

## Local face recognition

Face recognition uses OpenCV's YuNet detector and SFace recognizer, so it adds
no Python dependency or TensorFlow requirement. Download the two OpenCV Zoo ONNX
model files into `models/` as `face_detection_yunet_2023mar.onnx` and
`face_recognition_sface_2021dec.onnx`, then enroll a consenting person:

```powershell
Invoke-WebRequest https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx -OutFile models/face_detection_yunet_2023mar.onnx
Invoke-WebRequest https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx -OutFile models/face_recognition_sface_2021dec.onnx
$env:PYTHONPATH="src"
python -m basira.tools.register_face "Ahmed" "أحمد"
```

Enrollment uses whichever camera is configured.

Enrollment averages 10--20 live face embeddings and saves only that numerical
embedding plus the supplied names under `.runtime/faces/`; camera images are not
saved. Enroll people only with their consent. The data remains local to this
machine and can be removed by deleting that person's `.npz` file in
`.runtime/faces/`. Recognition uses a strict cosine threshold (0.363); uncertain
matches are announced as “Someone”. Range depends on the camera resolution and has
not been measured on the CSI camera.

## On-demand text reading (OCR)

Press `R` in the camera window, a GPIO button, or Read text in the app to read a
sign, document, label, or medicine box. Basira says “Reading” and takes one
high-resolution still: a full-resolution capture on the CSI camera, or a temporary
SVGA `/capture` on the ESP32. OCR never runs continuously. Text is read to the end;
safety alerts interrupt it and it then resumes.

Install the optional EasyOCR package once; it uses the PyTorch already installed
by Ultralytics and downloads its OCR model files on first use:

```powershell
python -m pip install --no-deps easyocr==1.7.2
python -m pip install python-bidi pyclipper shapely scikit-image scipy pyyaml ninja
```

EasyOCR reads Arabic and English in the same capture. Low-confidence words are
discarded; lines are ordered by their image position, with Arabic words ordered
right-to-left, and each line is sent directly to the matching voice. Use
`BASIRA_OCR_CAMERA_FRAMESIZE=9` for XGA (1024×768) when the ESP32 has enough
memory and the extra capture time is acceptable. Set `BASIRA_OCR_CAPTURE_URL`
if `/capture` is not hosted beside the configured camera-control URL.

### Cloud reading through the phone (`BASIRA_OCR_PROVIDER=mobile_cloud`, opt-in)

With this setting the glasses take three fresh photographs in one still-mode session. Live video
pauses during the capture; every pause is measured and shown in diagnostics, and its length on
the Pi is still to be measured. The paired Basira app sends them to
the BASIRA cloud OCR backend (`cloud/ocr_backend`), which asks OpenAI to read them in a single
request, and the glasses speak the checked text with Piper. The phone only transfers photographs
and text. The OpenAI key exists only on the backend. Cloud reading is off until the user switches
it on in the app, and EasyOCR is never used as a fallback.

Docs: `audit_reports/CLOUD_OCR_ARCHITECTURE.md` and `audit_reports/CLOUD_OCR_DEPLOYMENT_GUIDE.md`.

## Depth estimation (obstacles YOLO cannot name)

MiDaS v2.1 Small runs in a background thread about once per second. It warns
"Obstacle ahead / on your left / on your right" (عائق أمامك) when something
stands in the walking path that YOLO did not detect, such as a wall, pole or box.
It reports relative depth only and never produces a distance in metres.

```powershell
# Raspberry Pi (fastest): TFLite + LiteRT runtime
Invoke-WebRequest https://github.com/isl-org/MiDaS/releases/download/v2_1/model_opt.tflite -OutFile models/midas_v21_small_256.tflite
pip install ai-edge-litert
# Anywhere, no extra package: ONNX through OpenCV (used automatically if LiteRT is missing)
Invoke-WebRequest https://github.com/isl-org/MiDaS/releases/download/v2_1/model-small.onnx -OutFile models/midas_v21_small_256.onnx

$env:BASIRA_DEPTH_ESTIMATION="true"
$env:BASIRA_DEPTH_INTERVAL="1.0"        # seconds between depth runs
$env:BASIRA_DEPTH_NEAR_THRESHOLD="0.25" # cell must be 25% closer than its row
$env:BASIRA_DEPTH_THREADS="2"           # CPU threads for depth; leaves cores for YOLO
$env:BASIRA_DEPTH_CONFIRM_RUNS="2"      # consecutive detections before speaking
```

Limitations: depth is relative, not metres. Glass, mirrors and plain white walls
confuse the model.
A drop such as stairs going down or a curb looks "far", not near, so it is not
detected yet. The obstacle grid assumes the glasses point slightly downward at
a fixed angle; tune the thresholds after mounting the camera.

## Raspberry Pi inference runtime (Phase 04)

The detector loads PyTorch `.pt`, ONNX `.onnx`, NCNN `*_ncnn_model/` and LiteRT
`.tflite` models through one interface (`src/basira/inference/`). It falls back to a
known-good model if the chosen one fails. If no model can run, it says so out loud
instead of going quiet.

```bash
python scripts/models/export_models.py --imgsz 320 416 --formats onnx ncnn  # reproducible exports + metadata
export BASIRA_MODEL_PATH=models/exported/yolo11n/yolo11n_416_ncnn_model
export BASIRA_INFERENCE_THREADS=4
python -m basira
python -m pytest tests
bash scripts/deploy/run_pi_validation.sh                                    # full benchmark on the Pi
```

Raspberry Pi setup (`requirements-pi.txt`), all configuration keys, benchmark
methodology, measured results and limitations are in
[docs/raspberry_pi_optimization.md](docs/raspberry_pi_optimization.md). Status:
implemented; Raspberry Pi hardware validation pending.

## Current Prototype Features

- ESP32-CAM MJPEG stream reader with reconnect handling
- YOLOv11n object detection using `models/yolo11n.pt`
- 50+ configured COCO object announcements, with 40+ model-supported classes enabled
- Direction and distance estimation
- Danger-zone alerts
- Bilingual English/Arabic voice output
- Priority voice queue with interrupt support
- Audio caching and local TTS fallback
- Color detection
- Currency detection prototype
- Scene summary and keyboard controls

## Notes

The configured camera stream is in `src/basira/config.py`. The default object detector expects YOLOv11 nano weights at `models/yolo11n.pt`; alternatively, set `BASIRA_MODEL_PATH` to another `.pt`, `.onnx`, `.tflite` or NCNN model before running the app. Emotion detection is optional and requires adding `models/emotion_model.tflite`.
