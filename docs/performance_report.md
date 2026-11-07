# Basira performance report

**Everything measured here is from a Windows PC. No Raspberry Pi measurement exists yet.** The Pi
column in each comparison is marked Pending. Do not quote any figure below as Pi performance.

Accuracy and speed are reported separately, as different questions. All results are reproducible
with the commands in section 8.

## 1. What was measured

| | Windows PC | Raspberry Pi 5 |
|---|---|---|
| CPU | AMD Ryzen 7 8700F | Pending |
| GPU | RTX 5060 8 GB, driver 610.88 | None |
| OS / Python | Windows 11 / 3.13.7 | Pending |
| PyTorch | 2.12.1+cu130, CUDA 13.0 working on the GPU (the accuracy runs used the earlier 2.12.1 CPU build) | 2.12.1 CPU, Pending |
| Ultralytics / NCNN | 8.4.84 / 1.0.20260526 | Pinned to the same versions |
| Camera | None; recorded and synthetic input | CSI, Pending |

## 2. Accuracy

Dataset: 2,000 images drawn at random, with a fixed seed, from COCO val2017, which the model was
not trained on. 1,000 images chose the confidence threshold; the other 1,000 produced these
numbers, so the threshold was not tuned on its own test data. A detection counts when the class
matches and IoU is at least 0.5.

**What this does not show.** These are photographs, not footage from a head-mounted camera in
motion. They show how the model behaves on held-out images, not how Basira performs on a street.
No claim of field accuracy can be made until real footage is labelled.

*Hazard* means person, dog, cat, bicycle, car, motorcycle, bus, truck, train, chair, couch, dining
table, bench or bed. *Near* means an object covering at least 5% of the frame. Near matters most to
someone walking; COCO also labels many tiny background objects that nobody needs announced.

### Harness check

At 640 px with letterbox preprocessing, the harness gives mAP50 0.536 for YOLO11n. That is close to
the roughly 0.55 usually published for this model on all 5,000 images, which suggests the
evaluation is sound.

### The old default

| Confidence | Input | Hazard precision | Hazard recall | Near recall |
|---|---|---|---|---|
| 0.85 (shipped) | 224 | 1.000 | 0.064 | 0.193 |
| 0.85 | 416 | 0.998 | 0.124 | 0.352 |
| **0.40 (now)** | **416** | **0.865** | **0.402** | **0.726** |

At the shipped settings Basira was almost always right, because it almost never spoke: about 80% of
near hazards went unannounced in any given frame.

### Model and input size

Clean test images. Each row used the threshold chosen for it, targeting hazard precision of at
least 0.85. The two NCNN and PyTorch rows at 416 px are identical, so the export loses nothing.

| Model | Runtime | Input | Conf | mAP50 | Hazard P | Hazard R | Near R | F1 | FP / image |
|---|---|---|---|---|---|---|---|---|---|
| YOLO11n | NCNN | 224 | 0.40 | 0.303 | 0.892 | 0.277 | 0.639 | 0.423 | 0.12 |
| YOLO11n | NCNN | 320 | 0.35 | 0.408 | 0.855 | 0.376 | 0.723 | 0.523 | 0.22 |
| **YOLO11n** | **NCNN** | **416** | **0.40** | **0.456** | **0.865** | **0.402** | **0.726** | **0.548** | **0.22** |
| YOLO11n | PyTorch | 416 | 0.40 | 0.456 | 0.865 | 0.402 | 0.726 | 0.548 | 0.22 |
| YOLO11n | PyTorch | 640 | 0.40 | 0.509 | 0.865 | 0.471 | 0.737 | 0.610 | 0.25 |
| YOLO26n | PyTorch | 320 | 0.35 | 0.409 | 0.867 | 0.349 | 0.697 | 0.498 | 0.18 |
| YOLO26n | PyTorch | 416 | 0.35 | 0.452 | 0.865 | 0.399 | 0.722 | 0.546 | 0.21 |
| YOLO26n | PyTorch | 640 | 0.35 | 0.500 | 0.852 | 0.469 | 0.739 | 0.605 | 0.28 |

Decisions:

- **YOLO11n, not YOLO26n.** No measurable accuracy gain.
- **416 px.** Going to 640 adds only 0.011 near recall for 2.4 times the pixels.
- **Keep INT8 off.** An earlier run on a contaminated set still showed mAP50 falling to about 0.15
  with static ONNX INT8. Nothing since gives a reason to revisit it. NCNN INT8 was not tested.

