# BASIRA Phase 04 — Raspberry Pi inference runtime

> **Superseded in part.** Measured results, the chosen model and the current deployment steps are
> in `docs/performance_report.md` and `docs/deployment.md`. The old COCO128 numbers in
> `benchmarks/results/quality_dev_x86/` come from the training split, so they overstate accuracy.

Status: **IMPLEMENTED — HARDWARE VALIDATION PENDING.** No Raspberry Pi was available
while this phase was built. Every number in this document comes from a Windows x86-64
development PC and is labelled that way. Run `scripts/deploy/run_pi_validation.sh` on the Pi to
produce the real numbers before choosing the deployment model.

## 1. Architecture

```text
ESP32-CAM ──MJPEG/Wi-Fi──▶ StreamerThread (camera/streamer.py)
                             latest-frame slot (size 1: stale frames are dropped, never queued)
                             frame id + decode timestamp, connected flag, auto-reconnect
                                   │ get_latest(copy=False)
                                   ▼
                           DetectorThread (perception/detector.py)
                             pacing: BASIRA_INFERENCE_INTERVAL, doubled when the Pi is hot
                             resize (squash) to the model input, once per frame
                                   │
                                   ▼
                           ModelManager (inference/model_manager.py)
                             format detection → validation → runtime check → load + warmup
                             ┌ PyTorch .pt          (only format moved with .to(device))
                             ├ ONNX Runtime .onnx    (session rebuilt with N intra-op threads)
                             ├ NCNN *_ncnn_model/    (net reloaded with N threads)
                             └ LiteRT .tflite        (interpreter rebuilt with N threads)
                             fallback model · consecutive-failure health · stale-result flag
                                   │ InferenceResult[Detection(class_id, label, confidence, bbox_xyxy)]
                                   ▼
                           direction (thirds) · distance (height + optional MiDaS fusion)
                           danger zone · cooldowns · frame-age gate (BASIRA_MAX_FRAME_AGE)
                                   │
                                   ▼
                           VoiceEngine — Arabic / English, priority queue
PerformanceMonitor (utils/performance_monitor.py): FPS, latency, e2e, CPU, RSS, °C, throttling
```

The inference package (`src/basira/inference/`) imports nothing from the camera, voice or
display code. All four formats load through Ultralytics' `AutoBackend`, so letterbox,
NMS and box scaling are identical across runtimes. No custom decoders were written.

### What changed and why

| Problem found in the audit | Fix |
|---|---|
| `detector.py` called `self._model.to(device)` on every model. Ultralytics raises `TypeError` for any exported format, so only `.pt` could run (reproduced). | `ModelManager` moves only PyTorch checkpoints to a device. |
| Ultralytics `pip install`s missing runtimes at startup (`YOLO_AUTOINSTALL`). This hangs or fails on an offline Pi. | `prepare_ultralytics_environment()` sets `YOLO_AUTOINSTALL=false` and `YOLO_OFFLINE=true` (env overrides win). Missing runtimes give a clear error with the pip command. |
| Ultralytics never sets thread counts for ONNX Runtime, NCNN or LiteRT. | `BASIRA_INFERENCE_THREADS` rebuilds the session, net or interpreter with N threads. |
| NCNN plans kernels for the load-time thread count. Changing `opt.num_threads` afterwards made 4 threads **slower than 1** (13.5 vs 20 FPS, measured) and logged a warning per layer per frame. | The NCNN net is reloaded with the thread count set before `load_param`. Measured after the fix: 1 thread 111 FPS → 4 threads 173 FPS (desktop). |
| A model load failure killed the app with a traceback. A crashing runtime only printed errors, and warnings stopped silently. | Validated fallback model (tried once, no retry loop). After `BASIRA_MAX_INFERENCE_FAILURES` consecutive failures the fallback is restored once. Otherwise the user hears "Warning, obstacle detection is not working" / «تحذير، كشف العوائق لا يعمل», and later "working again" when it recovers. |
| Nothing prevented announcing an obstacle from an old frame (slow inference, stalled stream). | Frames carry a decode timestamp. Results older than `BASIRA_MAX_FRAME_AGE`, or slower than `BASIRA_INFERENCE_TIMEOUT_MS`, update the display but never speak. |
| The detector copied every frame from the streamer. | `get_latest(copy=False)`: the detector never draws on the frame, and the streamer replaces rather than mutates it. |

