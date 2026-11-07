# BASIRA detection quality — NOT A RASPBERRY PI (Windows AMD64)

67 consistency images (C:\Users\Mohanad sherif\dev\graduationProject\datasets\basira_provisional\eval\images, C:\Users\Mohanad sherif\dev\graduationProject\datasets\coco128_split\eval.txt). Ground truth: C:\Users\Mohanad sherif\dev\graduationProject\datasets\coco128_split\coco128_eval.yaml.

* **mAP / P / R** — ground truth on labelled COCO images (not BASIRA imagery).
* **Recall vs PT** — share of PyTorch detections the runtime reproduces (same class, IoU ≥ 0.5). Baseline consistency, not accuracy.
* **Hazard missed** — spoken (object, direction) announcements at conf 0.85 that PyTorch would make but this runtime would not.

| Model | Runtime | Input | mAP50 | mAP50-95 | P | R | person AP50 | Recall vs PT @0.25 | Recall vs PT @0.85 | Mean IoU | Mean |Δconf| | Hazard missed | Hazard added | Danger missed |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| yolo11n.pt | pytorch | 224 | 0.383 | 0.292 | 0.542 | 0.323 | 0.495 | 1.000 | 1.000 | 1.000 | 0.000 | 0/16 | 0 | 0/7 |
| yolo11n_224.onnx | onnx | 224 | 0.393 | 0.297 | 0.554 | 0.380 | 0.514 | 1.000 | 1.000 | 1.000 | 0.000 | 0/16 | 0 | 0/7 |
| yolo11n_224_ncnn_model | ncnn | 224 | 0.393 | 0.297 | 0.554 | 0.380 | 0.514 | 1.000 | 1.000 | 1.000 | 0.000 | 0/16 | 0 | 0/7 |
| yolo11n_224_int8.onnx | onnx | 224 | 0.148 | 0.126 | 0.325 | 0.153 | 0.219 | 0.367 | 0.962 | 0.933 | 0.432 | 2/16 | 16 | 1/7 |
| yolo11n_320.onnx | onnx | 320 | 0.504 | 0.386 | 0.539 | 0.464 | 0.664 | 1.000 | 1.000 | 1.000 | 0.000 | 0/26 | 0 | 0/8 |
| yolo11n_320_ncnn_model | ncnn | 320 | 0.504 | 0.386 | 0.539 | 0.464 | 0.664 | 1.000 | 1.000 | 1.000 | 0.000 | 0/26 | 0 | 0/8 |
| yolo11n_320_int8.onnx | onnx | 320 | 0.156 | 0.131 | 0.325 | 0.157 | 0.168 | 0.224 | 0.829 | 0.930 | 0.701 | 5/26 | 8 | 2/8 |
| yolo11n_416.onnx | onnx | 416 | 0.608 | 0.463 | 0.609 | 0.557 | 0.721 | 1.000 | 1.000 | 1.000 | 0.000 | 0/32 | 0 | 0/9 |
| yolo11n_416_ncnn_model | ncnn | 416 | 0.608 | 0.463 | 0.609 | 0.557 | 0.721 | 1.000 | 1.000 | 1.000 | 0.000 | 0/32 | 0 | 0/9 |
