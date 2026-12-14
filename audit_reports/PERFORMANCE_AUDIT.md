# BASIRA — Performance Audit

Audit date: 2026-11-21 · Commit `c2db1a4`

> **Every number in §1 was measured on a Windows desktop (AMD Ryzen, 16 logical CPUs, 31.6 GB RAM, ncnn 1.0.20260526, Ultralytics 8.4.84). None is a Raspberry Pi measurement.** A Pi 5 Cortex-A76 at 2.4 GHz is expected to be several times slower. The Pi figure has not been measured. **No benchmark has been run on the Raspberry Pi.**

## 1. Measured in this audit (desktop only)

### 1.1 Model inference: `scripts/benchmarks/benchmark_models.py`

2,000 COCO val2017 images available, 100 used, 20 warm-up runs, 200 runs × 2 repeats, conf 0.25, each configuration in its own subprocess. "Frame" = BASIRA's resize + Ultralytics pre-processing + inference + post-processing.

| Model | Threads | Frame FPS | Model-only FPS | Median ms | p95 ms | p99 ms | Load ms | Peak RSS MB | CPU % |
|---|---|---|---|---|---|---|---|---|---|
| yolo11n NCNN 416 (production) | 3 | 62.6 | 70.8 | **15.5** | 18.4 | 21.0 | 61 | 727 | 299 |
| yolo11n NCNN 416 | 4 | 70.6 | 81.3 | 13.4 | 17.4 | 18.4 | 59 | 726 | 398 |
| yolo11n NCNN 320 (fallback) | 3 | 102.3 | 120.3 | 9.3 | 12.1 | 13.6 | 55 | 713 | 297 |
| yolo11n NCNN 320 | 4 | 118.6 | 143.8 | 7.9 | 10.4 | 11.0 | 53 | 713 | 400 |

Label: **DESKTOP MEASUREMENT. The 15.5 ms median is not Raspberry Pi performance.** Peak RSS includes the Windows CUDA build of torch, which the Pi does not use.

### 1.2 End-to-end pipeline: `scripts/benchmarks/benchmark_stream.py`, 1 minute

Fake MJPEG camera at 30 FPS serving COCO images, with a connection drop forced every 600 frames. Real `DetectorThread`, alert logic and cooldowns; speech recorded rather than played.

| Metric | Value (desktop) |
|---|---|
| Startup (model load + warm-up) | 0.48 s |
| Capture FPS seen by the detector | 28.5 |
| Inference rate | **7.1 per second**: capped by `INFERENCE_INTERVAL` = 0.132 s (`config.py:105, 120`), not by the CPU |
| Inference latency median / p95 | 16.1 / 17.2 ms |
| Frame decoded → detections ready, median / p95 | 40 / 42 ms |
| Frames processed / "dropped" | 429 / 1,275 (the drops are frames skipped by design, see BUG-027) |
| Stale results / failures | 0 / 0 |
| Reconnects survived | 2 |
| Process RSS at the end | 787 MB |
| Alerts in 1 min | 114 (43 danger, 27 high, 44 medium). Still images change every frame, so this says nothing about real-world alert frequency |

### 1.3 Not measured (labelled honestly)

| Metric | Status | Why |
|---|---|---|
| Camera capture FPS on IMX708 | **NOT TESTED** | needs the Pi and the camera |
| YOLO FPS / latency distribution on the Pi | **NOT TESTED** | Basira not installed on the Pi |
| End-to-end alert latency (frame → audio onset) | **NOT TESTED** anywhere | no speaker on the Pi (ENV-04); audio onset not measured on desktop either |
| CPU % and peak RAM on the Pi | **NOT TESTED** | — |
| CPU temperature under load | **NOT TESTED**. Idle reading from inspection: 46 °C, fan 0 rpm, `throttled=0x0`, 5.15 V | `pi_inspection.txt` |
| Frame-drop rate (real losses) | **NOT TESTED** | metric conflates skips with losses (BUG-027) |
| Pi startup time | **NOT TESTED** | — |
| Long-duration stability | **NOT TESTED** on the Pi; desktop test `test_memory_stays_flat_over_many_frames` passes | — |

## 2. Pipeline architecture (from code)

