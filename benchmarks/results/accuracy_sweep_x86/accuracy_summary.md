# Basira detection accuracy — NOT A RASPBERRY PI (Windows AMD64)

Dataset: datasets/coco/val_subset.txt. 2000 images: 1000 choose the confidence (hazard precision >= 0.7), the other 1000 are reported below. Match rule: same class, IoU >= 0.5.

Hazard classes: person, dog, cat, bicycle, car, motorcycle, bus, truck, train, chair, couch, dining table, bench, bed.

COCO photographs are not head-mounted footage. These are model-level results, not field accuracy.

## Model, input size and preprocessing (clean test images)

| Model | Runtime | Input | Preprocess | Conf | mAP50 (80 classes) | Hazard P | Hazard R | Hazard F1 | FN rate | FP / image |
|---|---|---|---|---|---|---|---|---|---|---|
| yolo11n.pt | pytorch | 224 | letterbox | 0.2 | 0.279 | 0.685 | 0.346 | 0.459 | 0.654 | 0.55 |
| yolo11n.pt | pytorch | 224 | squash | 0.25 | 0.303 | 0.760 | 0.341 | 0.470 | 0.659 | 0.37 |
| yolo11n.pt | pytorch | 320 | letterbox | 0.2 | 0.395 | 0.694 | 0.456 | 0.550 | 0.544 | 0.69 |
| yolo11n.pt | pytorch | 320 | squash | 0.2 | 0.408 | 0.707 | 0.457 | 0.555 | 0.543 | 0.65 |
| yolo11n.pt | pytorch | 416 | letterbox | 0.25 | 0.465 | 0.769 | 0.487 | 0.596 | 0.513 | 0.50 |
| yolo11n.pt | pytorch | 416 | squash | 0.2 | 0.456 | 0.710 | 0.516 | 0.598 | 0.484 | 0.73 |
| yolo11n.pt | pytorch | 640 | letterbox | 0.25 | 0.536 | 0.745 | 0.589 | 0.658 | 0.411 | 0.70 |
| yolo11n.pt | pytorch | 640 | squash | 0.25 | 0.509 | 0.745 | 0.564 | 0.642 | 0.436 | 0.67 |

## Effect of the original 0.85 confidence default

| Model | Input | Conf | Hazard P | Hazard R | FN rate |
|---|---|---|---|---|---|
| yolo11n.pt | 224 | 0.85 | 1.000 | 0.060 | 0.940 |
| yolo11n.pt | 224 | 0.85 | 1.000 | 0.064 | 0.936 |
| yolo11n.pt | 320 | 0.85 | 0.997 | 0.096 | 0.904 |
| yolo11n.pt | 320 | 0.85 | 0.994 | 0.099 | 0.901 |
| yolo11n.pt | 416 | 0.85 | 0.998 | 0.124 | 0.876 |
| yolo11n.pt | 416 | 0.85 | 0.998 | 0.124 | 0.876 |
| yolo11n.pt | 640 | 0.85 | 0.989 | 0.152 | 0.848 |
| yolo11n.pt | 640 | 0.85 | 0.996 | 0.132 | 0.868 |
