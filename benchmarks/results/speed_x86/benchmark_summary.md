# BASIRA benchmark — NOT A RASPBERRY PI (Windows AMD64)

**NOT RASPBERRY PI HARDWARE. These are development-machine numbers; do not quote them as Pi FPS.**

Images: ['datasets/coco/images/val2017'] · warmup 10 · runs 100 × 2 repeats · conf 0.25 · batch 1 · Python 3.13.7 · Windows-11-10.0.26300-SP0

Frame = BASIRA resize + Ultralytics preprocess + inference + postprocess (what the detector pays per frame). Model FPS = inference stage only. Consistency columns compare against PyTorch at the same input size (baseline agreement, not ground-truth accuracy).

| Model | Runtime | Input | Threads | Frame FPS | Model FPS | Median ms | P95 ms | P99 ms | Init ms | Peak RSS MB | CPU % | Size MB | Max °C | Recall vs PT | Priority recall | Mean IoU |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| yolo11n_224_ncnn_model | ncnn | 224 | 1 | 122.3 | 142.7 | 8.1 | 8.8 | 9.2 | 34 | 378 | 98 | 10.1 | n/a | n/a | n/a | n/a |
| yolo11n_224_ncnn_model | ncnn | 224 | 2 | 145.4 | 177.7 | 6.4 | 8.4 | 8.9 | 33 | 379 | 201 | 10.1 | n/a | n/a | n/a | n/a |
| yolo11n_224_ncnn_model | ncnn | 224 | 4 | 180.1 | 231.3 | 5.5 | 6.7 | 6.9 | 30 | 378 | 396 | 10.1 | n/a | n/a | n/a | n/a |
| yolo11n_320_ncnn_model | ncnn | 320 | 1 | 69.6 | 77.4 | 14.2 | 15.9 | 17.5 | 36 | 389 | 99 | 10.1 | n/a | n/a | n/a | n/a |
| yolo11n_320_ncnn_model | ncnn | 320 | 2 | 71.2 | 81.6 | 14.6 | 16.0 | 18.1 | 36 | 389 | 199 | 10.1 | n/a | n/a | n/a | n/a |
| yolo11n_320_ncnn_model | ncnn | 320 | 4 | 94.7 | 113.7 | 10.7 | 12.6 | 13.5 | 37 | 389 | 399 | 10.1 | n/a | n/a | n/a | n/a |
| yolo11n_416_ncnn_model | ncnn | 416 | 1 | 39.7 | 43.0 | 24.2 | 29.7 | 30.4 | 42 | 403 | 100 | 10.1 | n/a | n/a | n/a | n/a |
| yolo11n_416_ncnn_model | ncnn | 416 | 2 | 40.6 | 45.0 | 24.8 | 25.7 | 26.8 | 40 | 403 | 200 | 10.1 | n/a | n/a | n/a | n/a |
| yolo11n_416_ncnn_model | ncnn | 416 | 4 | 55.6 | 64.1 | 17.9 | 19.0 | 19.4 | 41 | 402 | 398 | 10.1 | n/a | n/a | n/a | n/a |
| yolo11n_416.onnx | onnx | 416 | 1 | 40.7 | 44.0 | 24.4 | 25.7 | 26.4 | 105 | 403 | 100 | 10.2 | n/a | n/a | n/a | n/a |
| yolo11n_416.onnx | onnx | 416 | 2 | 40.6 | 44.9 | 24.6 | 25.3 | 26.1 | 97 | 403 | 200 | 10.2 | n/a | n/a | n/a | n/a |
| yolo11n_416.onnx | onnx | 416 | 4 | 65.2 | 76.0 | 15.5 | 16.4 | 16.8 | 103 | 405 | 399 | 10.2 | n/a | n/a | n/a | n/a |