Preprocessing, YOLO11n on COCO's mostly 4:3 images, at each input's own threshold:

| Input | Letterbox mAP50 | Squash mAP50 | Letterbox F1 | Squash F1 |
|---|---|---|---|---|
| 224 | 0.279 | **0.303** | 0.459 | 0.470 |
| 320 | 0.395 | **0.408** | 0.550 | 0.555 |
| 416 | **0.465** | 0.456 | 0.596 | 0.598 |
| 640 | **0.536** | 0.509 | 0.658 | 0.642 |

I expected letterbox to win and changed the code to use it, then this measurement reversed that:
at the sizes that matter, the difference is within noise, so Basira keeps the original squash. **Not
tested:** 16:9 capture, where squashing distorts more. Re-measure if the camera runs at 16:9.

### Conditions

YOLO11n NCNN at 416 px, conf 0.40. These are synthetic changes applied to the same images, stand-ins
for what a walking camera sees, not recordings.

| Condition | Hazard P | Hazard R | Near R | FP / image | Person R | Car R | Chair R |
|---|---|---|---|---|---|---|---|
| Clean | 0.865 | 0.402 | 0.726 | 0.22 | 0.459 | 0.320 | 0.178 |
| Low light | 0.869 | 0.361 | 0.680 | 0.19 | 0.418 | 0.269 | 0.130 |
| Overexposed | 0.854 | 0.358 | 0.671 | 0.21 | 0.416 | 0.252 | 0.171 |
| Motion blur | 0.823 | 0.262 | 0.601 | 0.19 | 0.320 | 0.152 | 0.068 |
| Sensor noise | 0.869 | 0.315 | 0.613 | 0.16 | 0.379 | 0.230 | 0.092 |
| Heavy JPEG | 0.863 | 0.302 | 0.577 | 0.17 | 0.358 | 0.233 | 0.072 |
| Objects at twice the distance | 0.870 | 0.284 | 0.721 | 0.15 | 0.342 | 0.175 | 0.062 |
| 60% x 60% of each object hidden | 0.470 | 0.126 | 0.277 | 0.49 | 0.145 | 0.081 | 0.041 |

Occlusion is the worst case by far, and motion blur is what walking produces. The occlusion test is
harsh: it greys out most of every labelled object.

### Per class

YOLO11n NCNN, 416 px, conf 0.40, clean. Small sample sizes make rare classes noisy.

| Class | Objects | Precision | Recall | Near R | FN rate | AP50 |
|---|---|---|---|---|---|---|
| person | 2184 | 0.902 | 0.459 | 0.866 | 0.541 | 0.632 |
| dog | 49 | 0.750 | 0.490 | 0.528 | 0.510 | 0.559 |
| cat | 23 | 1.000 | 0.696 | 0.833 | 0.304 | 0.771 |
| bicycle | 48 | 0.667 | 0.250 | 0.818 | 0.750 | 0.314 |
| car | 309 | 0.832 | 0.320 | 0.824 | 0.680 | 0.477 |
| motorcycle | 112 | 0.824 | 0.250 | 0.571 | 0.750 | 0.443 |
| bus | 53 | 0.786 | 0.623 | 0.743 | 0.377 | 0.704 |
| truck | 72 | 0.692 | 0.250 | 0.440 | 0.750 | 0.336 |
| chair | 292 | 0.712 | 0.178 | 0.424 | 0.822 | 0.299 |
| dining table | 122 | 0.698 | 0.303 | 0.462 | 0.697 | 0.431 |
| bench | 59 | 0.765 | 0.220 | 0.462 | 0.780 | 0.306 |
| bottle | 230 | 0.763 | 0.196 | 0.500 | 0.804 | 0.306 |
| cup | 139 | 0.697 | 0.165 | 0.857 | 0.835 | 0.266 |
| cell phone | 48 | 0.824 | 0.292 | 0.727 | 0.708 | 0.425 |
| laptop | 47 | 0.833 | 0.532 | 0.647 | 0.468 | 0.593 |

The full table of 28 classes is in `benchmarks/results/accuracy_ncnn416_x86/accuracy_summary.md`.

**Cannot be detected at all:** doors, stairs, kerbs, potholes, walls, poles, glass, drop-offs. These
are not COCO classes, and the model has no way to report them.

## 3. Speed

**Windows x86 CPU, not a Raspberry Pi.** This only compares options with each other. A Pi 5 will be
several times slower.