OpenCV threading: Ultralytics calls `cv2.setNumThreads(0)` on import, so OpenCV does not
compete with the inference thread pool. MiDaS depth has its own `BASIRA_DEPTH_THREADS`. On a
4-core Pi, keep `INFERENCE_THREADS + DEPTH_THREADS ≤ 4` when depth is enabled.

## 2. Configuration

All keys are environment variables, parsed in `src/basira/config.py` and validated at startup
(`Config.validate()`; an invalid value stops the app with a list of problems).

| Variable | Default | Meaning |
|---|---|---|
| `BASIRA_MODEL_PATH` | `models/yolo11n.pt` | `.pt`, `.onnx`, `*_ncnn_model/` directory or `.tflite`. Relative paths resolve against the CWD, then the repo root. |
| `BASIRA_MODEL_BACKEND` | `auto` | `auto` / `pytorch` / `onnx` / `ncnn` / `litert`. A mismatch with the file is an error, never silently ignored. |
| `BASIRA_INPUT_SIZE` | `224` (low latency) / `320` | Requested input size. Exported models are fixed-size and use their own (logged). |
| `BASIRA_INFERENCE_THREADS` | `0` | Intra-op threads; `0` = runtime default. |
| `BASIRA_INFERENCE_INTERVAL` | `YOLO_EVERY_N × 0.033` (0.132 s) | Minimum seconds between inferences; `0` = as fast as the model allows. The default caps detection at about 7.5 Hz. |
| `BASIRA_MODEL_WARMUP_RUNS` | `3` | Warmup inferences after load. |
| `BASIRA_ENABLE_MODEL_FALLBACK` | `true` | Try `BASIRA_FALLBACK_MODEL_PATH` if the primary model fails to load or keeps failing. |
| `BASIRA_FALLBACK_MODEL_PATH` | `models/yolo11n.pt` | Known-good model. |
| `BASIRA_MAX_INFERENCE_FAILURES` | `5` | Consecutive failures or timeouts before detection is marked unhealthy. |
| `BASIRA_INFERENCE_TIMEOUT_MS` | `1500` | Slower inferences count as failures and their results are not announced. |
| `BASIRA_MAX_FRAME_AGE` | `1.0` s | Frames older than this (since decode on the Pi) never trigger speech. |
| `BASIRA_PERFORMANCE_LOGGING` | `false` | Print the edge status block every `BASIRA_PERFORMANCE_LOG_INTERVAL` (10 s). |
| `BASIRA_THERMAL_SOFT_LIMIT` | `80` °C | Above this, or while the firmware reports throttling, the inference interval doubles (min 0.25 s). |
| `BASIRA_ALLOW_AUTOINSTALL` | unset | Set `true` to let Ultralytics pip-install missing runtimes (development only). |

The proposed `BASIRA_INFERENCE_IMAGE_SIZE` was not added because the existing
`BASIRA_INPUT_SIZE` already does that job.

Example (Pi, NCNN, 4 threads, status logging):

```bash
export BASIRA_MODEL_PATH=models/exported/yolo11n/yolo11n_224_ncnn_model
export BASIRA_INFERENCE_THREADS=4 BASIRA_PERFORMANCE_LOGGING=true
python -m basira
```

## 3. Raspberry Pi setup

```bash
# 64-bit Raspberry Pi OS (Bookworm or newer). Check: uname -m  -> aarch64
sudo apt install -y python3-venv cpufrequtils
python3 -m venv ~/basira-venv && . ~/basira-venv/bin/activate
pip install -r requirements-pi.txt -r requirements-dev.txt
python scripts/deploy/inspect_raspberry_pi.py          # model, RAM, governor, throttling, runtimes
```

