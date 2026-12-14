# Basira detection accuracy — NOT A RASPBERRY PI (Windows AMD64)

Dataset: datasets/coco/val_subset.txt. 2000 images: 1000 choose the confidence (hazard precision >= 0.85), the other 1000 are reported below. Match rule: same class, IoU >= 0.5.

Hazard classes: person, dog, cat, bicycle, car, motorcycle, bus, truck, train, chair, couch, dining table, bench, bed.

COCO photographs are not head-mounted footage. These are model-level results, not field accuracy.

## Model, input size and preprocessing (clean test images)

Near = objects covering at least 5% of the frame.

| Model | Runtime | Input | Preprocess | Conf | mAP50 (80 classes) | Hazard P | Hazard R | Near R | Hazard F1 | FN rate | FP / image |
|---|---|---|---|---|---|---|---|---|---|---|---|
| yolo11n.pt | pytorch | 416 | squash | 0.4 | 0.456 | 0.865 | 0.402 | 0.727 | 0.549 | 0.598 | 0.22 |
