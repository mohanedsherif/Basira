# Basira detection accuracy — NOT A RASPBERRY PI (Windows AMD64)

Dataset: datasets/coco/val_subset.txt. 2000 images: 1000 choose the confidence (hazard precision >= 0.85), the other 1000 are reported below. Match rule: same class, IoU >= 0.5.

Hazard classes: person, dog, cat, bicycle, car, motorcycle, bus, truck, train, chair, couch, dining table, bench, bed.

COCO photographs are not head-mounted footage. These are model-level results, not field accuracy.

## Model, input size and preprocessing (clean test images)

Near = objects covering at least 5% of the frame.

| Model | Runtime | Input | Preprocess | Conf | mAP50 (80 classes) | Hazard P | Hazard R | Near R | Hazard F1 | FN rate | FP / image |
|---|---|---|---|---|---|---|---|---|---|---|---|
| yolo11n_416_ncnn_model | ncnn | 416 | squash | 0.4 | 0.456 | 0.865 | 0.402 | 0.726 | 0.548 | 0.598 | 0.22 |

## Effect of the original 0.85 confidence default

| Model | Input | Conf | Hazard P | Hazard R | Near R | FN rate |
|---|---|---|---|---|---|---|
| yolo11n_416_ncnn_model | 416 | 0.85 | 0.998 | 0.124 | 0.352 | 0.876 |

## Image conditions: yolo11n_416_ncnn_model 416px, conf 0.4

| Condition | Hazard P | Hazard R | Near R | FN rate | FP / image | person R | car R | chair R |
|---|---|---|---|---|---|---|---|---|
| clean | 0.865 | 0.402 | 0.726 | 0.598 | 0.22 | 0.459 | 0.320 | 0.178 |
| low_light | 0.869 | 0.361 | 0.680 | 0.639 | 0.19 | 0.418 | 0.269 | 0.130 |
| overexposed | 0.854 | 0.358 | 0.671 | 0.642 | 0.21 | 0.416 | 0.252 | 0.171 |
| motion_blur | 0.823 | 0.262 | 0.601 | 0.738 | 0.19 | 0.320 | 0.152 | 0.068 |
| noise | 0.869 | 0.315 | 0.613 | 0.685 | 0.16 | 0.379 | 0.230 | 0.092 |
| jpeg | 0.863 | 0.302 | 0.577 | 0.698 | 0.17 | 0.358 | 0.233 | 0.072 |
| distant | 0.870 | 0.284 | 0.721 | 0.716 | 0.15 | 0.342 | 0.175 | 0.062 |
| occluded | 0.470 | 0.126 | 0.277 | 0.874 | 0.49 | 0.145 | 0.081 | 0.041 |

## Per class: yolo11n_416_ncnn_model 416px, clean, conf 0.4

| Class | Objects | Precision | Recall | Near R | F1 | FN rate | AP50 |
|---|---|---|---|---|---|---|---|
| person | 2184 | 0.902 | 0.459 | 0.866 | 0.609 | 0.541 | 0.632 |
| dog | 49 | 0.750 | 0.490 | 0.528 | 0.593 | 0.510 | 0.559 |
| cat | 23 | 1.000 | 0.696 | 0.833 | 0.821 | 0.304 | 0.771 |
| bicycle | 48 | 0.667 | 0.250 | 0.818 | 0.364 | 0.750 | 0.314 |
| car | 309 | 0.832 | 0.320 | 0.824 | 0.463 | 0.680 | 0.477 |
| motorcycle | 112 | 0.824 | 0.250 | 0.571 | 0.384 | 0.750 | 0.443 |
| bus | 53 | 0.786 | 0.623 | 0.743 | 0.695 | 0.377 | 0.704 |
| truck | 72 | 0.692 | 0.250 | 0.440 | 0.367 | 0.750 | 0.336 |
| train | 36 | 0.880 | 0.611 | 0.688 | 0.721 | 0.389 | 0.695 |
| chair | 292 | 0.712 | 0.178 | 0.424 | 0.285 | 0.822 | 0.299 |
| couch | 53 | 0.818 | 0.340 | 0.439 | 0.480 | 0.660 | 0.476 |
| dining table | 122 | 0.698 | 0.303 | 0.462 | 0.423 | 0.697 | 0.431 |
| bench | 59 | 0.765 | 0.220 | 0.462 | 0.342 | 0.780 | 0.306 |
| bed | 37 | 0.769 | 0.270 | 0.278 | 0.400 | 0.730 | 0.496 |
| traffic light | 137 | 0.805 | 0.241 | 0.667 | 0.371 | 0.759 | 0.393 |
| stop sign | 7 | 1.000 | 0.857 | 1.000 | 0.923 | 0.143 | 0.857 |
| fire hydrant | 23 | 1.000 | 0.565 | 0.800 | 0.722 | 0.435 | 0.565 |
| parking meter | 15 | 1.000 | 0.133 | 0.500 | 0.235 | 0.867 | 0.269 |
| potted plant | 87 | 0.895 | 0.195 | 0.208 | 0.321 | 0.805 | 0.396 |
| backpack | 66 | 0.600 | 0.045 | 0.000 | 0.085 | 0.955 | 0.105 |
| suitcase | 51 | 0.917 | 0.216 | 0.538 | 0.349 | 0.784 | 0.342 |
| handbag | 74 | 1.000 | 0.041 | 0.125 | 0.078 | 0.959 | 0.143 |
| umbrella | 52 | 0.826 | 0.365 | 0.636 | 0.507 | 0.635 | 0.568 |
| bottle | 230 | 0.763 | 0.196 | 0.500 | 0.311 | 0.804 | 0.306 |
| cup | 139 | 0.697 | 0.165 | 0.857 | 0.267 | 0.835 | 0.266 |
| cell phone | 48 | 0.824 | 0.292 | 0.727 | 0.431 | 0.708 | 0.425 |
| laptop | 47 | 0.833 | 0.532 | 0.647 | 0.649 | 0.468 | 0.593 |
| book | 150 | 0.500 | 0.020 | 0.118 | 0.038 | 0.980 | 0.184 |