Use the official power supply (Pi 5: 5 V / 5 A) and an active cooler. Under-voltage and
thermal throttling invalidate benchmark numbers, and the inspection script flags both.

## 4. Exporting models

`scripts/models/export_models.py` wraps the installed Ultralytics 8.4.84 API. Precision is set with
`quantize=`, which replaced the deprecated `half=` / `int8=` flags. Each artifact gets
`<artifact>.export.json`, and `models/exported/<model>/manifest.json` collects them all.
Each record holds the source path and SHA-256, format, precision, input size, class map,
Ultralytics version, export config, calibration dataset id, timestamp, status and size.
Binaries are gitignored and reproducible; the JSON records are committed.

```bash
python scripts/models/export_models.py --imgsz 224 320 416 --formats onnx ncnn     # anywhere, incl. the Pi
python scripts/models/export_models.py --model models/yolo26n.pt --imgsz 224 --formats onnx ncnn
```

| Format | Where it can be exported | Notes |
|---|---|---|
| ONNX FP32 | anywhere | runs with `onnxruntime` |
| NCNN | anywhere (needs `pnnx`) | Weights stored FP32. On ARMv8.2+ CPUs (Pi 5 Cortex-A76) ncnn may use FP16 storage/arithmetic internally by default. Validate quality on the Pi. |
| LiteRT FP32 / INT8 | **Linux x86-64 or macOS only** (Ultralytics asserts this) | not on Windows, not on the Pi |
| ONNX INT8 | anywhere | static QDQ quantization. **Rejected**, see §7. |

FP16 was not exported separately. ONNX Runtime's CPU provider gains nothing from FP16
weights, and LiteRT's 16-bit option is `w8a16` (INT8 weights + INT16 activations), not FP16.
Neither would be honest to label "FP16".

### Exporting LiteRT from Windows via WSL

```bash
# inside WSL Ubuntu (x86-64); python3-venv may be missing, so bootstrap pip:
python3 -m venv --without-pip ~/basira-export-venv
curl -sSL https://bootstrap.pypa.io/get-pip.py | ~/basira-export-venv/bin/python
~/basira-export-venv/bin/pip install --index-url https://download.pytorch.org/whl/cpu torch torchvision
~/basira-export-venv/bin/pip install "ultralytics==8.4.84" "litert-torch>=0.9.0" \
    "ai-edge-litert>=2.1.4" "ai-edge-quantizer>=0.6.0" opencv-python-headless
cd /mnt/c/.../graduationProject
~/basira-export-venv/bin/python scripts/models/export_models.py --imgsz 224 320 \
    --formats litert_fp32 litert_int8 --calib-dir datasets/basira/calib/images --calib-id <dataset_id>
```

### INT8 calibration data

```bash
# Walk the scenes while capturing: indoor rooms, corridors, outdoor walkways, furniture,
# people (with consent), dim and bright light, occlusion, close obstacles, varied angles.
python scripts/models/build_calibration_dataset.py --stream http://<esp32>:81/stream \
    --minutes 15 --every 0.5 --out datasets/basira --notes "scenes..., consent obtained"
```

The script removes near-duplicates (64-bit dHash) and splits frames into
`calib/` and `eval/` by contiguous time blocks, so almost-identical neighbouring frames
cannot leak between calibration and evaluation. It records a `dataset_id` to pass to
`--calib-id`. The export script squashes calibration frames to the model input, exactly as
`detector.py` does, so INT8 ranges are measured on the runtime input distribution. `datasets/`
is gitignored because frames can show identifiable people.

**Current state:** the repository's existing ESP32 frames (`prototypes/seesay`, 76 files)
reduce to **15 distinct frames**: mostly the same ceiling plus 6 outdoor walkway shots.
That is not a usable calibration set. The INT8 models exported so far used a **provisional**
set (12 of those frames + 64 COCO128 images, `calib_provisional_v1`) and must not be used to
choose a deployment model.