Full frame cost (resize, preprocess, inference, postprocess), 100 images, 2 x 100 runs:

| Model | Input | Threads | Median ms | P95 ms | Frame FPS | Peak RSS MB | Pi 5 |
|---|---|---|---|---|---|---|---|
| NCNN | 224 | 4 | 5.5 | 6.7 | 180 | 378 | Pending |
| NCNN | 320 | 1 | 14.2 | 15.9 | 70 | 389 | Pending |
| NCNN | 320 | 4 | 10.7 | 12.6 | 95 | 389 | Pending |
| NCNN | 416 | 1 | 24.2 | 29.7 | 40 | 403 | Pending |
| NCNN | 416 | 4 | 17.9 | 19.0 | 56 | 402 | Pending |
| ONNX Runtime | 416 | 4 | 15.5 | 16.4 | 65 | 405 | Pending |

PyTorch on this PC, through `ModelManager`, 200 runs. The Pi has no CUDA, so this only speeds up
development and evaluation. Accuracy on CUDA at 416 px was identical to CPU (P 0.865, R 0.402, mAP50 0.456).

| Device | 320 px median / P95 | 416 px median / P95 | 640 px median / P95 |
|---|---|---|---|
| CPU | 17.2 / 19.9 ms | 24.0 / 27.1 ms | 38.0 / 42.4 ms |
| RTX 5060 (CUDA 13.0) | 9.9 / 12.9 ms | 9.1 / 10.5 ms | 10.7 / 13.4 ms |

GPU time barely changes with input size: at this model size it is dominated by per-call overhead.

### End to end

Full pipeline, NCNN 416 px, 3 threads, 2 minutes, fake MJPEG camera at 15 FPS dropping the connection
every 300 frames, speech recorded rather than played.

| Measure | Windows | Pi 5 + CSI |
|---|---|---|
| Inference rate (paced by `BASIRA_INFERENCE_INTERVAL`) | 7.3 FPS | Pending |
| Capture rate | 14.7 FPS | Pending |
| Inference median / P95 | 19.1 / 22.4 ms | Pending |
| Frame to detections, median / P95 | 66 / 76 ms | Pending |
| Reconnects survived | 5 of 5 | Pending |
| Failures / stale results | 0 / 0 | Pending |
| Memory | 460 MB | Pending |
| Startup | 0.46 s | Pending |
| Temperature, throttling | Not available | Pending |

Half the frames being dropped is by design: the detector takes the newest frame instead of queueing.

### Speech

Time from `say()` until audio starts, with audio going to a null device. Median of 30.

| Case | English | Arabic | Pi 5 |
|---|---|---|---|
| Cached phrase | 1.6 ms | 1.6 ms | Pending |
| Uncached, Piper warm | 95 ms | 155 ms | Pending |
| Uncached, Piper cold (first sentence) | 2.7 s | 4.1 s | Pending |

Cold start explains why voices are preloaded at startup and fixed phrases are rendered at setup.
Real playback through the sound card was confirmed in both languages.

**Camera-to-announcement latency has not been measured on real hardware.** Summing the pieces on this
PC gives roughly 70 ms before audio starts for a cached phrase, plus inference pacing of up to 130 ms.
That is arithmetic, not a measurement.

### Depth

200 images, 2 threads. Windows x86.

| Measure | Result | Pi 5 |
|---|---|---|
| TFLite median | 68 ms | Pending |
| ONNX through OpenCV median | 151 ms | Pending |
| ONNX and TFLite agreement | 1.00 | Pending |
| Map correlation: darker / brighter / noise | 0.98 / 0.98 / 0.96 | Pending |
| Obstacle decision unchanged: darker / brighter / noise | 91% / 90% / 92% | Pending |
| Obstacle flagged on general photos | 61% | Pending |

The depth model is steady, but the obstacle rule on top of it is not validated. It flagged most
ordinary photographs, though they were not taken from a downward-tilted head. There are no labels,
so this says nothing about depth accuracy. Depth stays off by default.

### OCR

Six rendered signs, three English and three Arabic, on the CPU. Windows x86.

| Measure | Result | Pi 5 |
|---|---|---|
| Characters wrong: clean or rotated 5 degrees (36 reads) | 0% | Pending |
| Characters wrong: degraded, Arabic (6 reads) | 2.8% mean; one sign had one wrong letter | Pending |
| Characters wrong: degraded, English (6 reads) | 0% | Pending |
| Time per sign, 900 x 220 px | About 0.5 s | Pending |
| Model load | 3.9 s | Pending |
| Memory added | About 1.3 GB, with the CUDA build of PyTorch installed | Pending |

