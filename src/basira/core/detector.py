"""
core/detector.py — YOLO detection + danger zone + color + emotion + currency.
Emotion and currency run in background threads to avoid blocking the YOLO loop.
"""

import threading
import time
import cv2
import os
from concurrent.futures import ThreadPoolExecutor
from ..config import Config

# Keep third-party runtime files inside the project so the app can run from
# restricted environments without writing to the user's AppData/home folders.
_RUNTIME_DIR = str(Config.RUNTIME_DIR)
os.environ.setdefault("YOLO_CONFIG_DIR", os.path.join(_RUNTIME_DIR, "ultralytics"))
os.environ.setdefault("MPLCONFIGDIR", os.path.join(_RUNTIME_DIR, "matplotlib"))
os.makedirs(os.environ["YOLO_CONFIG_DIR"], exist_ok=True)
os.makedirs(os.environ["MPLCONFIGDIR"], exist_ok=True)

from ultralytics import YOLO
from ..utils.color_detector import get_dominant_color
from ..utils.emotion_detector import detect_emotion
from ..utils.currency_detector import detect_currency, estimate_denomination


class DetectorThread:
    def __init__(self, streamer, voice):
        self.streamer     = streamer
        self.voice        = voice
        self.latest_boxes = []
        self.lock         = threading.Lock()
        self._running     = False
        self._thread      = None
        self._last_spoken     = {}
        self._last_frame_id   = -1
        self._last_detect_ts  = 0
        self._model           = None
        self._device          = "cpu"
        self._last_danger          = 0
        self._last_currency        = 0
        self._last_currency_scan   = 0   # throttles CV work, not just speech
        self._scene_requested      = False

        # Emotion runs in a background thread — never blocks YOLO loop
        self._emotion_pool    = ThreadPoolExecutor(max_workers=1, thread_name_prefix="emotion")
        self._emotion_busy    = False
        self._latest_emotion  = {}   # object_key -> (en, ar)

        # Currency scan runs in a background thread
        self._currency_pool   = ThreadPoolExecutor(max_workers=1, thread_name_prefix="currency")
        self._currency_busy   = False

    def start(self):
        self._running = True
        self._model   = YOLO(Config.MODEL_PATH)
        if str(Config.MODEL_PATH).endswith(".pt"):
            self._device = self._select_device()
            self._model.to(self._device)
        else:
            # Exported models (NCNN on the Raspberry Pi) run on their own
            # runtime and reject .to(); they are CPU-only here.
            self._device = "cpu"
        print(f"[YOLO] Model loaded: {Config.MODEL_PATH} on {self._device.upper()}")
        self._thread  = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        self._emotion_pool.shutdown(wait=False)
        self._currency_pool.shutdown(wait=False)

    def get_boxes(self):
        with self.lock:
            return list(self.latest_boxes)

    def request_scene_summary(self):
        self._scene_requested = True

    def _select_device(self):
        configured = str(Config.DEVICE).lower().strip()
        if configured in ("", "auto"):
            try:
                import torch
                return "cuda" if torch.cuda.is_available() else "cpu"
            except Exception:
                return "cpu"

        if configured.startswith("cuda"):
            try:
                import torch
                if torch.cuda.is_available():
                    return configured
                print("[YOLO] CUDA requested but unavailable; falling back to CPU")
                return "cpu"
            except Exception:
                print("[YOLO] Could not check CUDA; falling back to CPU")
                return "cpu"

        return configured

    # ── Direction ────────────────────────────────────
    def _direction(self, x_center, frame_w):
        third = frame_w / 3
        if x_center < third:
            return "on your left", "على يسارك"
        elif x_center > 2 * third:
            return "on your right", "على يمينك"
        return "ahead", "أمامك"

    # ── Distance ─────────────────────────────────────
    def _distance(self, label, box_h_px, orig_h, small_h):
        real_h = Config.REAL_HEIGHTS.get(label)
        if not real_h or box_h_px == 0:
            return None
        scaled_h = box_h_px * (orig_h / small_h)
        dist_m   = (real_h * Config.FOCAL_LENGTH) / scaled_h / 100
        # Round to nearest 0.5 m so TTS cache reuses files across frames
        return round(round(dist_m * 2) / 2, 1)

    # ── Danger zone check ─────────────────────────────
    def _check_danger_zone(self, label, x1, y1, x2, y2, frame_w, frame_h, priority):
        box_area   = (x2 - x1) * (y2 - y1)
        frame_area = frame_w * frame_h
        ratio      = box_area / frame_area
        now        = time.time()

        if ratio >= Config.DANGER_ZONE_RATIO and priority in ("danger", "high"):
            if (now - self._last_danger) >= Config.DANGER_COOLDOWN:
                obj_info = Config.OBJECTS.get(label)
                en_name  = obj_info[1] if obj_info else label
                ar_name  = obj_info[2] if obj_info else label
                en_msg = f"Danger! {en_name} is very close, stop immediately"
                ar_msg = f"خطر! {ar_name} قريب جداً، توقف فوراً"
                self.voice.say(en_msg, ar_msg, "danger")
                self._last_danger = now
                return True
        return False

    # ── Scene summary ─────────────────────────────────
    def _speak_scene_summary(self, boxes):
        if not boxes:
            self.voice.say("No objects detected ahead", "لا يوجد عوائق أمامك", "low")
            return

        from collections import Counter
        counts = Counter(b["label"] for b in boxes)
        parts_en, parts_ar = [], []

        for label, count in counts.most_common(5):
            obj = Config.OBJECTS.get(label)
            en_name = obj[1] if obj else label
            ar_name = obj[2] if obj else label
            n = f"{count} " if count > 1 else ""
            parts_en.append(f"{n}{en_name}")
            parts_ar.append(f"{n}{ar_name}")

        self.voice.say("I can see: " + ", ".join(parts_en),
                       "أمامك: " + "، ".join(parts_ar), "medium")

    # ── Main loop ─────────────────────────────────────
    def _run(self):
        while self._running:
            frame, frame_id = self.streamer.get_frame_with_id()
            if frame is None:
                time.sleep(0.02)
                continue

            if frame_id == self._last_frame_id:
                time.sleep(0.01)
                continue

            now = time.time()
            if (now - self._last_detect_ts) < (Config.YOLO_EVERY_N * 0.033):
                time.sleep(0.01)
                continue

            self._last_frame_id  = frame_id
            self._last_detect_ts = now
            orig_h, orig_w = frame.shape[:2]
            sz    = Config.INPUT_SIZE
            small = cv2.resize(frame, (sz, sz))

            try:
                results = self._model(small, verbose=False, imgsz=sz, device=self._device)
            except Exception as e:
                print(f"[YOLO] Error: {e}")
                continue

            boxes = []
            now   = time.time()

            for i, box in enumerate(results[0].boxes.xyxy):
                cls_id = int(results[0].boxes.cls[i])
                label  = results[0].names[cls_id]
                conf   = float(results[0].boxes.conf[i])

                if conf < Config.CONFIDENCE:
                    continue
                if label not in Config.OBJECTS:
                    continue

                priority, en_prefix, ar_prefix, cooldown = Config.OBJECTS[label]
                x1, y1, x2, y2 = [float(v) for v in box]

                sx, sy = orig_w / sz, orig_h / sz
                cx1 = int(x1 * sx); cy1 = int(y1 * sy)
                cx2 = int(x2 * sx); cy2 = int(y2 * sy)

                box_h    = y2 - y1
                x_center = (x1 + x2) / 2
                dist     = self._distance(label, box_h, orig_h, sz)
                dir_en, dir_ar = self._direction(x_center, sz)

                in_danger = self._check_danger_zone(
                    label, cx1, cy1, cx2, cy2, orig_w, orig_h, priority)

                # ── Color detection (fast — stays synchronous) ──
                color_en, color_ar = None, None
                if Config.COLOR_DETECTION and label in Config.COLOR_DESCRIBE_OBJECTS:
                    color_en, color_ar = get_dominant_color(frame, cx1, cy1, cx2, cy2)

                # ── Emotion: read cached result, submit new job if idle ──
                object_key = f"{label}_{dir_en}"
                emotion_en, emotion_ar = self._latest_emotion.get(object_key, (None, None))
                if Config.EMOTION_DETECTION and label == "person" and not self._emotion_busy:
                    self._emotion_busy = True
                    frame_snap = frame.copy()
                    _cx1, _cy1, _cx2, _cy2 = cx1, cy1, cx2, cy2
                    _key = object_key

                    def _on_emotion_done(fut, key=_key):
                        try:
                            self._latest_emotion[key] = fut.result()
                        except Exception:
                            pass
                        self._emotion_busy = False

                    fut = self._emotion_pool.submit(
                        detect_emotion, frame_snap, _cx1, _cy1, _cx2, _cy2)
                    fut.add_done_callback(_on_emotion_done)

                # ── Build announcement ─────────────────
                last = self._last_spoken.get(object_key, 0)
                if not in_danger and (now - last) >= cooldown:
                    # Core phrase — always in prewarm cache → instant playback
                    en_msg = f"{en_prefix}, {dir_en}"
                    ar_msg = f"{ar_prefix}، {dir_ar}"
                    if dist:
                        en_msg += f", {dist} meters"
                        ar_msg += f"، {dist} متر"
                    self.voice.say(en_msg, ar_msg, priority)

                    # Color and emotion as short standalone phrases
                    # (also pre-warmed → instant, never cause a cache miss)
                    if color_en:
                        self.voice.say(f"It's {color_en}", f"لونه {color_ar}", "low")
                    if emotion_en:
                        self.voice.say(f"Looks {emotion_en}", f"يبدو {emotion_ar}", "low")

                    self._last_spoken[object_key] = now

                boxes.append({
                    "label":      label,
                    "conf":       conf,
                    "priority":   priority,
                    "coords":     (cx1, cy1, cx2, cy2),
                    "dist":       dist,
                    "direction":  dir_en,
                    "color_en":   color_en,
                    "emotion_en": emotion_en,
                })

            # ── Currency scan: submit to background thread if idle ──
            # Throttle CV work to every 3 s — contour detection on full frame is CPU-heavy
            if Config.CURRENCY_DETECTION and not self._currency_busy \
                    and (now - self._last_currency_scan) >= 3.0:
                self._currency_busy      = True
                self._last_currency_scan = now
                frame_snap = frame.copy()
                now_snap   = now

                def _currency_task(f=frame_snap, t=now_snap):
                    self._scan_currency_whole_frame(f, t)
                    self._currency_busy = False

                self._currency_pool.submit(_currency_task)

            with self.lock:
                self.latest_boxes = boxes

            if self._scene_requested:
                self._speak_scene_summary(boxes)
                self._scene_requested = False

    def _scan_currency_whole_frame(self, frame, now):
        if (now - self._last_currency) < Config.CURRENCY_COOLDOWN:
            return

        gray    = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        blurred = cv2.GaussianBlur(gray, (5, 5), 0)
        edges   = cv2.Canny(blurred, 50, 150)
        contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

        for cnt in contours:
            if cv2.contourArea(cnt) < 2000:
                continue
            x, y, w, h = cv2.boundingRect(cnt)
            if detect_currency(frame, x, y, x + w, y + h):
                den_en, den_ar = estimate_denomination(frame, x, y, x + w, y + h)
                self.voice.say(den_en, den_ar, "medium")
                self._last_currency = now
                break
