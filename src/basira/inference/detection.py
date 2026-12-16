"""
inference/detection.py — Runtime-independent detection result contract.

Every backend (PyTorch, ONNX Runtime, NCNN, LiteRT) is normalised into a list of
``Detection`` objects whose boxes are in pixel coordinates of the image that was
passed to ``ModelManager.predict``. Callers that resized the camera frame before
inference use ``scale_box`` to map boxes back onto the original frame.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Detection:
    class_id: int
    label: str
    confidence: float
    bbox_xyxy: tuple[float, float, float, float]
    track_id: int | None = None

    @property
    def width(self) -> float:
        return self.bbox_xyxy[2] - self.bbox_xyxy[0]

    @property
    def height(self) -> float:
        return self.bbox_xyxy[3] - self.bbox_xyxy[1]

    @property
    def x_center(self) -> float:
        return (self.bbox_xyxy[0] + self.bbox_xyxy[2]) / 2


@dataclass
class InferenceResult:
    """Detections for one image plus the per-stage timings reported by the runtime (ms)."""

    detections: list[Detection]
    image_shape: tuple[int, int]            # (height, width) of the image passed to predict
    preprocess_ms: float = 0.0
    inference_ms: float = 0.0
    postprocess_ms: float = 0.0
    total_ms: float = 0.0                   # wall clock around the whole predict call
    extra: dict = field(default_factory=dict)


def clip_box(box, width, height):
    x1, y1, x2, y2 = box
    return (
        min(max(float(x1), 0.0), float(width)),
        min(max(float(y1), 0.0), float(height)),
        min(max(float(x2), 0.0), float(width)),
        min(max(float(y2), 0.0), float(height)),
    )


def scale_box(box, from_size, to_size):
    """Scale an xyxy box from ``from_size`` (w, h) to ``to_size`` (w, h) without letterboxing.

    BASIRA squashes the camera frame to a square before inference (see detector.py), so the
    inverse mapping is an independent x/y scale.
    """
    fw, fh = from_size
    tw, th = to_size
    sx, sy = tw / fw, th / fh
    x1, y1, x2, y2 = box
    return (x1 * sx, y1 * sy, x2 * sx, y2 * sy)


def box_iou(a, b) -> float:
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    area_a = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
    area_b = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


def runtime_predict(models, frame, **predict_kwargs):
    """Detect exactly as the running detector does: the frame is SQUASHED to the model's square
    input (no letterbox), and the boxes are scaled back to frame pixels. Returns (result, boxes
    in frame pixels). The calibration tool uses this too, so a calibration measures the same box
    tightness the runtime sees (audit: the tool letterboxed the full frame)."""
    import cv2
    from dataclasses import replace
    h, w = frame.shape[:2]
    sz = models.input_size
    result = models.predict(cv2.resize(frame, (sz, sz)), **predict_kwargs)
    return result, [replace(d, bbox_xyxy=scale_box(d.bbox_xyxy, (sz, sz), (w, h))) for d in result.detections]


def model_identity(models):
    """'name|format|input' of the loaded model, '' if unknown. Stored with a calibration."""
    info = getattr(models, "info", None)
    if info is None:
        return ""
    return f"{info.model_name}|{info.format}|{info.input_size}"
