# Basira detection accuracy — NOT A RASPBERRY PI (Windows AMD64)

Dataset: datasets/coco/val_subset.txt. 2000 images: 1000 choose the confidence (hazard precision >= 0.85), the other 1000 are reported below. Match rule: same class, IoU >= 0.5.

Hazard classes: person, dog, cat, bicycle, car, motorcycle, bus, truck, train, chair, couch, dining table, bench, bed.

COCO photographs are not head-mounted footage. These are model-level results, not field accuracy.

## Model, input size and preprocessing (clean test images)

Near = objects covering at least 5% of the frame.

| Model | Runtime | Input | Preprocess | Conf | mAP50 (80 classes) | Hazard P | Hazard R | Near R | Hazard F1 | FN rate | FP / image |
|---|---|---|---|---|---|---|---|---|---|---|---|
| yolo11n_224_ncnn_model | ncnn | 224 | squash | 0.4 | 0.303 | 0.892 | 0.277 | 0.639 | 0.423 | 0.723 | 0.12 |
| yolo11n_320_ncnn_model | ncnn | 320 | squash | 0.35 | 0.408 | 0.855 | 0.376 | 0.723 | 0.523 | 0.624 | 0.22 |

## Effect of the original 0.85 confidence default

| Model | Input | Conf | Hazard P | Hazard R | Near R | FN rate |
|---|---|---|---|---|---|---|
| yolo11n_224_ncnn_model | 224 | 0.85 | 1.000 | 0.064 | 0.193 | 0.936 |
| yolo11n_320_ncnn_model | 320 | 0.85 | 0.994 | 0.099 | 0.288 | 0.901 |
