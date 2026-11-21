"""
perception/detector.py — YOLO detection + danger zone + color + emotion + currency + depth.
Emotion, currency and depth run in background threads to avoid blocking the YOLO loop.
"""

import threading
import time
import cv2
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from ..config import Config
from ..speech import phrases
from .alerts import TemporalConfirmer, rank_key

# Keep third-party runtime files inside the project so the app can run from
# restricted environments without writing to the user's AppData/home folders.
from ..inference.detection import scale_box
from ..inference.model_manager import (
    InferenceError, ModelManager, ModelUnavailableError, prepare_ultralytics_environment,
)
prepare_ultralytics_environment(Config.RUNTIME_DIR)

from ..utils.performance_monitor import PerformanceMonitor, format_status
from .color_detector import get_dominant_color
from .emotion_detector import detect_emotion_from_face
from .face_recognizer import FaceRecognizer
from .currency_detector import detect_currency, estimate_denomination
from .depth_estimator import estimate_depth, find_path_obstacle, box_depth
from .distance import estimate_distance, load_calibration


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
        self._calibration     = load_calibration()   # None = no metres are ever spoken
        self._confirmer       = TemporalConfirmer(
            Config.ALERT_CONFIRM_WINDOW, Config.ALERT_CONFIRM_REQUIRED, Config.ALERT_INSTANT_CONFIDENCE)
        self.recent_alerts    = deque(maxlen=50)     # what was said, for the status API
        self._started_at      = time.monotonic()
        self._last_tick       = self._started_at
        self._camera_down     = False
        self._camera_warned_at = 0.0
        self._camera_stalls   = 0          # periods with no frames for CAMERA_STALL_SECONDS
        self._loop_failures   = 0
        self._models          = ModelManager(
            input_size=Config.INPUT_SIZE,
            device=Config.DEVICE,
            threads=Config.INFERENCE_THREADS,
            warmup_runs=Config.MODEL_WARMUP_RUNS,
            max_consecutive_failures=Config.MAX_INFERENCE_FAILURES,
            inference_timeout_ms=Config.INFERENCE_TIMEOUT_MS,
        )
        self._monitor         = PerformanceMonitor(
            enabled=Config.PERFORMANCE_LOGGING,
            log_interval=Config.PERFORMANCE_LOG_INTERVAL,
            thermal_soft_limit=Config.THERMAL_SOFT_LIMIT,
        )
        self._unhealthy_announced = False
        self._capture_ref     = (time.monotonic(), 0)   # for capture FPS in status logs
        self._capture_fps     = 0.0
        self._active_objects  = set()    # labels kept in results (display, scene summary)
        self._spoken_objects  = set()    # labels announced automatically
        self._class_filter    = None
        self._last_danger          = 0     # any danger alert (global minimum gap)
        self._last_danger_by_key   = {}    # (label, direction) -> last danger alert
        self._last_currency        = 0
        self._last_currency_scan   = 0   # throttles CV work, not just speech
        self._scene_requested      = False

        # One face crop is shared between identity and optional emotion work.
        self._emotion_pool    = ThreadPoolExecutor(max_workers=1, thread_name_prefix="face")
        self._emotion_busy    = False
        self._latest_emotion  = {}   # object_key -> (en, ar, when)
        self._latest_identity = {}   # object_key -> (English name, Arabic name, when)
        self._face_recognizer = FaceRecognizer()
        self._last_face_spoken = {}  # name -> timestamp

        # Currency scan runs in a background thread
        self._currency_pool   = ThreadPoolExecutor(max_workers=1, thread_name_prefix="currency")
        self._currency_busy   = False

        # Depth (MiDaS) runs in a background thread, about once per DEPTH_INTERVAL
        self._depth_pool      = ThreadPoolExecutor(max_workers=1, thread_name_prefix="depth")
        self._depth_busy      = False
        self._depth_lock      = threading.Lock()
        self._depth_map       = None   # relative inverse depth, bigger = closer
        self._depth_ts        = 0      # when the current map was produced
        self._depth_checked_ts = 0     # last map the obstacle check ran on
        self._last_depth_run  = 0
        self._depth_scale     = None   # metres * relative depth, learned from YOLO heights
        self._obstacle_hits   = 0
        self._last_obstacle   = 0

    def start(self):
        # Format-aware load (.pt / .onnx / NCNN dir / .tflite). Raises
        # ModelUnavailableError when neither the model nor the fallback can run.
        fallback = Config.FALLBACK_MODEL_PATH if Config.ENABLE_MODEL_FALLBACK else None
        info = self._models.load(Config.MODEL_PATH, Config.MODEL_BACKEND, fallback)
        self._running = True
        self._active_objects, self._spoken_objects = self._select_active_objects()
        self._class_filter = self._select_class_filter()
        self._warn_unsupported_labels()
        if info.is_fallback:
            print(f"[YOLO] WARNING: running FALLBACK model {info.path} "
                  f"because {Config.MODEL_PATH} failed: {info.primary_error}")
        print(f"[YOLO] Model loaded: {info.path} ({info.format}, {info.input_size}px) "
              f"on {info.device.upper()}")
        print(f"[YOLO] Configured objects: {len(Config.OBJECTS)}")
        print(f"[YOLO] Active model classes: {len(self._class_filter or [])}")
        self._thread  = threading.Thread(target=self._run, daemon=True, name="detector")
        self._thread.start()

    def stop(self):
        self._running = False
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=3.0)
        self._emotion_pool.shutdown(wait=False)
        self._currency_pool.shutdown(wait=False)
        self._depth_pool.shutdown(wait=False)

    @property
    def still_running(self):
        """True if stop() gave up waiting, e.g. the thread is inside a model load."""
        return self._thread is not None and self._thread.is_alive()

    @property
    def alive(self):
        """False if the thread died or is stuck, say in a hung inference call."""
        return (self._thread is not None and self._thread.is_alive()
                and time.monotonic() - self._last_tick < Config.DETECTOR_HANG_SECONDS)

    def reload_faces(self):
        self._face_recognizer.reload_database()

    def get_boxes(self):
        with self.lock:
            return list(self.latest_boxes)

    def request_scene_summary(self):
        self._scene_requested = True

    @property
    def detection_healthy(self):
        return self._running and self._models.healthy

    def status(self):
        """Edge runtime snapshot (model, FPS, latency, CPU, RAM, temperature)."""
        info = self._models.info
        voice_state = "MUTED" if getattr(self.voice, "_muted", False) else (
            "ACTIVE" if getattr(self.voice, "_running", False) else "STOPPED")
        counters = getattr(self.streamer, "capture_counters", None)
        capture = counters() if callable(counters) else {"capture_failures": None, "camera_reconnects": None}
        return self._monitor.snapshot(
            **capture,
            camera_stalls=self._camera_stalls,
            model=info.model_name if info else None,
            backend=info.format if info else None,
            input_size=info.input_size if info else None,
            fallback_active=bool(info and info.is_fallback),
            camera="CONNECTED" if getattr(self.streamer, "connected", False) else "DISCONNECTED",
            capture_fps=self._capture_fps,
            consecutive_failures=self._models.consecutive_failures,
            detection_state="ACTIVE" if self.detection_healthy else "UNAVAILABLE",
            voice_state=voice_state,
            distance_mode="metric" if self._calibration else "direction only",
        )

    def _update_capture_fps(self, frame_id):
        t0, id0 = self._capture_ref
        now = time.monotonic()
        if now - t0 >= 2.0:
            self._capture_fps = (frame_id - id0) / (now - t0)
            self._capture_ref = (now, frame_id)

    def _handle_unhealthy(self):
        """Repeated inference failures: switch to the fallback model once, otherwise tell
        the user that obstacle warnings are off instead of failing silently."""
        if self._models.healthy:
            return
        if self._models.try_restore_fallback():
            self._class_filter = self._select_class_filter()
            return
        if not self._unhealthy_announced:
            print(f"[YOLO] Detection UNAVAILABLE after {self._models.consecutive_failures} "
                  f"consecutive failures: {self._models.last_error}")
            self.voice.say(*phrases.DETECTION_DOWN, "danger")
            self._unhealthy_announced = True

    def _warn_unsupported_labels(self):
        """Say which configured objects this model cannot produce, instead of implying it can."""
        missing = sorted(set(Config.OBJECTS) - set(self._models.names.values()))
        if missing:
            print(f"[YOLO] Not detectable with this model (no such class): {', '.join(missing)}")

    def _check_camera(self, frame_ts):
        """Tell the user when obstacle warnings stop because no frames arrive. Without this a
        dead camera is indistinguishable from an empty path."""
        now = time.monotonic()
        last_frame = frame_ts or self._started_at
        if getattr(self.streamer, "finished", False):
            return
        if now - last_frame > Config.CAMERA_STALL_SECONDS:
            if now - self._camera_warned_at >= Config.CAMERA_WARNING_REPEAT:
                print("[Camera] No frames: obstacle warnings have stopped "
                      f"({getattr(self.streamer, 'last_error', None)})")
                self.voice.say(*phrases.CAMERA_DOWN, "danger")
                self._camera_warned_at = now
            if not self._camera_down:
                self._camera_stalls += 1        # one episode, however long it lasts
            self._camera_down = True
        elif self._camera_down:
            print("[Camera] Frames are back")
            self.voice.say(*phrases.CAMERA_UP, "high")
            self._camera_down = False
            self._camera_warned_at = 0.0

    def _select_active_objects(self):
        """Returns (labels detected, labels spoken automatically). Low-latency mode keeps
        everyday objects out of the automatic alerts, but they still appear on the display
        and in the on-demand scene summary."""
        requested = Config.DETECT_OBJECTS.lower()
        if requested in ("all", "*"):
            return set(Config.OBJECTS), set(Config.OBJECTS)
        if requested:
            aliases = {
                "motorbike": "motorcycle",
                "traffic_light": "traffic light",
                "stop_sign": "stop sign",
                "parking_meter": "parking meter",
                "fire_hydrant": "fire hydrant",
                "sports_ball": "sports ball",
                "potted_plant": "potted plant",
                "cell_phone": "cell phone",
                "dining_table": "dining table",
                "wine_glass": "wine glass",
                "hot_dog": "hot dog",
            }
            labels = {
                aliases.get(label.strip(), label.strip())
                for label in requested.split(",")
                if label.strip()
            }
            unknown = sorted(labels - set(Config.OBJECTS))
            if unknown:
                print(f"[YOLO] Ignoring unknown BASIRA_DETECT_OBJECTS: {', '.join(unknown)}")
            labels &= set(Config.OBJECTS)
            if labels:
                return labels, labels

        if Config.LOW_LATENCY:
            return set(Config.OBJECTS), {
                label for label, (priority, _, _, _) in Config.OBJECTS.items()
                if priority in ("danger", "high", "medium")
            }
        return set(Config.OBJECTS), set(Config.OBJECTS)

    def _select_class_filter(self):
        id_to_name = self._models.names
        classes = [
            int(cls_id)
            for cls_id, name in id_to_name.items()
            if name in self._active_objects
        ]
        return classes or None

    # ── Direction ────────────────────────────────────
    def _direction(self, x_center, frame_w):
        third = frame_w / 3
        if x_center < third:
            return phrases.DIRECTIONS[0]
        elif x_center > 2 * third:
            return phrases.DIRECTIONS[2]
        return phrases.DIRECTIONS[1]

    # ── Distance ─────────────────────────────────────
    def _distance(self, label, box_frac, depth_map=None):
        """Metres, or None. `box_frac` is (x1, y1, x2, y2) in frame fractions. Without a
        validated camera calibration this is always None: a wrong number is worse than none."""
        if self._calibration is None:
            return None
        # A box touching the top/bottom edge is cut off, so its pixel height lies.
        truncated = box_frac[1] <= 0.01 or box_frac[3] >= 0.99
        dist_m = estimate_distance(label, box_frac[3] - box_frac[1], truncated, self._calibration)
        if depth_map is not None and Config.DEPTH_METRIC_FUSION:
            dist_m = self._fuse_with_depth(dist_m, depth_map, box_frac)
            if dist_m is not None:
                dist_m = round(round(dist_m * 2) / 2, 1)
        return dist_m

    def _fuse_with_depth(self, height_m, depth_map, box_frac):
        """
        MiDaS depth is relative, so it is scaled to metres using objects whose
        height-based distance is trusted. That scale then also gives distances for
        boxes cut off by the frame edge or classes without a known height.
        """
        disparity = box_depth(depth_map, *box_frac)
        if disparity is None:
            return height_m

        # A box touching the top/bottom edge is cut off, so its pixel height lies.
        truncated = box_frac[1] <= 0.01 or box_frac[3] >= 0.99
        if height_m is not None and not truncated:
            sample = height_m * disparity
            self._depth_scale = sample if self._depth_scale is None \
                else 0.8 * self._depth_scale + 0.2 * sample

        if self._depth_scale is None:
            return None if truncated else height_m
        depth_m = min(max(self._depth_scale / disparity, 0.3), 15.0)
        if height_m is None or truncated:
            return depth_m
        w = Config.DEPTH_FUSION_WEIGHT
        return (1 - w) * height_m + w * depth_m

    # ── Depth: background estimation + walking-path obstacles ──
    def _submit_depth(self, frame, now):
        if self._depth_busy or (now - self._last_depth_run) < Config.DEPTH_INTERVAL:
            return
        self._depth_busy     = True
        self._last_depth_run = now
        # Downscale here: cheaper than copying a full Pi camera frame into the worker
        snap = cv2.resize(frame, (256, 256), interpolation=cv2.INTER_AREA)

        def _depth_task(f=snap):
            try:
                depth = estimate_depth(f)
                if depth is not None:
                    with self._depth_lock:
                        self._depth_map = depth
                        self._depth_ts  = time.time()
            except Exception as e:
                print(f"[Depth] Error: {e}")
            finally:
                self._depth_busy = False

        self._depth_pool.submit(_depth_task)

    def _current_depth(self, now):
        """Latest depth map, or None if it is too old to match the current frame."""
        with self._depth_lock:
            if self._depth_map is None or (now - self._depth_ts) > 2.5 * Config.DEPTH_INTERVAL:
                return None, 0
            return self._depth_map, self._depth_ts

    def _check_path_obstacle(self, depth_map, depth_ts, boxes, frame_w, frame_h, now):
        if depth_map is None or depth_ts == self._depth_checked_ts:
            return
        self._depth_checked_ts = depth_ts

        found = find_path_obstacle(depth_map, Config.DEPTH_NEAR_THRESHOLD)
        if found is None:
            self._obstacle_hits = 0
            return
        self._obstacle_hits += 1
        if self._obstacle_hits < Config.DEPTH_CONFIRM_RUNS:
            return
        if (now - self._last_obstacle) < Config.DEPTH_OBSTACLE_COOLDOWN:
            return

        col, (fx1, fy1, fx2, fy2) = found
        # YOLO already names whatever covers this cell — don't repeat it as "obstacle"
        px, py = (fx1 + fx2) / 2 * frame_w, (fy1 + fy2) / 2 * frame_h
        for b in boxes:
            bx1, by1, bx2, by2 = b["coords"]
            if bx1 <= px <= bx2 and by1 <= py <= by2:
                return

        en_msg, ar_msg = phrases.obstacle_phrase(phrases.DIRECTIONS[col])
        self._say(en_msg, ar_msg, "high", "obstacle", phrases.DIRECTIONS[col][0])
        self._last_obstacle = now

    # ── Danger zone check ─────────────────────────────
    def _check_danger_zone(self, label, x1, y1, x2, y2, frame_w, frame_h, priority, direction=None):
        """Speak "Danger! <object> is very close" when the box fills its class's share of the
        frame. Each hazard (label + direction) has its own cooldown, so a second close hazard is
        not hidden behind the first one; a short global gap keeps two alerts from overlapping."""
        threshold = Config.DANGER_ZONE_RATIOS.get(priority)
        if threshold is None:
            return False
        ratio = (x2 - x1) * (y2 - y1) / (frame_w * frame_h)
        if ratio < threshold:
            return False
        now = time.time()
        key = (label, direction)
        if (now - self._last_danger_by_key.get(key, 0)) < Config.DANGER_COOLDOWN:
            return False
        if (now - self._last_danger) < Config.DANGER_MIN_GAP:
            return False
        en_msg, ar_msg = phrases.danger_phrase(label)
        self._say(en_msg, ar_msg, "danger", label, "very close")
        self._last_danger = now
        self._last_danger_by_key[key] = now
        return True

    def _say(self, en_msg, ar_msg, priority, label, where):
        self.voice.say(en_msg, ar_msg, priority)
        self.recent_alerts.append({"time": time.time(), "label": label, "where": where,
                                   "priority": priority, "text": en_msg})

    # ── Scene summary ─────────────────────────────────
    def _speak_scene_summary(self, boxes):
        if not boxes:
            self.voice.say(*phrases.NOTHING_AHEAD, "low")
            return

        counts = Counter(b["label"] for b in boxes)
        parts_en, parts_ar = [], []

        for label, count in counts.most_common(5):
            en_name, ar_name = phrases.spoken_name(label)
            n = f"{count} " if count > 1 else ""
            parts_en.append(f"{n}{en_name}")
            parts_ar.append(f"{n}{ar_name}")

        self.voice.say("I can see: " + ", ".join(parts_en),
                       "أمامك: " + "، ".join(parts_ar), "medium")

    # ── Main loop ─────────────────────────────────────
    def _run(self):
        while self._running:
            try:
                self._tick()
                self._loop_failures = 0
            except Exception as e:
                # One bad frame must not end obstacle warnings for the rest of the walk.
                self._loop_failures += 1
                print(f"[YOLO] Loop error: {type(e).__name__}: {e}")
                if self._loop_failures >= Config.MAX_INFERENCE_FAILURES and not self._unhealthy_announced:
                    self.voice.say(*phrases.DETECTION_DOWN, "danger")
                    self._unhealthy_announced = True
                time.sleep(0.05)

    def _tick(self):
        self._last_tick = time.monotonic()
        # The detector never draws on the frame, so it can share the streamer's array.
        frame, frame_id, frame_ts = self.streamer.get_latest(copy=False)
        self._check_camera(frame_ts)
        if frame is None:
            time.sleep(0.02)
            return

        if frame_id == self._last_frame_id:
            time.sleep(0.01)
            return

        now = time.time()
        interval = Config.INFERENCE_INTERVAL
        if self._monitor.thermal_state() == "hot":
            interval = max(2 * interval, 0.25)   # back off instead of hitting the firmware throttle
        if (now - self._last_detect_ts) < interval:
            time.sleep(0.01)
            return

        self._last_frame_id  = frame_id
        self._last_detect_ts = now
        self._update_capture_fps(frame_id)
        self._process_frame(frame, frame_id, frame_ts)

    def _process_frame(self, frame, frame_id, frame_ts):
        orig_h, orig_w = frame.shape[:2]
        sz    = self._models.input_size
        # Squashing beats letterboxing at 224-320 px on 4:3 frames: no input pixels are spent
        # on padding (measured, see docs/performance_report.md). Re-measure for 16:9 capture.
        small = cv2.resize(frame, (sz, sz))

        try:
            result = self._models.predict(
                small,
                conf=Config.CONFIDENCE,
                classes=self._class_filter,
                max_det=Config.MAX_DETECTIONS,
            )
        except (InferenceError, ModelUnavailableError) as e:
            print(f"[YOLO] Error: {e}")
            self._monitor.record_failure()
            self._handle_unhealthy()
            return

        # Never announce from an old frame (slow inference, stalled stream).
        frame_age_ms = (time.monotonic() - frame_ts) * 1000
        stale = result.extra.get("stale", False) or frame_age_ms > Config.MAX_FRAME_AGE * 1000
        alerts_allowed = not stale
        self._monitor.record_inference(frame_id, result.total_ms, frame_age_ms, stale)
        if not self._models.healthy:
            self._handle_unhealthy()
        elif self._unhealthy_announced:
            print("[YOLO] Detection recovered")
            self.voice.say(*phrases.DETECTION_UP, "high")
            self._unhealthy_announced = False
        if self._monitor.log_due():
            print(format_status(self.status()))

        boxes = []
        now   = time.time()

        depth_map, depth_ts = None, 0
        if Config.DEPTH_ESTIMATION:
            self._submit_depth(frame, now)
            depth_map, depth_ts = self._current_depth(now)

        detections = [replace(d, bbox_xyxy=scale_box(d.bbox_xyxy, (sz, sz), (orig_w, orig_h)))
                      for d in result.detections
                      if d.confidence >= Config.CONFIDENCE and d.label in self._active_objects]

        def urgency(det):
            x1, y1, x2, y2 = det.bbox_xyxy
            area = (x2 - x1) * (y2 - y1) / (orig_w * orig_h)
            return rank_key(Config.OBJECTS[det.label][0], (x1 + x2) / 2 / orig_w, area)

        detections.sort(key=urgency)

        seen = {}
        for det in detections:
            key = (det.label, self._direction(det.x_center, orig_w)[0])
            seen[key] = max(det.confidence, seen.get(key, 0.0))
        confirmed = self._confirmer.update(seen)

        for det in detections:
            label  = det.label
            conf   = det.confidence

            priority, _, _, cooldown = Config.OBJECTS[label]
            x1, y1, x2, y2 = det.bbox_xyxy
            cx1, cy1, cx2, cy2 = int(x1), int(y1), int(x2), int(y2)

            direction = self._direction(det.x_center, orig_w)
            dir_en    = direction[0]
            dist      = self._distance(label, (x1 / orig_w, y1 / orig_h, x2 / orig_w, y2 / orig_h), depth_map)

            spoken = alerts_allowed and label in self._spoken_objects and (label, dir_en) in confirmed
            in_danger = spoken and self._check_danger_zone(
                label, cx1, cy1, cx2, cy2, orig_w, orig_h, priority, dir_en)

            # ── Color detection (fast — stays synchronous) ──
            color_en, color_ar = None, None
            if Config.COLOR_DETECTION and label in Config.COLOR_DESCRIBE_OBJECTS:
                color_en, color_ar = get_dominant_color(frame, cx1, cy1, cx2, cy2)

            # ── One YuNet crop supplies identity and optional emotion ──
            object_key = f"{label}_{dir_en}"
            emotion_en, emotion_ar = self._fresh(self._latest_emotion, object_key, now)
            name_en, name_ar = self._fresh(self._latest_identity, object_key, now)
            if (Config.FACE_RECOGNITION or Config.EMOTION_DETECTION) \
                    and label == "person" and not self._emotion_busy:
                self._submit_face(frame, cx1, cy1, cx2, cy2, object_key)

            # ── Build announcement ─────────────────
            if in_danger:
                self._last_spoken[object_key] = now     # the danger alert already covered it
            last = self._last_spoken.get(object_key, 0)
            if spoken and not in_danger and (now - last) >= cooldown:
                # Core phrase — always in prewarm cache → instant playback
                if label == "person":
                    # Do not substitute a near match: unknown faces stay anonymous.
                    en_msg, ar_msg = phrases.person_phrase(direction, dist, name_en, name_ar)
                else:
                    en_msg, ar_msg = phrases.object_phrase(label, direction, dist)
                face_recent = bool(name_en) and (
                    now - self._last_face_spoken.get(name_en, 0) < Config.FACE_ANNOUNCEMENT_COOLDOWN)
                if not face_recent:
                    self._say(en_msg, ar_msg, priority, label, dir_en)
                    if name_en:
                        self._last_face_spoken[name_en] = now

                # Color and emotion as short standalone phrases
                # (also pre-warmed → instant, never cause a cache miss)
                if color_en:
                    self.voice.say(f"It's {color_en}", f"لونه {color_ar}", "low")
                if emotion_en and not face_recent:
                    en_subject = f"{name_en}, looks" if name_en else "Looks"
                    ar_subject = f"{name_ar} يبدو" if name_ar else "يبدو"
                    self.voice.say(f"{en_subject} {emotion_en}",
                                   f"{ar_subject} {emotion_ar}", "low")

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
                "name_en":    name_en,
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
                try:
                    self._scan_currency_whole_frame(f, t)
                finally:
                    self._currency_busy = False

            self._currency_pool.submit(_currency_task)

        if Config.DEPTH_ESTIMATION:
            if alerts_allowed:
                self._check_path_obstacle(depth_map, depth_ts, boxes, orig_w, orig_h, now)

        with self.lock:
            self.latest_boxes = boxes

        if self._scene_requested and alerts_allowed:
            self._speak_scene_summary(boxes)
            self._scene_requested = False

    @staticmethod
    def _fresh(store, key, now):
        """(en, ar) from a face result that is recent enough to still describe this person.
        Results are keyed by direction, so an old one would name whoever stands there next."""
        entry = store.get(key)
        if entry is None or now - entry[2] > Config.FACE_IDENTITY_TTL:
            return None, None
        return entry[0], entry[1]

    def _submit_face(self, frame, left, top, right, bottom, key):
        self._emotion_busy = True
        snapshot = frame.copy()

        def _face_task():
            roi = self._face_recognizer.upper_person_region(snapshot, left, top, right, bottom)
            if roi is None:
                return None, None, None, None
            match, aligned = self._face_recognizer.recognise(roi)
            emotion = (detect_emotion_from_face(aligned)
                       if Config.EMOTION_DETECTION and aligned is not None
                       else (None, None))
            if match is None:
                return None, None, *emotion
            return match.name_en, match.name_ar, *emotion

        def _on_face_done(fut):
            try:
                identity_en, identity_ar, detected_en, detected_ar = fut.result()
                done_at = time.time()
                self._latest_identity[key] = (identity_en, identity_ar, done_at)
                self._latest_emotion[key] = (detected_en, detected_ar, done_at)
            except Exception as e:
                print(f"[Face] Error: {e}")
            self._emotion_busy = False

        self._emotion_pool.submit(_face_task).add_done_callback(_on_face_done)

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
