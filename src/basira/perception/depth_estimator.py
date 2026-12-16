"""
perception/depth_estimator.py — MiDaS v2.1 Small monocular depth + walking-path obstacle check.

MiDaS returns *relative inverse depth*: bigger value = closer, no units.
The map is normalised by its 95th percentile so values are comparable across frames
(~1.0 = among the closest things in view).

Model files (official MiDaS v2.1 release, 256x256 input):
  models/midas_v21_small_256.tflite  <- .../MiDaS/releases/download/v2_1/model_opt.tflite
  models/midas_v21_small_256.onnx    <- .../MiDaS/releases/download/v2_1/model-small.onnx

Backends, tried in order:
  .tflite -> ai_edge_litert, tflite_runtime, tensorflow  (fastest on Raspberry Pi: XNNPACK)
  .onnx   -> OpenCV DNN (no extra dependency; also used if no TFLite runtime is installed)
"""

import os
import threading
import cv2
import numpy as np

_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
_STD  = np.array([0.229, 0.224, 0.225], dtype=np.float32)

# Walking-path region (fractions of frame) split into a 3x3 grid.
# Assumes the glasses look slightly downward so the bottom row is floor near the feet.
PATH_X = (0.20, 0.80)
PATH_Y = (0.40, 0.95)
GRID   = 3

# A column is "blocked" when its top cell is nearly as close as the floor at the feet.
# On a flat floor the top cell is much farther (ratio ~0.4-0.6 with a downward tilt).
WALL_RATIO = 0.80

_backend        = None   # "tflite" | "opencv"
_interpreter    = None
_input_details  = None
_output_details = None
_net            = None
_input_hw       = (256, 256)
_model_missing  = False
_load_lock      = threading.Lock()


def _load_tflite(model_path, threads):
    global _interpreter, _input_details, _output_details, _input_hw
    interpreter_cls = None
    for module in ("ai_edge_litert.interpreter", "tflite_runtime.interpreter"):
        try:
            interpreter_cls = __import__(module, fromlist=["Interpreter"]).Interpreter
            break
        except ImportError:
            continue
    if interpreter_cls is None:
        try:
            import tensorflow as tf
            interpreter_cls = tf.lite.Interpreter
        except ImportError:
            return False

    _interpreter = interpreter_cls(model_path=model_path, num_threads=max(1, threads))
    _interpreter.allocate_tensors()
    _input_details  = _interpreter.get_input_details()
    _output_details = _interpreter.get_output_details()
    shape = _input_details[0]["shape"]       # [1, H, W, 3]
    _input_hw = (int(shape[1]), int(shape[2]))
    return True


def _load_opencv(model_path, threads):
    global _net
    _net = cv2.dnn.readNetFromONNX(model_path)
    _net.setPreferableBackend(cv2.dnn.DNN_BACKEND_OPENCV)
    _net.setPreferableTarget(cv2.dnn.DNN_TARGET_CPU)
    # No cv2.setNumThreads here: it is process-wide and would also change face recognition and
    # every other OpenCV call. OpenCV DNN keeps the process setting (Ultralytics sets 0 =
    # sequential on import), so this fallback runs on one core. `threads` applies to TFLite only.


def _load_model():
    global _backend, _model_missing
    if _backend is not None:
        return True
    if _model_missing:
        return False

    with _load_lock:
        if _backend is not None:
            return True

        from ..config import Config
        model_path = Config.DEPTH_MODEL_PATH
        threads    = Config.DEPTH_THREADS
        stem, ext  = os.path.splitext(model_path)
        onnx_path  = model_path if ext.lower() == ".onnx" else stem + ".onnx"

        if ext.lower() == ".tflite" and os.path.exists(model_path):
            try:
                if _load_tflite(model_path, threads):
                    _backend = "tflite"
                    print(f"[Depth] TFLite model loaded: {model_path}  input={_input_hw}")
                    return True
                print("[Depth] No TFLite runtime (pip install ai-edge-litert); trying ONNX")
            except Exception as e:
                print(f"[Depth] Failed to load TFLite model: {e}; trying ONNX")

        if os.path.exists(onnx_path):
            try:
                _load_opencv(onnx_path, threads)
                _backend = "opencv"
                print(f"[Depth] ONNX model loaded (OpenCV DNN): {onnx_path}")
                return True
            except Exception as e:
                print(f"[Depth] Failed to load ONNX model: {e}")

        print(f"[Depth] No usable model: {model_path}")
        print("[Depth] Download MiDaS v2.1 Small from https://github.com/isl-org/MiDaS/releases/tag/v2_1")
        print("[Depth]   model_opt.tflite -> models/midas_v21_small_256.tflite (needs ai-edge-litert)")
        print("[Depth]   model-small.onnx -> models/midas_v21_small_256.onnx  (runs on OpenCV)")
        _model_missing = True
        return False