```
Picamera2 thread (sources.py:225-300) ──publish──► FrameBuffer (size 1, frames.py)
                                                        │ get_latest(copy=False)
Detector thread (detector.py:412-450) ◄─────────────────┘
   every ≥0.132 s: resize to 416² (squash) → ModelManager.predict (NCNN, 3 threads)
   → temporal confirm → rank → danger zone → voice.say()
Voice thread (voice.py:379-394): PriorityQueue → cached WAV or synthesis → pygame
Face / currency / depth pools: 1 worker each, off by default in core
API: ThreadingHTTPServer, one thread per request · SOS worker thread · GPIO callbacks
```

Strengths:
- A size-one frame slot means no queue builds up behind the camera.
- Picamera2 runs with `queue=False` (`sources.py:259`).
- Stale frames (>1 s) never speak (`detector.py:472-476`).
- Inference timeout is reported as stale (`model_manager.py:546-554`).
- torch is pinned to one thread for exported formats, which avoids oversubscription (`model_manager.py:450-461`).
- NCNN is reloaded with the configured thread count (`model_manager.py:479-489`).
- Model load and warm-up happen once at start.
- Heavy optional work runs on single-worker pools.

## 3. Bottlenecks and risks

| # | Finding | Evidence | Expected effect on Pi | Severity |
|---|---|---|---|---|
| R1 | Inference cadence is fixed at 7.6 Hz (`YOLO_EVERY_N=4 × 0.033`), whatever the hardware can do | `config.py:105, 120`; desktop 7.1/s | Combined with 2-of-3 confirmation, a new hazard below 0.70 confidence waits about 130-260 ms before it is even eligible to be spoken | P2 (latency) |
| R2 | Speech synthesis on the single voice thread blocks danger alerts | BUG-011 | Delay equal to the synthesis time of the current item (Piper on Pi: unmeasured, likely hundreds of ms per sentence) | P1 |
| R3 | After a language switch, Arabic phrases are synthesised every time | BUG-010 | Every Arabic alert pays synthesis latency | P2 |
| R4 | `vcgencmd` subprocess on the detector thread about every 2 s | BUG-019 | Periodic jitter spike on the detector thread | P3 |
| R5 | CPU oversubscription on 4 cores: NCNN 3 threads + OpenCV's default pool (resize and colour conversion use all cores; `cv2.setNumThreads` is never called on the main path) + Piper/onnxruntime default pool during synthesis + Picamera2 thread + Python threads | `model_manager.py:466-489`; `tts.py:49-53` (no thread setting for Piper) | Inference latency spikes while speaking. Measure on the Pi | P2 |
| R6 | 640×480 (4:3) capture from a 16:9 sensor | `config.py:61-62`; IMX708 modes 1536×864 / 2304×1296 (`pi_inspection.txt`) | libcamera crops the sides: less peripheral field of view for side obstacles. Not a CPU issue | P2 (coverage) |
| R7 | OCR high-resolution still (2304×1296) switches camera mode while holding `_device_lock` | `sources.py:284-291` | Live frames stop during the switch (≈ hundreds of ms), and the stall detector may fire if it exceeds 3 s. Unmeasured | P3 |
| R8 | Fallback-on-slowness switches 416 → 320 NCNN once, then announces "detection not working" while detection still runs | `detector.py:178-190`, `model_manager.py:334-352` | Correct direction (fallback is faster), but users hear "not working" during thermal slowdowns | P3 |
| R9 | Detector polls with `sleep(0.01)` | `detector.py:435-445` | ~100 wake-ups/s, small CPU cost | P3 |
| R10 | Memory: all buffers bounded (deques with maxlen, 1-slot frame buffer, cache capped at 600 files) | code review | No leak found in code; desktop memory test flat | — |
| R11 | Disk writes in the real-time path: none in the detector; voice writes a WAV to the SD card only on a cache miss; SQLite `synchronous=FULL` only on SOS | `sos.py:133` | Negligible | — |
| R12 | Resource release: camera `stop()`/`close()` in `finally` (`sources.py:293-300`); `os._exit` if the detector is stuck in native code (`app.py:115-122`) | code review | OK | — |

## 4. Optimisation opportunities (do not apply until measured on the Pi)