These are clean computer-rendered words, and the degraded ones are a simulation, so this shows the
pipeline works, in both languages, not how it reads a real sign. `_prepare` (contrast and deskew) made
no difference on this set. Its angle logic looks written for an older OpenCV convention and did no
harm here, so I left it alone.

## 4. Windows versus Raspberry Pi

| Measure | Windows | Pi 5 |
|---|---|---|
| Model and preprocessing | YOLO11n NCNN 416, squash | Same files, Pending |
| Accuracy on the same 2,000 images | Section 2 | Pending |
| Detection differences between runtimes | PyTorch and NCNN identical on x86 | Pending. NCNN may use FP16 on the Pi 5 CPU, so small differences are expected and should be measured |
| False positives and negatives | Section 2 | Pending |
| Inference latency | 17.9 ms, 4 threads | Pending |
| Camera to announcement | Not measured on hardware | Pending |
| Sustained FPS | 7.3, paced | Pending |
| Peak RAM | 460 MB | Pending |
| CPU | Not comparable | Pending |
| Temperature, throttling | Not available | Pending |
| Startup | 0.46 s, model only | Pending |
| Stability | 2 minutes, 5 forced reconnects, 0 failures | Pending; 30 minutes or more needed |

`scripts/deploy/run_pi_validation.sh` produces all of the Pending values.

## 5. Sizing the Pi: what is known

Only memory is measured: detection used about 460 MB. Everything else in the Pi plan is a starting
point. `BASIRA_INFERENCE_THREADS=3` leaves a core for capture and speech. Inference is paced to about
7.5 per second, far below what x86 can do, because of the Pi's thermal limits. If the Pi cannot hold
416 px, the app falls back to 320 px at almost no loss in near recall (0.723 against 0.726).

The AI HAT+ 2 has not been tested or integrated, and nothing here depends on it.

## 6. Known limits of these results

- Photographs, not head-mounted video
- Synthetic image conditions
- A 2,000-image subset, not all of val2017
- 2-of-3 frame confirmation is unmeasured: it should cut false alarms and add about 130 ms to weak detections, but no footage exists to confirm either
- Per-frame recall understates what repeated frames may catch, and overstates what a moving user gets from one glance

## 7. Older results

`benchmarks/results/quality_dev_x86/` scored mAP on COCO128, which comes from train2017, the data
these weights were trained on. Its absolute figures are too high. Its INT8 comparison is still useful
as a relative result.

## 8. Reproduce

```powershell
python scripts/evaluation/fetch_coco_val.py --count 2000
python scripts/evaluation/evaluate_accuracy.py --models models/exported/yolo11n/yolo11n_416_ncnn_model --imgsz 416 --preprocess squash --out benchmarks/results/accuracy_ncnn416_x86
python scripts/evaluation/evaluate_accuracy.py --models models/yolo11n.pt models/yolo26n.pt --imgsz 320 416 640 --preprocess squash --conditions clean --device cpu --out benchmarks/results/accuracy_models_x86
python scripts/evaluation/evaluate_accuracy.py --models models/yolo11n.pt --imgsz 224 320 416 640 --preprocess letterbox squash --conditions clean --min-precision 0.70 --device cpu --out benchmarks/results/accuracy_sweep_x86
python scripts/benchmarks/benchmark_models.py --models <models> --threads 1 2 4 --images datasets/coco/images/val2017 --max-images 100 --out benchmarks/results/speed_x86
python scripts/benchmarks/benchmark_stream.py --model models/exported/yolo11n/yolo11n_416_ncnn_model --threads 3 --images datasets/coco/images/val2017 --fps 15 --drop-every 300 --minutes 2 --out benchmarks/results/stream_x86
python scripts/benchmarks/benchmark_voice.py --out benchmarks/results/voice_x86
python scripts/evaluation/evaluate_depth.py --limit 200 --out benchmarks/results/depth_x86
python scripts/benchmarks/benchmark_gpu.py --out benchmarks/results/speed_gpu_x86
powershell -ExecutionPolicy Bypass -File scripts/evaluation/make_ocr_samples.ps1
python scripts/evaluation/evaluate_ocr.py --out benchmarks/results/ocr_x86
```
