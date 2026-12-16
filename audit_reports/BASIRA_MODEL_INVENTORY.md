# BASIRA: Model Inventory

Date: 2026-12-16. "Local" = `dev/basira-mobile-ocr/models` on the dev PC (`easyocr` and `piper` are
links to `dev/graduationProject/models`). "Release" = `dist/release-74fb463/models` (= what the Pi was
given, per `MODEL_MANIFEST.json`). "Pi" = what the Pi verification checks (presence only).

| Name | Architecture | Purpose (feature) | Format | Size | Input | Runtime | Local | Release 74fb463 | Dependencies | Validation status |
|---|---|---|---|---|---|---|---|---|---|---|
| yolo11n 416 NCNN | YOLO11n detector, COCO 80 classes | Object detection (production); person boxes feed clothing, face, distance | NCNN `.param/.bin` | 10.5 MB | 416 × 416, squashed (not letterboxed) | `ncnn` 1.0.20260526 via Ultralytics 8.4.84 (needs torch) | Yes | Yes (required) | ultralytics, torch, torchvision, ncnn | Detection confirmed on the Pi by the user; accuracy measured on COCO/PC only |
| yolo11n 320 NCNN | same | Fallback detector | NCNN | 10.5 MB | 320 | ncnn | Yes | Yes (required) | same | Fallback path tested on PC |
| yolo11n 224 NCNN | same | Speed comparison only | NCNN | 10.5 MB | 224 | ncnn | Yes | Yes (optional) | same | Validation only |
| yolo11n/11s/26n `.pt`, ONNX, INT8 ONNX | YOLO variants | Dev, benchmarks, calibration (11s was used for the 2026-12-05 tape check) | PyTorch / ONNX | 5-19 MB each | 224-416 | torch / onnxruntime | Yes | No | torch | PC benchmarks only |
| Hazard specialist | YOLO11n trained on ROD (stairs, pole, manhole, …) | Experimental "Possible stairs/pole…" (not one of the nine; relevant to depth/drop-offs) | PyTorch `.pt` | 5.2 MB | 416 | torch | Yes | **No** | torch | Held-out ROD split on PC: overall P 0.857 / R 0.635 at 0.35 (`hazard_classes.json`); split leak noted in earlier work; **not on glasses** |
| **YuNet** face_detection_yunet_2023mar | YuNet CNN face detector, 5 landmarks | Face recognition: detection + landmarks | ONNX | 0.23 MB | Any (set per crop, initial 320 × 320) | OpenCV `FaceDetectorYN` (OpenCV 4.11 in lock) | Yes | Yes (required) | opencv-python ≥ 4.5.4 | Real weights in PC tests on one public photo; **no accuracy measurement**; Pi: presence only |
| **SFace** face_recognition_sface_2021dec | SFace (MobileFaceNet-style) | Face embedding (128-d), cosine match ≥ 0.363 | ONNX | 38.7 MB | 112 × 112 aligned BGR | OpenCV `FaceRecognizerSF` (DNN, CPU) | Yes | Yes (required) | opencv-python | Same as YuNet; no FAR/FRR measured |
| **MiDaS v2.1 Small** (TFLite) | EfficientNet-Lite3 encoder + decoder, relative inverse depth | Depth: path obstacles; optional metric fusion (off) | TFLite | 66.3 MB | 256 × 256 RGB, ImageNet-normalised | LiteRT `ai-edge-litert` 2.3.0 (XNNPACK), 2 threads | Yes | Yes (required) | ai-edge-litert | PC: 68 ms median (x86, 2 threads); ONNX/TFLite maps correlate 0.99999; obstacle check fires on 61 % of general photos; **Pi: never run** |
| MiDaS v2.1 Small (ONNX) | same | Depth fallback | ONNX | 66.8 MB | 256 × 256 | OpenCV DNN | Yes | **No** | opencv | PC: 151 ms median |
| Distance model (KITTI pinhole) | Per-class effective height: person 1.830 m (passed), car 1.704 m (passed), truck 3.660 m (failed, unused) | Metric distance (opt-in `DISTANCE_MODE=model`) | JSON | 4.7 KB | Box height ratio + focal ratio | Pure Python | Yes | Yes (required) | none | KITTI leave-one-day-out: person 5.1 % median error, car 6.1 %; **car-mounted camera, not glasses**; refused after the failed on-device check |
| Camera calibration | Focal ratio + held-out error | Metric distance (only validated source) | JSON in runtime dir | — | — | — | No | No (created on the device) | none | Only on-device check (2026-12-05) failed: 126.7 % |
| Clothing colour | **No model** (HSV rules) | Clothing colour | Python | — | Person box regions 32 × 32 | NumPy/OpenCV | n/a | Code yes | opencv | Synthetic images only |
| Currency | **No model** (HSV + contours) | "Banknote-like region" | Python | — | Whole frame contours | OpenCV | n/a | Code yes | opencv | Synthetic patch only; **no Egyptian banknote model exists anywhere** |
| Emotion (FER2013 TFLite) | — | Emotion (not one of the nine) | TFLite | — | 48 × 48 gray | LiteRT | **Missing** | **Missing** | — | Broken/disabled (file absent) |
| EasyOCR CRAFT + Arabic recogniser | CRAFT detector + CRNN (Arabic/English) | On-Pi OCR (`pi_easyocr`, packaged default) | PyTorch `.pth` | 80 MB + 206 MB | Variable | torch | Yes | Yes (required) | easyocr, torch | Pi: 8-49 s per reading (earlier user runs); weak on handwriting |
| OpenAI `gpt-6-luna` (configurable `OPENAI_VISION_MODEL`) | Hosted vision-language model | Cloud OCR (`mobile_cloud`): EN/AR printed and handwriting | Remote API (Responses, strict JSON schema) | — | ≤ 3 JPEG, 2304 × 1296, `detail=high` | Backend (`cloud/ocr_backend`, openai 3.68.0) | n/a | n/a (backend runs on the PC, not the Pi) | internet, API key, backend | Capability per OpenAI docs (read 2026-12-14, not re-verified here); **0 real requests made** |
| Piper en_US-lessac-medium | VITS TTS | English speech | ONNX + JSON | 63.2 MB | Text | piper-tts 1.8.0 (onnxruntime) | Yes | Yes (required) | piper-tts | Confirmed on the Pi (audio output) |
| Piper ar_JO-kareem-medium | VITS TTS | Arabic speech | ONNX + JSON | 63.2 MB | Text | piper-tts | Yes | Yes (required) | piper-tts | Arabic speech on the Pi: not separately recorded as verified (BUG-025: the verify check cannot fail) |
| Vosk small en-us 0.15 | Kaldi ASR | Voice assistant (recording → text) | Model dir in `~/basira-stt` | — | 16 kHz audio | Separate venv | Not in repo | Not in release | vosk | Recording works on the Pi (user); recognition accuracy not established |
| silero_vad | VAD | Not referenced by `src/` | ONNX | 2.3 MB | — | — | Yes | No | — | Unused |

## Missing models for the nine requirements

| Feature | Needed | State |
|---|---|---|
| Egyptian currency | Denomination classifier/detector (paper + polymer, both sides, "not a note" class) | **None exists**; must be trained (roadmap D1) |
| Clothing colour | Optional person parsing/segmentation (e.g. a small human-parsing model) | None; current HSV approach needs no model |
| Accurate distance | Hardware range sensor, or face-size model for people | None |
| Depth | Any model with metric output or better floor reasoning | Only relative MiDaS |
