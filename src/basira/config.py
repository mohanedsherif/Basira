"""
Basira runtime configuration.
"""

from pathlib import Path

class Config:
    PROJECT_ROOT = Path(__file__).resolve().parents[2]
    RUNTIME_DIR  = PROJECT_ROOT / ".runtime"

    # ── ESP32-CAM ─────────────────────────────────────
    STREAM_URL      = "http://192.168.100.35:81/stream"
    STREAM_TIMEOUT  = 15
    CHUNK_SIZE      = 8192

    # ── YOLO ──────────────────────────────────────────
    MODEL_PATH      = str(PROJECT_ROOT / "models" / "yolo11n.pt")
    CONFIDENCE      = 0.50
    INPUT_SIZE      = 256        # smaller = faster inference, still accurate for nearby objects
    YOLO_EVERY_N    = 1          # run YOLO every frame for fastest response
    DEVICE          = "auto"     # "auto", "cuda", or "cpu"

    # ── Voice ─────────────────────────────────────────
    VOICE_EN        = "en-US-JennyNeural"
    VOICE_AR        = "ar-EG-SalmaNeural"
    VOICE_RATE      = "+10%"
    AUDIO_CACHE_DIR = str(RUNTIME_DIR / "audio_cache")
    LANGUAGE        = "both"   # "en", "ar", or "both"

    # ── Danger zone ───────────────────────────────────
    DANGER_ZONE_RATIO = 0.30   # box fills 30%+ of frame = urgent alert
    DANGER_COOLDOWN   = 8

    # ── Color detection ───────────────────────────────
    COLOR_DETECTION        = True
    COLOR_DESCRIBE_OBJECTS = ["car", "person", "chair", "door", "bus", "truck"]

    # ── Emotion detection ─────────────────────────────
    EMOTION_DETECTION  = True
    EMOTION_COOLDOWN   = 6
    EMOTION_MODEL_PATH = str(PROJECT_ROOT / "models" / "emotion_model.tflite")   # FER2013-based, 48x48 grayscale input

    # ── Currency detection ────────────────────────────
    CURRENCY_DETECTION = True
    CURRENCY_COOLDOWN  = 5

    # ── Objects: label -> (priority, en_text, ar_text, cooldown) ──
    OBJECTS = {
        "person":        ("high",   "Person",             "شخص",               8),
        "car":           ("danger", "Warning, car",       "تحذير، سيارة",       4),
        "truck":         ("danger", "Warning, truck",     "تحذير، شاحنة",       4),
        "bus":           ("danger", "Warning, bus",       "تحذير، أتوبيس",      4),
        "motorbike":     ("danger", "Warning, motorbike", "تحذير، دراجة نارية", 4),
        "bicycle":       ("danger", "Warning, bicycle",   "تحذير، دراجة",       5),
        "train":         ("danger", "Warning, train",     "تحذير، قطار",        4),
        "chair":         ("medium", "Chair",              "كرسي",               12),
        "dining table":  ("medium", "Table",              "طاولة",              12),
        "door":          ("medium", "Door",               "باب",                10),
        "bed":           ("medium", "Bed",                "سرير",               15),
        "toilet":        ("medium", "Toilet",             "حمام",               15),
        "sink":          ("low",    "Sink",               "حوض",                20),
        "refrigerator":  ("low",    "Refrigerator",       "ثلاجة",              20),
        "couch":         ("medium", "Sofa",               "أريكة",              15),
        "tv":            ("low",    "TV screen",          "شاشة",               20),
        "laptop":        ("low",    "Laptop",             "لابتوب",             20),
        "cell phone":    ("low",    "Phone",              "هاتف",               20),
        "book":          ("low",    "Book",               "كتاب",               20),
        "bottle":        ("low",    "Bottle",             "زجاجة",              20),
        "cup":           ("low",    "Cup",                "كوب",                20),
        "backpack":      ("low",    "Backpack",           "شنطة",               20),
        "suitcase":      ("low",    "Suitcase",           "حقيبة سفر",          20),
        "umbrella":      ("low",    "Umbrella",           "شمسية",              20),
        "stairs":        ("high",   "Stairs, careful",    "درج، انتبه",          8),
        "traffic light": ("high",   "Traffic light",      "إشارة مرور",          8),
        "stop sign":     ("high",   "Stop sign",          "لافتة توقف",          8),
        "fire hydrant":  ("medium", "Fire hydrant",       "صنبور إطفاء",         15),
        "bench":         ("low",    "Bench",              "مقعد",               20),
        "potted plant":  ("low",    "Plant",              "نبتة",               20),
        "sports ball":   ("medium", "Ball on ground",     "كرة على الأرض",       10),
        "dog":           ("high",   "Dog nearby",         "كلب قريب",            8),
        "cat":           ("low",    "Cat nearby",         "قطة قريبة",           15),
        "horse":         ("danger", "Warning, horse",     "تحذير، حصان",         5),
        "keyboard":      ("low",    "Keyboard",           "كيبورد",             20),
        "clock":         ("low",    "Clock",              "ساعة",               20),
    }

    # ── Distance estimation ────────────────────────────
    FOCAL_LENGTH = 600
    REAL_HEIGHTS = {
        "person": 170, "car": 150,  "truck": 300,
        "bus":    320, "chair": 90, "door":  200,
        "bicycle": 110, "motorbike": 120, "horse": 160,
        "dog": 50, "dining table": 75,
    }

    # ── Display ───────────────────────────────────────
    BOX_COLORS = {
        "danger": (0, 0, 255),
        "high":   (0, 140, 255),
        "medium": (0, 255, 255),
        "low":    (0, 255, 0),
    }
    WINDOW_NAME = "Smart Glasses — Phase 1"
    SHOW_FPS    = True
