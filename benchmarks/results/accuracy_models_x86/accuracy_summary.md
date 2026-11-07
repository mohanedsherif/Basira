# Basira detection accuracy — NOT A RASPBERRY PI (Windows AMD64)

Dataset: datasets/coco/val_subset.txt. 2000 images: 1000 choose the confidence (hazard precision >= 0.85), the other 1000 are reported below. Match rule: same class, IoU >= 0.5.

Hazard classes: person, dog, cat, bicycle, car, motorcycle, bus, truck, train, chair, couch, dining table, bench, bed.

COCO photographs are not head-mounted footage. These are model-level results, not field accuracy.

## Model, input size and preprocessing (clean test images)

Near = objects covering at least 5% of the frame.

| Model | Runtime | Input | Preprocess | Conf | mAP50 (80 classes) | Hazard P | Hazard R | Near R | Hazard F1 | FN rate | FP / image |
|---|---|---|---|---|---|---|---|---|---|---|---|
| yolo11n.pt | pytorch | 320 | squash | 0.35 | 0.408 | 0.855 | 0.376 | 0.723 | 0.523 | 0.624 | 0.22 |
| yolo11n.pt | pytorch | 416 | squash | 0.4 | 0.456 | 0.865 | 0.402 | 0.726 | 0.548 | 0.598 | 0.22 |
| yolo11n.pt | pytorch | 640 | squash | 0.4 | 0.509 | 0.865 | 0.471 | 0.737 | 0.610 | 0.529 | 0.25 |
| yolo26n.pt | pytorch | 320 | squash | 0.35 | 0.409 | 0.867 | 0.349 | 0.697 | 0.498 | 0.651 | 0.18 |
| yolo26n.pt | pytorch | 416 | squash | 0.35 | 0.452 | 0.865 | 0.399 | 0.722 | 0.546 | 0.601 | 0.21 |
| yolo26n.pt | pytorch | 640 | squash | 0.35 | 0.500 | 0.852 | 0.469 | 0.739 | 0.605 | 0.531 | 0.28 |

## Effect of the original 0.85 confidence default

| Model | Input | Conf | Hazard P | Hazard R | Near R | FN rate |
|---|---|---|---|---|---|---|
| yolo11n.pt | 320 | 0.85 | 0.994 | 0.099 | 0.288 | 0.901 |
| yolo11n.pt | 416 | 0.85 | 0.998 | 0.124 | 0.352 | 0.876 |
| yolo11n.pt | 640 | 0.85 | 0.996 | 0.132 | 0.332 | 0.868 |
| yolo26n.pt | 320 | 0.85 | 0.995 | 0.126 | 0.353 | 0.874 |
| yolo26n.pt | 416 | 0.85 | 0.998 | 0.142 | 0.384 | 0.858 |
| yolo26n.pt | 640 | 0.85 | 0.996 | 0.162 | 0.402 | 0.838 |
