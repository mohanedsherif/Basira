# Project inventory: what is used, and what goes to the Raspberry Pi

How this was worked out: an import graph from `basira.app:main`, a search for definitions with no
callers, the `pi` profile settings, and the file list `scripts/deploy/build_release.py` produces.
Nothing here has run on a real Pi yet.

## Application code (`src/basira/`)

All modules are reachable from the entry point, except the two tools, which run on their own.

| Package | Contents | On the Pi |
|---|---|---|
| `camera/` | CSI, webcam, recordings, ESP32 stream | Active (CSI) |
| `inference/` | Model loading, fallback, metrics | Active |
| `perception/` | `detector`, `alerts`, `distance`, `ocr_reader` | Active |
| `perception/` | `depth_estimator`, `face_recognizer`, `color_detector` | Shipped, off by default |
| `perception/` | `scene_describer` | Shipped, off by default; never run against a real model |
| `perception/` | `currency_detector` | Shipped, off; measured as unreliable |
| `perception/` | `emotion_detector` | Shipped, off; its model file does not exist |
| `speech/` | Phrases, engines, voice queue | Active |
| `control/` | `controller`, `headless`, `buttons` | Active (`buttons` needs `BASIRA_GPIO_ENABLED`) |
| `control/` | `display` | Development only: the Pi runs without a window |
| `api/`, `services/` | Local API, SOS | Active; SOS sends nothing until dry run is turned off |
| `tools/` | `calibrate`, `register_face` | Run by hand |

## Models (`models/`)

| File | Size | Used by | In the Pi release |
|---|---|---|---|
| `exported/yolo11n/yolo11n_416_ncnn_model` | 10 MB | Production model | Yes |
| `exported/yolo11n/yolo11n_320_ncnn_model` | 10 MB | Fallback | Yes |
| `exported/yolo11n/yolo11n_224_ncnn_model` | 10 MB | Validation comparison only | Yes |
| `yolo11n.pt` | 5 MB | Last-resort fallback | Yes |
| `piper/` | 121 MB | Speech | Yes |
| `easyocr/` | 285 MB | Text reading | Yes |
| `midas_v21_small_256.tflite` | 64 MB | Depth (off by default) | Yes |
| `midas_v21_small_256.onnx` | 64 MB | Depth fallback when LiteRT is missing | Yes |
| YuNet, SFace | 37 MB | Faces (off by default) | Yes |
| `yolo26n.pt`, `exported/yolo26n/` | 25 MB | Nothing: not adopted | No |
| Other `exported/yolo11n/` ONNX and INT8 files | 40 MB | Benchmarks only; INT8 was rejected | No |

## Scripts (`scripts/`)

| Folder | Purpose | In the Pi release |
|---|---|---|
| `deploy/` | Build, transfer, set up and verify | Yes |
| `benchmarks/`, `evaluation/` | Needed by `run_pi_validation.sh` | Yes, until validation is done |
| `models/` | Export models, build calibration data | No |
| `dev/` | Windows setup | No |

## Not used by the application

| Item | Status |
|---|---|
| `prototypes/seesay/` | Early experiment. Nothing imports it; its images are only an optional input to `scripts/models/build_calibration_dataset.py` |
| `hardware/esp32_camera/` | Only for the ESP32 camera option; production uses CSI |
| `mobile/` | Separate client; talks to the API over Wi-Fi, never shipped to the Pi |
| `runs/`, `.agents/`, `.git-template/` | Empty folders |
| `.nested-git-backups/` | History of the old `seesay` repository; ignored by git |
| `.runtime/`, `datasets/`, `benchmarks/results/` | Generated data and measurements |