def estimate_depth(frame):
    """
    Returns a float32 relative inverse-depth map at model resolution
    (bigger = closer, normalised so the 95th percentile is 1.0), or None.
    """
    if frame is None or frame.size == 0 or not _load_model():
        return None

    h, w = _input_hw
    rgb  = cv2.cvtColor(cv2.resize(frame, (w, h), interpolation=cv2.INTER_AREA),
                        cv2.COLOR_BGR2RGB)
    unit = rgb.astype(np.float32) / 255.0

    if _backend == "tflite":
        inp = _input_details[0]
        if inp["dtype"] == np.uint8:
            tensor = rgb[np.newaxis].astype(np.uint8)
        else:
            tensor = ((unit - _MEAN) / _STD)[np.newaxis].astype(np.float32)
        _interpreter.set_tensor(inp["index"], tensor)
        _interpreter.invoke()
        depth = _interpreter.get_tensor(_output_details[0]["index"])
    else:
        # The ONNX graph starts with its own Sub(mean) and Div(std): it takes plain 0..1 input.
        _net.setInput(unit.transpose(2, 0, 1)[np.newaxis])
        depth = _net.forward()

    depth = np.squeeze(depth).astype(np.float32)
    scale = float(np.percentile(depth, 95))
    if scale <= 1e-6:
        return None
    return depth / scale


def _grid_cells(depth):
    """Returns 3x3 array of cell values and the cell bounds (fractions of frame)."""
    h, w   = depth.shape[:2]
    xs     = np.linspace(PATH_X[0], PATH_X[1], GRID + 1)
    ys     = np.linspace(PATH_Y[0], PATH_Y[1], GRID + 1)
    values = np.zeros((GRID, GRID), dtype=np.float32)
    for r in range(GRID):
        for c in range(GRID):
            cell = depth[int(ys[r] * h):int(ys[r + 1] * h), int(xs[c] * w):int(xs[c + 1] * w)]
            # 75th percentile: catches poles/edges that cover only part of a cell
            values[r, c] = np.percentile(cell, 75) if cell.size else 0.0
    return values, xs, ys


def find_path_obstacle(depth, near_threshold):
    """
    Looks for something standing in the walking path.
    Returns (column, (fx1, fy1, fx2, fy2)) — column 0/1/2 = left/centre/right and the
    flagged cell in frame fractions — or None.

    A column is flagged when either:
      - its top cell is about as close as the floor at the feet (wall, car, door), or
      - a lower/middle cell is `near_threshold` (ratio) closer than the rest of its row.
    """
    if depth is None:
        return None
    v, xs, ys = _grid_cells(depth)
    bottom    = GRID - 1
    best      = None   # (score, row, col)

    for c in range(GRID):
        floor = v[bottom, c]
        if floor > 1e-6:
            score = v[0, c] / floor - WALL_RATIO
            if score >= 0 and (best is None or score > best[0]):
                best = (score, 0, c)

    for r in range(1, GRID):
        row_ref = float(np.median(v[r]))
        if row_ref <= 1e-6:
            continue
        for c in range(GRID):
            score = v[r, c] / row_ref - (1.0 + near_threshold)
            if score >= 0 and (best is None or score > best[0]):
                best = (score, r, c)

    if best is None:
        return None
    _, r, c = best
    return c, (xs[c], ys[r], xs[c + 1], ys[r + 1])


def box_depth(depth, fx1, fy1, fx2, fy2):
    """Median relative inverse depth inside the central half of a box (frame fractions)."""
    if depth is None:
        return None
    h, w   = depth.shape[:2]
    cx, cy = (fx1 + fx2) / 2, (fy1 + fy2) / 2
    hw, hh = (fx2 - fx1) / 4, (fy2 - fy1) / 4
    x1 = int(np.clip(cx - hw, 0, 1) * w); x2 = int(np.clip(cx + hw, 0, 1) * w)
    y1 = int(np.clip(cy - hh, 0, 1) * h); y2 = int(np.clip(cy + hh, 0, 1) * h)
    region = depth[y1:max(y2, y1 + 1), x1:max(x2, x1 + 1)]
    if region.size == 0:
        return None
    value = float(np.median(region))
    return value if value > 1e-6 else None
