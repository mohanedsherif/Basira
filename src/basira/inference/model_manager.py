"""
inference/model_manager.py — Format-aware YOLO loading, inference and fallback.

Supported model formats (all loaded through Ultralytics' AutoBackend so the
pre/post-processing is identical across runtimes):

    pytorch  models/yolo11n.pt
    onnx     models/exported/yolo11n/yolo11n_224.onnx
    ncnn     models/exported/yolo11n/yolo11n_224_ncnn_model/   (directory)
    litert   models/exported/yolo11n/yolo11n_224_int8.tflite

Only PyTorch models are moved to a torch device. Exported models run on CPU
through their own runtime, and calling ``.to()`` on them raises in Ultralytics.

This module has no dependency on the camera, voice or display code.
"""

from __future__ import annotations

import gc
import importlib.util
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .detection import Detection, InferenceResult, clip_box

FORMAT_PYTORCH = "pytorch"
FORMAT_ONNX = "onnx"
FORMAT_NCNN = "ncnn"
FORMAT_LITERT = "litert"
SUPPORTED_FORMATS = (FORMAT_PYTORCH, FORMAT_ONNX, FORMAT_NCNN, FORMAT_LITERT)

BACKEND_ALIASES = {
    "auto": "auto",
    "pt": FORMAT_PYTORCH,
    "torch": FORMAT_PYTORCH,
    "pytorch": FORMAT_PYTORCH,
    "onnx": FORMAT_ONNX,
    "onnxruntime": FORMAT_ONNX,
    "ncnn": FORMAT_NCNN,
    "tflite": FORMAT_LITERT,
    "litert": FORMAT_LITERT,
}

# Python modules each runtime needs. Checked before Ultralytics is asked to load the
# model, because Ultralytics would otherwise try to pip-install them at runtime.
RUNTIME_MODULES = {
    FORMAT_PYTORCH: ("torch",),
    FORMAT_ONNX: ("onnxruntime",),
    FORMAT_NCNN: ("ncnn",),
    FORMAT_LITERT: ("ai_edge_litert",),
}
RUNTIME_INSTALL_HINTS = {
    FORMAT_PYTORCH: "pip install torch torchvision (CPU wheels on Raspberry Pi)",
    FORMAT_ONNX: "pip install onnxruntime",
    FORMAT_NCNN: "pip install ncnn",
    FORMAT_LITERT: "pip install ai-edge-litert",
}

_PROJECT_ROOT = Path(__file__).resolve().parents[3]


class ModelLoadError(RuntimeError):
    """A specific model could not be loaded (missing, corrupt, wrong format, missing runtime)."""

    def __init__(self, message, path=None, fmt=None):
        super().__init__(message)
        self.path = str(path) if path is not None else None
        self.format = fmt


class UnsupportedModelFormat(ModelLoadError):
    pass


class MissingRuntimeError(ModelLoadError):
    pass


class ModelUnavailableError(RuntimeError):
    """No model (primary or fallback) can run. Obstacle detection is OFF."""

    def __init__(self, message, errors=()):
        super().__init__(message)
        self.errors = list(errors)


class InferenceError(RuntimeError):
    pass


# ── Format detection & validation ──────────────────────────────────────────

def normalize_backend(name) -> str:
    key = str(name or "auto").strip().lower()
    if key not in BACKEND_ALIASES:
        raise UnsupportedModelFormat(
            f"Unknown model backend '{name}'. Use one of: auto, {', '.join(SUPPORTED_FORMATS)}"
        )
    return BACKEND_ALIASES[key]


def detect_format(path) -> str:
    p = Path(path)
    if p.is_dir():
        if any(p.glob("*.param")) and any(p.glob("*.bin")):
            return FORMAT_NCNN
        raise UnsupportedModelFormat(
            f"Model directory {p} is not an NCNN export (expected *.param and *.bin files)", p
        )
    suffix = p.suffix.lower()
    if suffix == ".pt":
        return FORMAT_PYTORCH
    if suffix == ".onnx":
        return FORMAT_ONNX
    if suffix == ".tflite":
        if p.name.endswith("_edgetpu.tflite"):
            raise UnsupportedModelFormat(
                f"{p.name} is an Edge TPU model; it needs a Coral accelerator and is not supported", p
            )
        return FORMAT_LITERT
    if suffix in (".param", ".bin"):
        return FORMAT_NCNN
    raise UnsupportedModelFormat(
        f"Unsupported model file '{p.name}'. Supported: .pt, .onnx, .tflite, or an NCNN model directory", p
    )


