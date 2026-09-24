"""
utils/emotion_detector.py — TFLite emotion detection from face region.
Expects a FER2013-based model: input [1, 48, 48, 1] float32, output [1, 7] softmax.
Place the model at models/emotion_model.tflite
"""

import cv2
import numpy as np
import os

# FER2013 class order
EMOTION_LABELS = ["angry", "disgust", "fear", "happy", "sad", "surprise", "neutral"]

EMOTION_EN_AR = {
    "happy":    ("happy",      "سعيد"),
    "sad":      ("sad",        "حزين"),
    "angry":    ("angry",      "غاضب"),
    "surprise": ("surprised",  "متفاجئ"),
    "fear":     ("scared",     "خائف"),
    "disgust":  ("disgusted",  "متضايق"),
    "neutral":  ("neutral",    "محايد"),
}

# Load face detector once at import time.
# OpenCV 5 dropped CascadeClassifier from the main package — disable emotion instead of crashing.
try:
    _face_cascade = cv2.CascadeClassifier(
        cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
    )
except AttributeError:
    _face_cascade = None
    print(f"[Emotion] Face detector unavailable in OpenCV {cv2.__version__} — "
          "emotion detection disabled (install opencv-python<5 to enable)")

# TFLite interpreter — loaded lazily on first call
_interpreter    = None
_input_details  = None
_output_details = None
_input_shape    = None   # (H, W, C) after stripping batch dim
_model_missing  = False  # set True after first failed load so we stop retrying


def _load_model():
    global _interpreter, _input_details, _output_details, _input_shape, _model_missing
    if _interpreter is not None:
        return True
    if _model_missing:
        return False

    from ..config import Config
    model_path = Config.EMOTION_MODEL_PATH

    if not os.path.exists(model_path):
        print(f"[Emotion] Model not found: {model_path}")
        print("[Emotion] Download a FER2013 TFLite model (48x48 grayscale, 7 classes)")
        print("[Emotion]   e.g. https://github.com/omar-ehab/emotion-tflite")
        print("[Emotion] and save it as models/emotion_model.tflite")
        _model_missing = True
        return False

    try:
        try:
            import tflite_runtime.interpreter as tflite
            _interpreter = tflite.Interpreter(model_path=model_path)
        except ImportError:
            import tensorflow as tf
            _interpreter = tf.lite.Interpreter(model_path=model_path)

        _interpreter.allocate_tensors()
        _input_details  = _interpreter.get_input_details()
        _output_details = _interpreter.get_output_details()

        shape = _input_details[0]["shape"]  # [1, H, W, C]
        _input_shape = (int(shape[1]), int(shape[2]), int(shape[3]))
        print(f"[Emotion] TFLite model loaded: {model_path}  input={shape}")
        return True

    except Exception as e:
        print(f"[Emotion] Failed to load TFLite model: {e}")
        _model_missing = True
        return False


def detect_emotion(frame, x1, y1, x2, y2):
    """
    Detects emotion of a person inside the bounding box.
    Returns (en_emotion, ar_emotion) or (None, None) if no face found.
    """
    if _face_cascade is None:
        return None, None

    roi = frame[max(0, y1):max(0, y2), max(0, x1):max(0, x2)]
    if roi.size == 0:
        return None, None

    gray  = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    faces = _face_cascade.detectMultiScale(gray, 1.1, 4, minSize=(20, 20))
    if len(faces) == 0:
        return None, None

    if not _load_model():
        return None, None

    # Use the largest detected face
    fx, fy, fw, fh = max(faces, key=lambda f: f[2] * f[3])
    face_gray = gray[fy:fy + fh, fx:fx + fw]

    h, w, c = _input_shape
    face_resized = cv2.resize(face_gray, (w, h))

    if c == 1:
        face_input = face_resized.reshape(1, h, w, 1).astype(np.float32) / 255.0
    else:
        # Model expects RGB — convert grayscale to 3-channel
        face_rgb   = cv2.cvtColor(face_resized, cv2.COLOR_GRAY2RGB)
        face_input = face_rgb.reshape(1, h, w, 3).astype(np.float32) / 255.0

    _interpreter.set_tensor(_input_details[0]["index"], face_input)
    _interpreter.invoke()
    output = _interpreter.get_tensor(_output_details[0]["index"])[0]

    label   = EMOTION_LABELS[int(np.argmax(output))]
    en, ar  = EMOTION_EN_AR.get(label, (label, label))
    return en, ar
