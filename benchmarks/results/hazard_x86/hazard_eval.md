# Hazard specialist — held-out evaluation (2026-12-03 15:33)

Measured on: PC (AMD64 Family 25 Model 117 Stepping 2, AuthenticAMD, cuda); held-out ROD test split (grouped by source photo/video/session). NOT measured on the glasses.
Model: `hazard_yolo11n_416.pt` at 416 px; confidence 0.35 chosen on the validation split.

| Class | Test objects | Precision | Recall | AP50 | Missed | Recall, low light | Recall, blur | Status |
|---|---|---|---|---|---|---|---|---|
| stairs | 254 | 0.84 | 0.78 | 0.84 | 56 | 0.62 | 0.57 | experimental |
| pole | 92 | 0.55 | 0.39 | 0.38 | 56 | 0.23 | 0.12 | unreliable |
| manhole | 375 | 0.41 | 0.04 | 0.18 | 359 | 0.03 | 0.00 | unreliable |
| guard rail | 237 | 0.68 | 0.28 | 0.31 | 170 | 0.24 | 0.08 | unreliable |
| trash bin | 231 | 0.89 | 0.91 | 0.89 | 21 | 0.84 | 0.79 | experimental |
| traffic cone | 141 | 0.89 | 0.96 | 0.96 | 6 | 0.94 | 0.92 | experimental |
| traffic barrel | 84 | 1.00 | 0.77 | 0.88 | 19 | 0.76 | 0.81 | experimental |
| plant pot | 91 | 0.99 | 0.92 | 0.97 | 7 | 0.56 | 0.80 | experimental |
| electrical box | 77 | 0.95 | 0.92 | 0.92 | 6 | 0.91 | 0.86 | experimental |
| bicycle rack | 37 | 0.87 | 0.92 | 0.94 | 3 | 0.62 | 0.30 | experimental |
| tree | 310 | 0.83 | 0.81 | 0.82 | 59 | 0.53 | 0.34 | experimental |

| Condition | Precision | Recall | mAP50 |
|---|---|---|---|
| clean | 0.84 | 0.60 | 0.73 |
| low_light | 0.87 | 0.49 | 0.64 |
| motion_blur | 0.85 | 0.42 | 0.56 |
| distant | 0.87 | 0.59 | 0.73 |
| occluded | 0.42 | 0.24 | 0.38 |

COCO models on the same ROD test images (shared classes, recall at the deployed confidence):

| Model | Clean | Low light | Motion blur |
|---|---|---|---|
| yolo11n.pt@416 | 0.62 | 0.62 | 0.47 |
| yolo11s.pt@416 | 0.67 | 0.67 | 0.54 |

Classes marked unreliable:
- pole: validation precision 0.491 < 0.75; validation recall 0.429 < 0.5; test precision 0.554 < 0.75; test recall 0.391 < 0.5
- manhole: validation precision 0.542 < 0.75; validation recall 0.052 < 0.5; test precision 0.41 < 0.75; test recall 0.043 < 0.5
- guard rail: validation precision 0.617 < 0.75; validation recall 0.362 < 0.5; test precision 0.677 < 0.75; test recall 0.283 < 0.5