1. Set the inference interval from measured Pi latency (for example, run as fast as the model allows up to 10-12 Hz) instead of a fixed 0.132 s.
2. Let a single high-confidence frame through for `danger` classes in the central third. Today that only happens at ≥0.70.
3. Move synthesis to its own worker and prewarm every danger phrase for **every** language.
4. Call `cv2.setNumThreads(1)` on the detector path. Give Piper/onnxruntime 1 thread.
5. Capture at 16:9 (for example 768×432 or 1024×576) and re-check squash vs letterbox accuracy at that aspect ratio.
6. Sample thermal state on a background thread.
7. Investigate AI HAT+ (Hailo) only after the CPU baseline exists. There is no code for it.

## 5. Raspberry Pi performance-validation plan

Preconditions:
- Core installed (`setup_pi.sh --edition core --keep-system-torch`) and `verify_pi.sh` passing.
- A **real speaker connected** (USB or Bluetooth) and confirmed with `wpctl status` showing a non-dummy default sink.
- Official 5 V/5 A supply and the active cooler fitted.
- Service stopped during benchmarks.

| Step | Command / method | Records | Pass criterion (proposed) | Duration |
|---|---|---|---|---|
| V1 Environment | `inspect_raspberry_pi.py --out …/environment.json`; set governor `performance` for benchmarks only, then restore | model, OS, governor, temp, throttled | `throttled=0x0`, ≥5.0 V | 2 min |
| V2 Model sweep | `benchmark_models.py --models 224/320/416 NCNN --threads 2 3 4 --warmup 20 --runs 200 --repeats 3 --cooldown 20` | median, p95, p99, model FPS, peak RSS, max °C | 416 px, 3 threads: p95 ≤ 120 ms; else choose 320 | 25 min |
| V3 Accuracy parity | `evaluate_accuracy.py --models 416_ncnn --imgsz 416 --preprocess squash --list val_subset.txt` (needs `deploy_pi.sh --with-eval-data`) | recall/precision vs the Windows run | within 1 pt of Windows on the same images | 15 min |
| V4 Camera capture | `camera_check.py --seconds 30` at 640×480 and at 16:9 | capture FPS, channel order (red object), blank check | ≥25 FPS; red appears red | 5 min |
| V5 Live pipeline | `benchmark_stream.py --camera --model 416_ncnn --threads 3 --minutes 10` | inference FPS, e2e median/p95, stale, failures, RSS, CPU % | 0 failures; stale < 1%; e2e p95 ≤ 250 ms | 10 min |
| V6 Audio latency | Script: `voice.say()` timestamp → pygame `play()` start, 50 cached danger phrases + 10 uncached; also a phone slow-motion video of the LED/scene + speaker for true acoustic onset | `start_latency_ms`, acoustic onset | cached p95 ≤ 150 ms; record uncached honestly | 20 min |
| V7 Alert end to end | Person walks toward the camera from 6 m; video records the scene and the audio; 20 trials, plus 20 empty-path trials | time from entering frame → first word; false alerts per minute | report the distribution; ≤1 false danger alert per 10 min in an empty corridor | 45 min |
| V8 Soak | `benchmark_stream.py --camera --minutes 60`, then `systemctl start basira` overnight with `PERFORMANCE_LOGGING=true` | temperature curve, throttling, RSS slope, restarts (`systemctl show -p NRestarts`) | no throttling; RSS growth < 5% per hour; 0 restarts | 1 h + overnight |
| V9 Failure injection | unplug/replug the CSI ribbon *with power off only*, then use `kill -STOP` on the process (watchdog), unplug the speaker, cut Wi-Fi during a dry-run SOS | spoken warnings, recovery time, systemd behaviour | warning ≤ 4 s; recovery without manual restart | 30 min |
| V10 Startup | `systemd-analyze` plus a journal timestamp from `Started` to the "ready" phrase | cold boot to first alert possible | record | 10 min |

Reporting rule: store raw outputs under `~/basira/data/validation/<pi>_<date>/` and copy them to `benchmarks/results/pi5_*`. Every table must state "Raspberry Pi 5 8 GB, Trixie, ncnn x.y, 3 threads, governor, ambient temperature".

Do **not** run the CSI ribbon test with power on: hot-plugging a CSI cable can damage the camera or the Pi.
