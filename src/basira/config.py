"""
Basira runtime configuration.
"""

import os
from pathlib import Path


def _env_bool(name, default):
    value = os.environ.get(name, "").strip().lower()
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        return False
    return default


def _env_int(name, default):
    try:
        return int(os.environ.get(name, "").strip())
    except ValueError:
        return default


class Config:
    PROJECT_ROOT = Path(__file__).resolve().parents[2]
    RUNTIME_DIR  = PROJECT_ROOT / ".runtime"

    # ── Camera stream ─────────────────────────────────
    # Both the old ESP32-CAM firmware and Basira Glass (hardware/basira_glass)
    # serve MJPEG at :81/stream. Basira Glass also serves mic audio at :82/audio.
    STREAM_URL      = "http://192.168.100.35:81/stream"
    GLASSES_AUDIO_URL = "http://192.168.100.35:82/audio"
    STREAM_TIMEOUT  = 15
    CHUNK_SIZE      = 8192

    # ── Frame source ──────────────────────────────────
    # "mjpeg"    — WiFi camera at STREAM_URL (ESP32-CAM / Basira Glass)
    # "picamera" — Raspberry Pi Camera Module on the Pi 5 CSI port (real-time, no WiFi lag)
    FRAME_SOURCE    = "mjpeg"
    PICAM_SIZE      = (640, 480)
    PICAM_FPS       = 30

    # ── Raspberry Pi / headless ───────────────────────
    HEADLESS        = False      # True on the Pi: no video window, control by voice/button
    BUTTON_GPIO     = None       # BCM pin of a push button (press = describe, hold = ask)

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
    # Offline TTS fallback on Linux/Pi (pip install piper-tts; voices in models/piper/)
    PIPER_VOICE_EN  = str(PROJECT_ROOT / "models" / "piper" / "en_US-lessac-medium.onnx")
    PIPER_VOICE_AR  = str(PROJECT_ROOT / "models" / "piper" / "ar_JO-kareem-medium.onnx")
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

    # ── Face recognition (offline, OpenCV YuNet + SFace) ──
    # "Basira, remember this is Ahmed" saves the face; "who is this" names people.
    FACE_RECOGNITION       = True
    FACE_DETECT_MODEL      = str(PROJECT_ROOT / "models" / "face_detection_yunet_2023mar.onnx")
    FACE_RECOG_MODEL       = str(PROJECT_ROOT / "models" / "face_recognition_sface_2021dec.onnx")
    FACES_DB_PATH          = str(RUNTIME_DIR / "faces.db")   # stays on the device, never synced
    FACE_MATCH_THRESHOLD   = 0.363   # SFace cosine similarity (OpenCV's recommended value)
    FACE_MIN_SIZE          = 40      # px; smaller faces are too blurry to recognise
    FACE_ANNOUNCE          = True    # say "Ahmed ahead" when a known person comes into view
    FACE_WATCH_INTERVAL    = 1.5     # seconds between checks (only while YOLO sees a person)
    FACE_ANNOUNCE_COOLDOWN = 120     # seconds before the same person is announced again

    # ── Mobile app API (mobile/ app ↔ Pi over WiFi) ───
    MOBILE_API_ENABLED   = True
    MOBILE_API_HOST      = "0.0.0.0"     # reachable from phones on the same WiFi
    MOBILE_API_PORT      = 8080
    MOBILE_API_CODE_PATH = str(RUNTIME_DIR / "mobile_pairing_code.txt")

    # ── AI assistant (local vision LLM via Ollama) ────
    ASSISTANT_ENABLED = True
    OLLAMA_URL        = "http://localhost:11434"
    VISION_MODEL      = "qwen2.5vl:3b"   # handles Arabic; "moondream" is English-only
    LLM_TIMEOUT       = 60
    LLM_IMAGE_WIDTH   = 640              # frames are downscaled before sending

    # ── Memory (Omi-style capture → remember → retrieve) ──
    MEMORY_ENABLED       = True
    MEMORY_DB_PATH       = str(RUNTIME_DIR / "memory.db")
    MEMORY_INTERVAL      = 30     # seconds between background scene captures
    MEMORY_CHANGE_THRESH = 12.0   # mean pixel diff (0-255) needed to store a new scene
    MEMORY_ASK_LIMIT     = 80     # most recent memories given to the LLM when asking

    # ── Voice input (push-to-talk) ────────────────────
    LISTEN_SECONDS = 5
    WHISPER_MODEL  = "small"      # faster-whisper model; "small" handles Arabic reasonably

    # ── Voice commands (hands-free; VAD adapted from Omi) ──
    VOICE_COMMANDS_ENABLED = True
    VOICE_COMMAND_SOURCE   = "glasses"   # "glasses" (Basira Glass WiFi mic), "omi_ble" (Omi device), or "mic" (laptop)
    VOICE_COMMAND_STT      = "whisper"   # "whisper" (local, offline) or "deepgram" (needs DEEPGRAM_API_KEY)
    DEEPGRAM_MODEL         = "nova-3"
    DEEPGRAM_LANGUAGE      = "en"        # Nova-3 has no Arabic in "multi": use "ar-EG" for Arabic commands
    WAKE_WORDS             = ("basira", "baseera", "basera", "بصيرة", "بصيره")
    REQUIRE_WAKE_WORD      = False       # False: fixed commands work alone; free questions need the wake word
    VOICE_COMMAND_ECHO_GUARD = True      # ignore the mic while Basira is speaking

    VAD_MODEL_PATH         = str(PROJECT_ROOT / "models" / "silero_vad.onnx")
    VAD_SPEECH_THRESHOLD   = 0.65        # Omi default: probability that starts speech
    VAD_CONTINUE_THRESHOLD = 0.50        # lower threshold to stay in speech (hysteresis)
    VAD_PRE_ROLL_MS        = 300         # Omi default: audio kept from before speech onset
    VAD_HANGOVER_MS        = 700         # silence that ends a command (Omi uses 4000 for dictation)
    VAD_MIN_SPEECH_MS      = 250         # shorter bursts are treated as noise
    VAD_MAX_UTTERANCE_S    = 8

    # ── Conversations (adapted from Omi: transcript → summary, action items, facts) ──
    # Speech that isn't a command is kept as a transcript. After CONVERSATION_TIMEOUT
    # seconds of silence the local LLM summarises it and extracts tasks and facts.
    CONVERSATIONS_ENABLED  = True
    CONVERSATIONS_DB_PATH  = str(RUNTIME_DIR / "conversations.db")   # stays on the device
    CONVERSATION_TIMEOUT   = 120     # Omi's default conversation_timeout
    CONVERSATION_KEEP_WORDS = 100    # Omi's KEEP_WORD_COUNT: longer ones skip the discard check
    USER_NAME              = "the wearer"   # used in extracted facts, e.g. "Mohanad prefers..."

    # ── Speaker identification (Omi's WeSpeaker model, via sherpa-onnx) ──
    # "Basira, learn my voice" / "Basira, remember this voice is Ahmed"
    SPEAKER_ID_ENABLED     = True
    SPEAKER_MODEL_PATH     = str(PROJECT_ROOT / "models" / "wespeaker_en_voxceleb_resnet34_LM.onnx")
    SPEAKERS_DB_PATH       = str(RUNTIME_DIR / "speakers.db")        # stays on the device
    SPEAKER_MATCH_THRESHOLD = 0.65   # cosine distance; Omi's measured operating point
    SPEAKER_MATCH_MARGIN   = 0.10    # best match must beat the runner-up by this much (Omi)
    SPEAKER_MIN_SECONDS    = 1.0     # shorter clips give unreliable voiceprints

    # ── Live translation ("Basira, translate" / "Basira, stop translating") ──
    TRANSLATE_TARGET       = "ar"    # speech in any other language is translated into this

    # ── Omi devices over BLE (Omi Glass / pendant) ────
    # Set VOICE_COMMAND_SOURCE = "omi_ble" to use the Omi mic for voice commands.
    OMI_ENABLED          = False
    OMI_DEVICE_ADDRESS   = None           # BLE MAC/UUID; None = scan for OMI_DEVICE_NAMES
    OMI_DEVICE_NAMES     = ("OMI Glass", "Omi", "Friend")
    OMI_SCAN_TIMEOUT     = 10
    SNAPSHOT_SOURCE      = "camera"       # "omi_glass": describe/read use an Omi Glass photo
    OMI_PHOTO_TIMEOUT    = 8
    OMI_BATTERY_WARN     = 15             # percent

    # ── Optional Omi cloud sync (text memories only, never images) ──
    # Needs env vars OMI_APP_ID, OMI_APP_SECRET, OMI_UID (create an app at omi.me)
    OMI_SYNC_ENABLED     = False
    OMI_API_URL          = "https://api.omi.me"
    OMI_SYNC_INTERVAL    = 60
    OMI_SYNC_KINDS       = ("scene", "described", "read", "person", "question", "answer", "conversation")

    # ── Optional Omi app: chat tools so Omi chat can ask Basira (omi/app_server.py) ──
    # Serves /.well-known/omi-tools.json; expose it over HTTPS with a tunnel
    # (e.g. cloudflared). Only answers requests for OMI_UID.
    OMI_APP_ENABLED      = False
    OMI_APP_HOST         = "127.0.0.1"    # the tunnel connects locally; don't expose directly
    OMI_APP_PORT         = 8765

    # ── SOS: "Basira, help" / long press / mobile button → photo to a caregiver on Telegram ──
    # Credentials come only from the environment (.env): TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID.
    # SOS does not contact emergency services. See docs/sos.md.
    SOS_ENABLED          = _env_bool("BASIRA_SOS_ENABLED", True)
    SOS_MIN_COOLDOWN     = 60
    SOS_COOLDOWN_SECONDS = max(SOS_MIN_COOLDOWN, _env_int("BASIRA_SOS_COOLDOWN_SECONDS", 60))
    SOS_LONG_PRESS_MS    = max(500, _env_int("BASIRA_SOS_LONG_PRESS_MS", 2000))
    SOS_DB_PATH          = str(RUNTIME_DIR / "sos.db")   # event history; photos are never stored
    SOS_PHOTO_TIMEOUT    = 3.0    # seconds to wait for a fresh camera frame
    SOS_PHOTO_MAX_AGE    = 2.0    # a buffered frame older than this is not "current"
    SOS_PHOTO_MAX_SIDE   = 1280   # px; keeps the JPEG well under Telegram's 10 MB photo limit
    SOS_RESUME_MAX_AGE   = 120    # after a restart, undelivered events older than this are not sent late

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