## 5. Benchmarks

```bash
# model-level: every (model, threads) pair in its own subprocess
python scripts/benchmarks/benchmark_models.py --models models/yolo11n.pt \
    models/exported/yolo11n/yolo11n_224.onnx models/exported/yolo11n/yolo11n_224_ncnn_model \
    --threads 1 2 4 --images datasets/basira/eval/images --warmup 20 --runs 200 --repeats 3 \
    --out benchmarks/results/<name>
# 30-minute sustained run (thermal / memory / FPS stability)
python scripts/benchmarks/benchmark_models.py --models <model> --threads 4 --soak-minutes 30 --out ...
# quality versus the PyTorch baseline
python scripts/benchmarks/validate_models.py --models <models...> --out benchmarks/results/<name>/quality
# full pipeline: stream -> detector -> alerts (real camera or synthetic stream)
python scripts/benchmarks/benchmark_stream.py --model <model> --threads 4 --url http://<esp32>:81/stream --minutes 30
# all of the above on the Pi:
bash scripts/deploy/run_pi_validation.sh
```

Methodology:

* All timings use monotonic clocks (`time.perf_counter`). Model load and warmup are reported
  separately (`init_ms` = construction + first cold inference; `warmup_ms`) and never mixed
  into warm statistics.
* **Frame latency** is what the detector pays per frame: BASIRA resize + Ultralytics
  preprocess + inference + NMS/postprocess. **Model FPS** covers the inference stage only.
  **Application FPS** and **end-to-end latency** (frame decoded → detections ready) come
  from `benchmark_stream.py`.
* Every runtime sees the same images, the same squash-to-input preprocessing, conf 0.25,
  max_det 100, batch 1.
* Each (model, threads) pair runs in a fresh process, so peak RSS (`ru_maxrss` on Linux)
  belongs to that run alone. CPU % is process CPU time ÷ wall time (100 % = one core).
* Temperature and `vcgencmd get_throttled` are sampled once per second on the Pi. Elsewhere
  they read `n/a` and are never estimated. Power draw is **not measured**: the Pi has no
  on-board power meter, and an inline USB-C meter would be needed.
* Each results folder includes `environment.json` (Pi model, RAM, OS, kernel, governor,
  clocks, library versions). Non-Pi results are labelled `NOT A RASPBERRY PI` in every file.

## 6. Results so far

See `docs/performance_report.md`.

## 7. Detection quality and safety

See `docs/performance_report.md`. ONNX INT8 was rejected: its mAP50 fell to about 0.15 in `quality_dev_x86`.

## 8. Runtime recommendation

See `docs/performance_report.md`.

## 9. Known limitations

* **No Raspberry Pi measurement exists yet.** FPS, latency, thermal, memory-growth and
  30-minute stability on hardware are pending.
* **Real BASIRA calibration/evaluation imagery does not exist yet.** INT8 is provisional, and
  baseline-consistency on BASIRA scenes rests on only 3 distinct frames. COCO ground truth
  is not field accuracy for a head-mounted camera.
* LiteRT export cannot run on Windows or on the Pi (Ultralytics restriction); use x86 Linux/WSL.
* The ESP32 frame timestamp is the decode time on the Pi, not the capture time. Wi-Fi and
  camera buffering latency before decode is not counted in `BASIRA_MAX_FRAME_AGE`.
* Python cannot interrupt a running inference. "Timeout" means a late result is discarded,
  not that the call is cancelled.
* Thermal back-off reads `/sys/class/thermal` and `vcgencmd`. Without them (non-Pi) it is
  inactive and reports `unknown`.
* Voice output uses cloud TTS (edge-tts/gTTS, unchanged in this phase). Detection runs fully
  offline, but uncached phrases need network access to be spoken. Pre-caching critical
  phrases or an offline TTS fallback belongs in a later phase.
* Distances remain approximations from the fixed `FOCAL_LENGTH` calibration. A different
  camera or lens (e.g. a Pi CSI wide-angle module) needs recalibration.