def validate_model_path(path, fmt) -> Path:
    """Check that the artifact exists and looks structurally valid. Returns the path to load."""
    p = Path(path)
    if fmt == FORMAT_NCNN and p.is_file():
        p = p.parent
    if not p.exists():
        raise ModelLoadError(f"Model not found: {p}", p, fmt)

    if fmt == FORMAT_NCNN:
        params = sorted(p.glob("*.param"))
        if not params:
            raise ModelLoadError(f"NCNN directory {p} has no .param file", p, fmt)
        for param in params:
            if not param.with_suffix(".bin").is_file():
                raise ModelLoadError(f"NCNN weights missing: {param.with_suffix('.bin')}", p, fmt)
        if "_ncnn_model" not in p.name:
            # Ultralytics identifies NCNN exports by this directory-name suffix.
            raise ModelLoadError(
                f"NCNN directory must be named '*_ncnn_model' (got '{p.name}'); "
                "keep the name produced by scripts/models/export_models.py", p, fmt
            )
        if not (p / "metadata.yaml").is_file():
            # Without metadata the class names fall back to generic ids, which would
            # break label → announcement mapping.
            raise ModelLoadError(f"NCNN export {p} is missing metadata.yaml (class names)", p, fmt)
        return p

    if not p.is_file():
        raise ModelLoadError(f"Model path is not a file: {p}", p, fmt)
    size = p.stat().st_size
    if size < 1024:
        raise ModelLoadError(f"Model file {p} is only {size} bytes; it is truncated or corrupt", p, fmt)
    with open(p, "rb") as fh:
        head = fh.read(8)
    if fmt == FORMAT_PYTORCH and head[:2] != b"PK":
        raise ModelLoadError(f"{p.name} is not a valid PyTorch checkpoint (zip header missing)", p, fmt)
    if fmt == FORMAT_LITERT and head[4:8] != b"TFL3":
        raise ModelLoadError(f"{p.name} is not a valid TFLite/LiteRT flatbuffer", p, fmt)
    return p


def check_runtime(fmt) -> None:
    missing = [m for m in RUNTIME_MODULES[fmt] if importlib.util.find_spec(m) is None]
    if missing:
        raise MissingRuntimeError(
            f"{fmt} runtime unavailable: missing Python module(s) {', '.join(missing)}. "
            f"Install with: {RUNTIME_INSTALL_HINTS[fmt]}", None, fmt
        )


def artifact_size_bytes(path) -> int:
    p = Path(path)
    if p.is_dir():
        return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
    return p.stat().st_size if p.exists() else 0


def prepare_ultralytics_environment(runtime_dir=None) -> None:
    """Keep Ultralytics' config inside the project, and stop it installing packages
    or calling home at runtime (a deployed Pi may be offline). Must run before the
    first ``import ultralytics``; user-provided env vars win."""
    runtime_dir = Path(runtime_dir or _PROJECT_ROOT / ".runtime")
    os.environ.setdefault("YOLO_CONFIG_DIR", str(runtime_dir / "ultralytics"))
    os.environ.setdefault("MPLCONFIGDIR", str(runtime_dir / "matplotlib"))
    os.makedirs(os.environ["YOLO_CONFIG_DIR"], exist_ok=True)
    os.makedirs(os.environ["MPLCONFIGDIR"], exist_ok=True)
    if os.getenv("BASIRA_ALLOW_AUTOINSTALL", "").lower() not in ("1", "true", "yes", "on"):
        os.environ.setdefault("YOLO_AUTOINSTALL", "false")
    os.environ.setdefault("YOLO_OFFLINE", "true")


