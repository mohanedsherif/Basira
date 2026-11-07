"""BASIRA edge inference runtime: format-aware model loading and normalised detections."""

from .detection import Detection, InferenceResult, box_iou, clip_box, scale_box
from .model_manager import (
    FORMAT_LITERT,
    FORMAT_NCNN,
    FORMAT_ONNX,
    FORMAT_PYTORCH,
    SUPPORTED_FORMATS,
    InferenceError,
    MissingRuntimeError,
    ModelInfo,
    ModelLoadError,
    ModelManager,
    ModelUnavailableError,
    UnsupportedModelFormat,
    detect_format,
    normalize_backend,
    validate_model_path,
)