def select_torch_device(requested) -> str:
    configured = str(requested or "auto").lower().strip()
    if configured not in ("", "auto") and not configured.startswith("cuda"):
        return configured
    try:
        import torch
        available = torch.cuda.is_available()
    except Exception:
        available = False
    if configured in ("", "auto"):
        return "cuda" if available else "cpu"
    if not available:
        print("[Model] CUDA requested but unavailable; falling back to CPU")
        return "cpu"
    return configured


# ── Manager ────────────────────────────────────────────────────────────────

@dataclass
class ModelInfo:
    path: str
    format: str
    input_size: int
    device: str
    threads: int
    names: dict
    load_ms: float              # construct + first (cold) inference, includes runtime init
    warmup_ms: float            # additional warmup inferences
    size_bytes: int
    is_fallback: bool = False
    primary_error: str | None = None

    @property
    def model_name(self) -> str:
        return Path(self.path).name


@dataclass
class _Loaded:
    model: object
    info: ModelInfo


class ModelManager:
    def __init__(
        self,
        input_size=224,
        device="auto",
        threads=0,
        warmup_runs=3,
        max_consecutive_failures=5,
        inference_timeout_ms=0,
        logger=print,
    ):
        self.requested_input_size = int(input_size)
        self.requested_device = device
        self.threads = int(threads or 0)
        self.warmup_runs = max(1, int(warmup_runs))
        self.max_consecutive_failures = max(1, int(max_consecutive_failures))
        self.inference_timeout_ms = float(inference_timeout_ms or 0)
        self._log = logger
        self._active: _Loaded | None = None
        self._fallback_path = None
        self._fallback_attempted = False
        self.consecutive_failures = 0
        self.total_failures = 0
        self.last_error: str | None = None
        self.load_errors: list[str] = []

    # ── state ──
    @property
    def info(self) -> ModelInfo | None:
        return self._active.info if self._active else None

    @property
    def available(self) -> bool:
        return self._active is not None

    @property
    def healthy(self) -> bool:
        return self.available and self.consecutive_failures < self.max_consecutive_failures

    @property
    def input_size(self) -> int:
        return self._active.info.input_size if self._active else self.requested_input_size

    @property
    def names(self) -> dict:
        return dict(self._active.info.names) if self._active else {}

    # ── loading ──
    def load(self, path, backend="auto", fallback_path=None) -> ModelInfo:
        """Load ``path``; if that fails, try ``fallback_path`` once. Raises
        ModelUnavailableError when neither can run."""
        self._fallback_path = fallback_path
        self._fallback_attempted = False
        self.load_errors = []
        try:
            self._replace(self._load_one(path, backend))
            return self.info
        except ModelLoadError as e:
            self._log(f"[Model] Failed to load {path}: {e}")
            self.load_errors.append(str(e))
            primary_error = str(e)

        if fallback_path and not _same_path(fallback_path, path):
            self._fallback_attempted = True
            self._log(f"[Model] Trying fallback model {fallback_path}")
            try:
                loaded = self._load_one(fallback_path, "auto")
                loaded.info.is_fallback = True
                loaded.info.primary_error = primary_error
                self._replace(loaded)
                return self.info
            except ModelLoadError as e:
                self._log(f"[Model] Fallback failed: {e}")
                self.load_errors.append(str(e))

        raise ModelUnavailableError(
            "No detection model could be loaded: " + " | ".join(self.load_errors),
            self.load_errors,
        )

    def switch(self, path, backend="auto") -> ModelInfo:
        """Load a different model. On failure the current model keeps running."""
        loaded = self._load_one(path, backend)    # raises ModelLoadError, current untouched
        self._replace(loaded)
        return self.info

    def try_restore_fallback(self) -> bool:
        """After repeated runtime failures, switch to the configured fallback once.
        Never loops: a second call after an attempt returns False."""
        if self._fallback_attempted or not self._fallback_path:
            return False
        if self._active and _same_path(self._active.info.path, self._fallback_path):
            return False
        self._fallback_attempted = True
        failed = self.info.path if self._active else None
        try:
            self.switch(self._fallback_path)
            self.info.is_fallback = True
            self.info.primary_error = f"runtime failures on {failed}: {self.last_error}"
            self._log(f"[Model] Restored fallback model {self._fallback_path}")
            return True
        except ModelLoadError as e:
            self._log(f"[Model] Fallback restore failed: {e}")
            self.load_errors.append(str(e))
            return False

    def close(self) -> None:
        self._replace(None)

    def _replace(self, loaded):
        old = self._active
        self._active = loaded
        self.consecutive_failures = 0
        if old is not None:
            del old
            gc.collect()

    def _load_one(self, path, backend) -> _Loaded:
        requested = normalize_backend(backend)
        fmt = detect_format(path)
        if requested != "auto" and requested != fmt:
            raise UnsupportedModelFormat(
                f"BASIRA_MODEL_BACKEND={requested} but {path} is a {fmt} model", path, fmt
            )
        resolved = validate_model_path(path, fmt)
        check_runtime(fmt)

        prepare_ultralytics_environment()
        model = None
        try:
            from ultralytics import YOLO

            device = select_torch_device(self.requested_device) if fmt == FORMAT_PYTORCH else "cpu"

            t0 = time.perf_counter()
            model = YOLO(str(resolved), task="detect")
            if fmt == FORMAT_PYTORCH:
                model.to(device)   # only valid for PyTorch checkpoints
            size = self.requested_input_size
            dummy = np.zeros((size, size, 3), dtype=np.uint8)
            # Exported formats are loaded lazily by Ultralytics on the first predict.
            model.predict(dummy, imgsz=size, device=device, verbose=False)
            load_ms = (time.perf_counter() - t0) * 1000

            self._pin_torch_threads(fmt)
            self._apply_threads(model, fmt, resolved)
            input_size = self._model_input_size(model, size)
            if input_size != size:
                self._log(
                    f"[Model] {resolved.name} was exported for {input_size}px; "
                    f"ignoring requested {size}px"
                )
                dummy = np.zeros((input_size, input_size, 3), dtype=np.uint8)

            t1 = time.perf_counter()
            for _ in range(self.warmup_runs):
                model.predict(dummy, imgsz=input_size, device=device, verbose=False)
            warmup_ms = (time.perf_counter() - t1) * 1000

            names = model.names if isinstance(model.names, dict) else dict(enumerate(model.names))
        except MemoryError as e:
            del model
            gc.collect()
            raise ModelLoadError(f"Out of memory while loading {resolved}: {e}", resolved, fmt) from e
        except Exception as e:
            del model
            gc.collect()
            raise ModelLoadError(
                f"{fmt} runtime could not load {resolved}: {type(e).__name__}: {e}", resolved, fmt
            ) from e

        info = ModelInfo(
            path=str(resolved),
            format=fmt,
            input_size=input_size,
            device=device,
            threads=self.threads,
            names={int(k): str(v) for k, v in names.items()},
            load_ms=load_ms,
            warmup_ms=warmup_ms,
            size_bytes=artifact_size_bytes(resolved),
        )
        threads = self.threads or "runtime default"
        self._log(
            f"[Model] Loaded {resolved.name} ({fmt}, {input_size}px, {device}, threads={threads}) "
            f"in {load_ms:.0f} ms + warmup {warmup_ms:.0f} ms"
        )
        return _Loaded(model, info)

    @staticmethod
    def _model_input_size(model, requested) -> int:
        predictor = getattr(model, "predictor", None)
        imgsz = getattr(getattr(predictor, "args", None), "imgsz", None)
        backend = getattr(predictor, "model", None)
        if backend is not None and not getattr(backend, "dynamic", False):
            imgsz = getattr(backend, "imgsz", None) or imgsz
        if isinstance(imgsz, (list, tuple)) and imgsz:
            return int(imgsz[0])
        if isinstance(imgsz, int):
            return imgsz
        return requested

    def _pin_torch_threads(self, fmt) -> None:
        """Ultralytics' select_device() resets torch to min(8, cpus-1) threads when the
        predictor is created, overriding any earlier setting. Exported formats only use
        torch for pre/post-processing, where one thread is enough; a full torch pool next
        to the runtime's own pool oversubscribes the CPU (measured: ONNX 4 threads used
        10 cores and ran slower). Process-wide, so call after every load."""
        import torch
        if fmt == FORMAT_PYTORCH:
            if self.threads:
                torch.set_num_threads(self.threads)
        else:
            torch.set_num_threads(1)

    def _apply_threads(self, model, fmt, path) -> None:
        """Pin the runtime's intra-op thread pool. Ultralytics leaves ONNX Runtime,
        NCNN and LiteRT on their own defaults, which can oversubscribe a Pi."""
        n = self.threads
        if not n or fmt == FORMAT_PYTORCH:
            return
        backend = model.predictor.model.backend
        if fmt == FORMAT_ONNX:
            import onnxruntime as ort
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = n
            opts.inter_op_num_threads = 1
            opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            providers = backend.session.get_providers()
            backend.session = ort.InferenceSession(str(path), sess_options=opts, providers=providers)
            backend.output_names = [o.name for o in backend.session.get_outputs()]
        elif fmt == FORMAT_NCNN:
            # ncnn plans gemm/winograd kernels for the thread count at load time, so the
            # net must be reloaded; changing opt.num_threads afterwards is slow and noisy.
            import ncnn
            net = ncnn.Net()
            net.opt.use_vulkan_compute = False
            net.opt.num_threads = n
            param = next(Path(path).glob("*.param"))
            net.load_param(str(param))
            net.load_model(str(param.with_suffix(".bin")))
            backend.net = net
        elif fmt == FORMAT_LITERT:
            from ai_edge_litert.interpreter import Interpreter
            interp = Interpreter(model_path=str(path), num_threads=n)
            interp.allocate_tensors()
            backend.interpreter = interp
            backend.input_details = interp.get_input_details()
            backend.output_details = interp.get_output_details()

    # ── inference ──
    def predict(self, image, conf=0.25, classes=None, max_det=100, iou=0.7, agnostic=False) -> InferenceResult:
        """Run detection on a BGR uint8 image. Boxes are returned in that image's pixels.
        iou/agnostic are the NMS settings (Ultralytics defaults: 0.7, per class)."""
        if self._active is None:
            raise ModelUnavailableError("No detection model is loaded", self.load_errors)
        model, info = self._active.model, self._active.info
        h, w = image.shape[:2]
        t0 = time.perf_counter()
        try:
            results = model.predict(
                image,
                imgsz=info.input_size,
                device=info.device,
                conf=conf,
                classes=classes,
                max_det=max_det,
                iou=iou,
                agnostic_nms=agnostic,
                verbose=False,
            )
        except Exception as e:
            self.consecutive_failures += 1
            self.total_failures += 1
            self.last_error = f"{type(e).__name__}: {e}"
            raise InferenceError(self.last_error) from e
        total_ms = (time.perf_counter() - t0) * 1000

        r = results[0]
        boxes = r.boxes
        xyxy = boxes.xyxy.cpu().numpy() if len(boxes) else np.zeros((0, 4))
        cls = boxes.cls.cpu().numpy().astype(int) if len(boxes) else []
        scores = boxes.conf.cpu().numpy() if len(boxes) else []
        detections = [
            Detection(
                class_id=int(c),
                label=info.names.get(int(c), str(int(c))),
                confidence=float(s),
                bbox_xyxy=clip_box(b, w, h),
            )
            for b, c, s in zip(xyxy, cls, scores)
        ]
        speed = r.speed or {}
        result = InferenceResult(
            detections=detections,
            image_shape=(h, w),
            preprocess_ms=float(speed.get("preprocess") or 0.0),
            inference_ms=float(speed.get("inference") or 0.0),
            postprocess_ms=float(speed.get("postprocess") or 0.0),
            total_ms=total_ms,
        )
        if self.inference_timeout_ms and total_ms > self.inference_timeout_ms:
            # Python cannot interrupt a running inference; a late result is reported
            # as stale so callers do not raise alerts from an outdated frame.
            self.consecutive_failures += 1
            self.total_failures += 1
            self.last_error = f"inference took {total_ms:.0f} ms (> {self.inference_timeout_ms:.0f} ms)"
            result.extra["stale"] = True
        else:
            self.consecutive_failures = 0
        return result


def _same_path(a, b) -> bool:
    try:
        return Path(a).resolve() == Path(b).resolve()
    except OSError:
        return str(a) == str(b)
