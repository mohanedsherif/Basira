"""
perception/detector.py — YOLO detection + danger zone + color + emotion + currency + depth.
Emotion, currency and depth run in background threads to avoid blocking the YOLO loop.
"""

import threading
import time
import cv2
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from ..config import Config
from ..speech import phrases
from ..speech.voice import COMPLETED, DUPLICATE, QUEUED, SPOKEN, STARTED, delivery_status
from ..camera.frames import camera_state
from .alerts import PRIORITY_RANK, rank_key
from .alert_policy import APPROACH, CLOSE, DESCRIBE, IDENTITY, AlertParams, AlertPolicy, Announcement
from .hazard_specialist import HazardSpecialist
from .tracking import ObjectTracker, merge_cross_class_duplicates

# Keep third-party runtime files inside the project so the app can run from
# restricted environments without writing to the user's AppData/home folders.
from ..inference.detection import model_identity, runtime_predict, scale_box
from ..inference.model_manager import (
    InferenceError, ModelManager, ModelUnavailableError, prepare_ultralytics_environment,
)
prepare_ultralytics_environment(Config.RUNTIME_DIR)

from ..utils.performance_monitor import PerformanceMonitor, format_status
from ..utils.threads import lower_thread_priority
from .color_detector import get_dominant_color
from .clothing_color import ClothingColorTracker, describe_clothing, illuminant_gains, scene_brightness
from .emotion_detector import detect_emotion_from_face
from .face_recognizer import FaceRecognizer
from .face_identity import NO_FACE, FaceEvalLog, FaceIdentityAssociator, FaceObservation, plan_people
from .currency_detector import detect_currency, estimate_denomination
from .depth_estimator import estimate_depth, find_path_obstacle, box_depth
from .distance import (estimate_distance, load_calibration, metres_status, model_distance,
                       spec_focal_ratio, spoken_distance_model)


@dataclass(frozen=True)
class DepthResult:
    """One MiDaS map and the frame it was computed from. Everything the obstacle check compares
    with the map comes from that same frame: never from a later frame's YOLO boxes."""
    depth: object            # relative inverse depth, bigger = closer, no units
    frame_id: int
    frame_ts: float          # monotonic capture time of the source frame
    boxes: tuple             # COCO boxes of the source frame, (x1, y1, x2, y2) in frame fractions
    submitted: float         # monotonic
    finished: float          # monotonic
    processing_ms: float

    def age(self, now):
        return now - self.frame_ts


class DetectorThread:
    GAP_REPORT_S = 1.0      # processed frames further apart than this are recorded with their cause
    FACE_NICE = 5           # face recognition yields the CPU to detection (Linux, per thread)

    def __init__(self, streamer, voice):
        self.streamer     = streamer
        self.voice        = voice
        self.latest_boxes = []
        # The frame the latest boxes were computed on, for the optional live preview (GET
        # /preview): (frame, frame_id, boxes, frame_info). A reference, never a copy: published
        # frames own their memory and are read-only (camera/frames.py, ownership contract), and
        # the boxes list is never modified after it is published. Costs one retained frame and
        # no work on the detection path.
        self._preview_source = None
        self.lock         = threading.Lock()
        self._running     = False
        self._thread      = None
        self._last_spoken     = {}
        self._last_frame_id   = -1
        # Monotonic: with the wall clock, a correction backwards (the Pi sets its clock from the
        # network after boot) stopped detection until the clock had caught up again.
        self._last_detect_ts  = float("-inf")
        self._last_processed  = None                 # (monotonic, still captures, failures) then
        self._long_gaps       = deque(maxlen=20)     # long gaps between processed frames, with cause
        self._recent_gaps     = deque(maxlen=600)    # (monotonic, gap s) of recent frames
        self._calibration     = load_calibration()   # None = no metres are ever spoken
        self._calibration_checked = False            # sensor area compared with the camera's
        self._calibration_warned  = False            # "no model recorded" printed once
        # {label: effective height m}; {} = none. Unverified on the glasses: opt-in only, and
        # never after a failed on-device check (perception/distance.py: spoken_distance_model).
        self._distance_model  = {} if self._calibration else spoken_distance_model()
        self._tracker         = ObjectTracker(
            lambda label: Config.OBJECTS.get(label, ("low",))[0],
            Config.ALERT_CONFIRM_WINDOW, Config.ALERT_CONFIRM_REQUIRED, Config.ALERT_INSTANT_CONFIDENCE)
        # Separate tracker for the hazard specialist: it runs on every Nth frame only, so its
        # confirmation counts its own runs. Its ids are "H1", "H2"...
        self._hazard_tracker  = ObjectTracker(
            lambda label: Config.OBJECTS.get(label, ("low",))[0],
            Config.ALERT_CONFIRM_WINDOW, Config.ALERT_CONFIRM_REQUIRED, Config.ALERT_INSTANT_CONFIDENCE,
            id_prefix="H")
        self._hazard          = None
        self._hazard_load_error = None
        # Event-based alert state per tracked object (one policy per tracker: ids differ)
        self._policy          = self._new_policy()
        self._hazard_policy   = self._new_policy()
        self._last_danger_mono = {}       # label -> monotonic time of its last close-range alert
        self.last_frame_info  = None                 # timings of the last processed frame
        # What was queued for speech, for the status API. "status" says whether it was heard.
        self.recent_alerts    = deque(maxlen=50)
        # What the voice threads report about those alerts; applied by the detector thread only
        # (_settle_announcements), so the alert state needs no lock and speech never waits for it.
        self._outcomes        = deque()    # (announcement, outcome or STARTED, monotonic time)
        self._in_flight       = {}         # sentence -> the announcement carrying it
        self._frame_ts        = None       # capture time of the frame being processed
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
        self._scene_requested_at   = 0.0     # monotonic time of the pending request
        self._scene_english        = False   # the voice assistant asked: answer in English only
        # The last summary actually spoken, for the voice assistant to show in the app.
        # summary_count only grows, so a caller can tell a new summary from an old one.
        self.summary_count         = 0
        self.last_summary          = None

        # One face crop is shared between identity and optional emotion work. Results belong to
        # a person TRACK (perception/face_identity.py), never to a direction.
        self._emotion_pool    = ThreadPoolExecutor(max_workers=1, thread_name_prefix="face",
                                                   initializer=lower_thread_priority, initargs=(self.FACE_NICE,))
        self._emotion_busy    = False
        self._faces           = FaceIdentityAssociator(
            Config.FACE_CONFIRM_REQUIRED, Config.FACE_CONFIRM_WINDOW, Config.FACE_RESULT_MAX_AGE,
            recheck_confirmed=Config.FACE_RECHECK_SECONDS, reassign_gap=Config.FACE_REASSIGN_GAP,
            announce_cooldown=Config.FACE_ANNOUNCEMENT_COOLDOWN, announce_retry=Config.FACE_ANNOUNCEMENT_RETRY)
        if Config.FACE_RECOGNITION and Config.FACE_EVAL_LOG:
            self._faces.on_event = FaceEvalLog(Path(Config.RUNTIME_DIR) / "face_eval")
        self._face_clear      = set()   # person tracks of this frame whose face crop is unshared
        self._face_recognizer = FaceRecognizer()

        # Clothing colour of people (prototype, Config.CLOTHING_COLOR_ENABLED)
        self._clothing        = {}   # track id -> ClothingColorTracker
        self._clothing_said   = {}   # (upper, lower) -> monotonic time it was last said

        # Currency scan runs in a background thread
        self._currency_pool   = ThreadPoolExecutor(max_workers=1, thread_name_prefix="currency")
        self._currency_busy   = False

        # Depth (MiDaS) runs in a background thread, about once per DEPTH_INTERVAL
        self._depth_pool      = ThreadPoolExecutor(max_workers=1, thread_name_prefix="depth")
        self._depth_busy      = False
        self._depth_lock      = threading.Lock()
        self._depth_result    = None   # DepthResult: map + source frame, see _current_depth
        self._depth_checked_id = None  # source frame id of the last map the obstacle check used
        self._last_depth_run  = float("-inf")   # monotonic
        self._depth_stats     = {"submitted": 0, "completed": 0, "failed": 0, "skipped_busy": 0,
                                 "rejected_stale": 0, "checked": 0, "obstacle_spoken": 0}
        self._depth_processing_ms = deque(maxlen=200)
        self._depth_age_ms    = deque(maxlen=200)    # source-frame age when the map was used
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
        self._load_hazard_specialist()
        self._warn_unsupported_labels()
        if Config.FACE_RECOGNITION:
            self._warm_faces()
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
        self._prepare_names()

    def _warm_faces(self):
        """Load YuNet/SFace on the face worker now, not inside the first recognition (whose result
        then came back too old to use), and have the enrolled names synthesised before they are
        needed."""
        self._emotion_busy = True

        def task():
            try:
                if self._face_recognizer.available:
                    self._prepare_names()
                else:
                    print(f"[Face] Recognition unavailable: {self._face_recognizer.unavailable_reason}")
            except Exception as e:
                print(f"[Face] Warm-up failed: {type(e).__name__}: {e}")
            finally:
                self._emotion_busy = False

        self._emotion_pool.submit(task)

    def _prepare_names(self):
        prepare = getattr(self.voice, "prepare_names", None)
        names = getattr(self._face_recognizer, "enrolled_names", None)
        if Config.FACE_RECOGNITION and prepare and names:
            prepare(names())

    def get_boxes(self):
        with self.lock:
            return list(self.latest_boxes)

    def preview_source(self):
        """(frame, frame_id, objects, frame_info) of the last processed frame, or None. The boxes
        belong to exactly this frame. The frame is shared, read-only: callers must not modify it."""
        with self.lock:
            source = self._preview_source
        if source is None:
            return None
        frame, frame_id, boxes, info = source
        return frame, frame_id, [self.object_view(b) for b in boxes], dict(info or {})

    @staticmethod
    def object_view(b):
        """One box as the app sees it (diagnostics and preview use the same shape)."""
        return {
            "label": b["label"], "confidence": round(float(b["conf"]), 3),
            "bbox": list(b["coords"]), "track_id": b.get("track_id"),
            "confirmed": bool(b.get("confirmed")), "direction": b.get("direction"),
            "priority": b.get("priority"), "source": b.get("source", "coco"),
            "status": b.get("status", "supported"),
        }

    def request_scene_summary(self, english_only=False):
        """english_only: the voice assistant asked, and it always answers in English, whatever
        Config.LANGUAGE (which keeps controlling the automatic alerts and the summary button)."""
        if english_only:
            self._scene_english = True
        reason = self._scene_unavailable_reason()
        if reason:
            self._answer_scene_unavailable(reason)       # at once, not after a silent wait
            return
        if not self._scene_requested:
            self._scene_requested_at = time.monotonic()
        self._scene_requested = True

    def _scene_unavailable_reason(self):
        """Why no honest summary can be given now, or None. A dead camera or detector must
        never look like an empty scene."""
        if not self._running:
            return "detector not running"
        if self._camera_down:
            return "camera lost"
        if self._unhealthy_announced or not getattr(self._models, "healthy", True):
            return "obstacle detection not working"
        return None

    def _answer_scene_unavailable(self, reason):
        english_only, self._scene_english = self._scene_english, False
        self._scene_requested = False
        print(f"[Summary] Not available: {reason}")
        en_text, ar_text = phrases.SCENE_UNAVAILABLE
        self.voice.say(en_text, None if english_only else ar_text, "high")
        self.last_summary = {"time": time.time(), "text": en_text, "ok": False, "reason": reason}
        self.summary_count += 1

    @property
    def detection_healthy(self):
        return self._running and self._models.healthy

    def status(self, system_max_age=2.0):
        """Edge runtime snapshot (model, FPS, latency, CPU, RAM, temperature). `system_max_age`: the
        detector thread passes infinity, so it never waits for a temperature or throttling probe."""
        info = self._models.info
        voice_state = "MUTED" if getattr(self.voice, "_muted", False) else (
            "ACTIVE" if getattr(self.voice, "_running", False) else "STOPPED")
        counters = getattr(self.streamer, "capture_counters", None)
        capture = counters() if callable(counters) else {"capture_failures": None, "camera_reconnects": None}
        return self._monitor.snapshot(
            system_max_age=system_max_age,
            **capture,
            camera_stalls=self._camera_stalls,
            model=info.model_name if info else None,
            backend=info.format if info else None,
            input_size=info.input_size if info else None,
            fallback_active=bool(info and info.is_fallback),
            camera="CONNECTED" if camera_state(self.streamer)["connected"] else "DISCONNECTED",
            capture_fps=self._capture_fps,
            consecutive_failures=self._models.consecutive_failures,
            detection_state="ACTIVE" if self.detection_healthy else "UNAVAILABLE",
            voice_state=voice_state,
            distance_mode=self._distance_mode(),
        )

    def diagnostics(self):
        """Everything the demonstration view shows, from live state only: where frames come
        from, which models run, every object of the last processed frame (with track id and
        whether it is supported or experimental), recent alerts with the rule that fired, and
        measured performance. Nothing here is estimated or simulated."""
        from ..camera.sources import source_mode
        status = self.status()
        info = self._models.info
        frame = dict(self.last_frame_info) if self.last_frame_info else None
        if frame:
            mono = frame.pop("processed_mono", None)
            frame["age_s"] = round(time.time() - frame["processed_at"] if mono is None
                                   else time.monotonic() - mono, 2)
        objects = [self.object_view(b) for b in self.get_boxes()]
        if self._hazard is not None:
            hazard = self._hazard.describe()
        else:
            hazard = {"enabled": bool(Config.HAZARD_MODEL_PATH), "loaded": False,
                      "error": self._hazard_load_error}
        return {
            "source": source_mode(self.streamer),
            "camera": status.get("camera"),
            "camera_state": camera_state(self.streamer),
            "frame_gaps": self.frame_gaps(),
            "detector": {
                "state": status.get("detection_state"),
                "model": info.model_name if info else None,
                "format": info.format if info else None,
                "input_size": info.input_size if info else None,
                "fallback_active": bool(info and info.is_fallback),
                "confidence_threshold": Config.CONFIDENCE,
                "confirmation": f"{Config.ALERT_CONFIRM_REQUIRED} of {Config.ALERT_CONFIRM_WINDOW} frames, "
                                f"or once at >= {Config.ALERT_INSTANT_CONFIDENCE:.2f}",
            },
            "hazard_model": hazard,
            "depth": self.depth_diagnostics(),
            "faces": {"enabled": Config.FACE_RECOGNITION, **self._faces.snapshot()},
            "frame": frame,
            "objects": objects,
            "alerts": list(self.recent_alerts)[-15:],
            "alert_policy": {"mode": "event" if Config.EVENT_ALERTS else "legacy timers",
                             **self._policy.snapshot()},
            "distance": {
                "mode": self._distance_mode(),
                "metres": metres_status(self._calibration, self._distance_model),
                "model_classes": sorted(self._distance_model) if not self._calibration else [],
                "lens_focal_ratio": (round(self._lens_focal_ratio(), 3)
                                     if not self._calibration and self._lens_focal_ratio() else None),
                "method": self._calibration.method if self._calibration else None,
                "focal_ratio": round(self._calibration.focal_ratio, 3) if self._calibration else None,
                "checked_error": round(self._calibration.holdout_error, 3) if self._calibration else None,
                "camera_optics": getattr(self.streamer, "optics", None),
            },
            "performance": {k: status.get(k) for k in (
                "inference_fps", "capture_fps", "latency_median_ms", "latency_p95_ms",
                "e2e_median_ms", "e2e_p95_ms", "cpu_system_percent", "cpu_process_normalized_percent",
                "rss_mb", "temperature_c", "throttled", "frames_processed", "stale_results",
                "failures", "environment") if k in status},
        }

    def _record_gap(self, inference_ms):
        """How long since the previous processed frame and, for a long gap, what held it up. The
        live preview calls a picture stale after BASIRA_PREVIEW_STALE_S: this names the reason."""
        now = time.monotonic()
        take = getattr(self.streamer, "take_max_gap", None)
        camera_gap = take() if callable(take) else None      # longest wait for a new camera frame
        stills = getattr(self.streamer, "still_captures", 0)
        failures = self._monitor.failures
        previous, self._last_processed = self._last_processed, (now, stills, failures)
        if previous is None:
            return
        gap = now - previous[0]
        self._recent_gaps.append((now, gap))
        if gap < self.GAP_REPORT_S:
            return
        if stills != previous[1]:
            cause = "text_capture"                   # the camera was taking reading photographs
        elif failures != previous[2]:
            cause = "inference_failed"
        elif camera_gap is not None and camera_gap >= 0.5 * gap:
            cause = "camera"                         # no new frame arrived
        elif inference_ms / 1000 >= 0.5 * gap:
            cause = "inference"
        else:
            cause = "detector_thread"
        waited = None if camera_gap is None else round(camera_gap, 2)
        self._long_gaps.append({"time": time.time(), "gap_s": round(gap, 2), "camera_gap_s": waited,
                                "inference_ms": round(inference_ms, 1), "cause": cause})
        print(f"[YOLO] {gap:.1f} s between processed frames, cause: {cause} "
              f"(camera gap {waited} s, inference {inference_ms:.0f} ms)")

    def frame_gaps(self, window=60.0):
        """For GET /diagnostics: the longest gap of the last minute and the recent long ones."""
        now = time.monotonic()
        recent = [gap for at, gap in list(self._recent_gaps) if now - at <= window]
        last = self._last_processed
        return {"max_gap_s_60s": round(max(recent), 2) if recent else None,
                "since_last_s": round(now - last[0], 2) if last else None,
                "long_gaps": list(self._long_gaps)}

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

    def _load_hazard_specialist(self):
        """Optional and experimental: a failure is logged and the COCO detector runs as before."""
        if not Config.HAZARD_MODEL_PATH:
            return
        specialist = HazardSpecialist(
            Config.HAZARD_MODEL_PATH, Config.HAZARD_INPUT_SIZE, Config.HAZARD_EVERY,
            Config.HAZARD_CONFIDENCE, Config.HAZARD_REPORT, Config.INFERENCE_THREADS, Config.DEVICE)
        try:
            specialist.load()
        except Exception as e:
            self._hazard_load_error = f"{type(e).__name__}: {e}"
            print(f"[Hazard] EXPERIMENTAL hazard model not loaded, continuing without it: {self._hazard_load_error}")
            return
        self._hazard = specialist
        if specialist.report is None:
            print(f"[Hazard] No held-out report at {Config.HAZARD_REPORT}: its detections are shown, never spoken")
        spoken = sorted(label for label in specialist.names if specialist.speakable(label))
        print(f"[Hazard] EXPERIMENTAL hazard model loaded: {Config.HAZARD_MODEL_PATH}; "
              f"spoken classes (passed held-out gate): {', '.join(spoken) or 'none'}")

    def _warn_unsupported_labels(self):
        """Say which configured objects this model cannot produce, instead of implying it can."""
        produced = set(self._models.names.values()) | (self._hazard.names if self._hazard else set())
        missing = sorted(set(Config.OBJECTS) - produced)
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
        """Metres, or None. `box_frac` is (x1, y1, x2, y2) in frame fractions. Sources, in order:
        a validated tape calibration; else the trained distance model (KITTI, laser-measured)
        with the lens focal ratio of the running camera. Neither: None, never a guess."""
        # A box touching the top/bottom edge is cut off, so its pixel height lies.
        truncated = box_frac[1] <= 0.01 or box_frac[3] >= 0.99
        if self._calibration is None:
            focal = self._lens_focal_ratio()
            if focal is None:
                return None
            return model_distance(label, box_frac[3] - box_frac[1], truncated, focal, self._distance_model)
        if not self._calibration_checked:
            optics = getattr(self.streamer, "optics", None)
            running = model_identity(self._models)
            if not self._calibration.model and not self._calibration_warned:
                # Files written before the model was recorded stay usable (backward compatible),
                # but cannot be checked against the running model.
                self._calibration_warned = True
                print("[Distance] The calibration does not record which detection model it was "
                      f"measured with; running {running or 'unknown'}. Re-run the calibration to record it.")
            if self._calibration.model and running and self._calibration.model != running:
                print(f"[Distance] Calibrated with model {self._calibration.model}, running {running}: "
                      "boxes differ between models; not announcing metres. Re-run the calibration.")
                self._calibration = None
                return None
            if optics:
                self._calibration_checked = True
                if not self._calibration.matches(optics):
                    print(f"[Distance] Camera sensor area {optics.get('scaler_crop')} differs from the "
                          f"calibrated {self._calibration.scaler_crop}; not announcing metres. "
                          "Re-run python -m basira.tools.calibrate.")
                    self._calibration = None
                    return None
        dist_m = estimate_distance(label, box_frac[3] - box_frac[1], truncated, self._calibration)
        if depth_map is not None and Config.DEPTH_METRIC_FUSION:
            dist_m = self._fuse_with_depth(dist_m, depth_map, box_frac)
            if dist_m is not None:
                dist_m = round(round(dist_m * 2) / 2, 1)
        return dist_m

    def _distance_mode(self):
        if self._calibration:
            return f"metric (tape calibration, {self._calibration.method})"
        if self._lens_focal_ratio():
            return "metric (trained model + lens data): " + ", ".join(sorted(self._distance_model))
        return "direction only"

    def _lens_focal_ratio(self):
        """Focal ratio from the lens datasheet for the sensor area the camera reports, once a
        trained distance model is loaded. None until the camera has opened, or if unknown."""
        if not self._distance_model:
            return None
        return spec_focal_ratio(getattr(self.streamer, "optics", None))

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
    def _submit_depth(self, frame, frame_id, frame_ts, boxes, mono_now):
        """At most one MiDaS job at a time, at most every DEPTH_INTERVAL. The job carries its
        source frame's id, capture time and YOLO boxes, so its result is only ever compared with
        that frame (audit P0: maps were compared with later frames' boxes, up to 2.5 s apart)."""
        if (mono_now - self._last_depth_run) < Config.DEPTH_INTERVAL:
            return
        if self._depth_busy:
            self._depth_stats["skipped_busy"] += 1
            return
        self._depth_busy     = True
        self._last_depth_run = mono_now
        self._depth_stats["submitted"] += 1
        h, w = frame.shape[:2]
        fractions = tuple((b["coords"][0] / w, b["coords"][1] / h, b["coords"][2] / w, b["coords"][3] / h)
                          for b in boxes)
        # Downscale here: cheaper than copying a full Pi camera frame into the worker
        snap = cv2.resize(frame, (256, 256), interpolation=cv2.INTER_AREA)

        def _depth_task(f=snap):
            started = time.monotonic()
            try:
                depth = estimate_depth(f)
                finished = time.monotonic()
                if depth is None:
                    with self._depth_lock:
                        self._depth_stats["failed"] += 1
                    return
                result = DepthResult(depth, frame_id, frame_ts, fractions, started, finished,
                                     (finished - started) * 1000)
                with self._depth_lock:
                    self._depth_result = result
                    self._depth_stats["completed"] += 1
                    self._depth_processing_ms.append(result.processing_ms)
            except Exception as e:
                with self._depth_lock:
                    self._depth_stats["failed"] += 1
                print(f"[Depth] Error: {e}")
            finally:
                self._depth_busy = False

        self._depth_pool.submit(_depth_task)

    def _current_depth(self, mono_now):
        """The latest DepthResult, or None if its SOURCE FRAME is older than DEPTH_MAX_AGE.
        Age is measured from capture, not from when the worker finished."""
        with self._depth_lock:
            result = self._depth_result
        if result is None:
            return None
        if result.age(mono_now) > Config.DEPTH_MAX_AGE:
            if self._depth_checked_id != result.frame_id:
                self._depth_stats["rejected_stale"] += 1
                self._depth_checked_id = result.frame_id     # count each stale map once
                # "N maps in a row" means N fresh maps with no gap: a stale map breaks the run.
                self._obstacle_hits = 0
            return None
        return result

    def _check_path_obstacle(self, result, frame_w, frame_h, mono_now):
        """Runs once per map. Suppression uses the YOLO boxes of the map's own source frame."""
        if result is None or result.frame_id == self._depth_checked_id:
            return
        self._depth_checked_id = result.frame_id
        self._depth_stats["checked"] += 1
        self._depth_age_ms.append(result.age(mono_now) * 1000)

        found = find_path_obstacle(result.depth, Config.DEPTH_NEAR_THRESHOLD)
        if found is None:
            self._obstacle_hits = 0
            return
        self._obstacle_hits += 1
        if self._obstacle_hits < Config.DEPTH_CONFIRM_RUNS:
            return
        if (mono_now - self._last_obstacle) < Config.DEPTH_OBSTACLE_COOLDOWN:
            return

        col, (fx1, fy1, fx2, fy2) = found
        # YOLO already names whatever covers this cell in the SAME frame: don't repeat it
        px, py = (fx1 + fx2) / 2, (fy1 + fy2) / 2
        for bx1, by1, bx2, by2 in result.boxes:
            if bx1 <= px <= bx2 and by1 <= py <= by2:
                return

        def settled(status, at):          # not heard: the next map that still shows it may say it
            if status != COMPLETED and self._last_obstacle == mono_now:
                self._last_obstacle = at + Config.ALERT_RETRY_SECONDS - Config.DEPTH_OBSTACLE_COOLDOWN

        ann = Announcement(None, None, "obstacle")
        ann.on_settled = settled
        self._last_obstacle = mono_now
        en_msg, ar_msg = phrases.obstacle_phrase(phrases.DIRECTIONS[col])
        self._say(en_msg, ar_msg, "high", "obstacle", phrases.DIRECTIONS[col][0],
                  reason=f"EXPERIMENTAL depth: map from frame {result.frame_id}, "
                         f"{result.age(mono_now) * 1000:.0f} ms old, {Config.DEPTH_CONFIRM_RUNS} maps in a row",
                  ann=ann, valid=lambda: self._obstacle_hits > 0)
        self._depth_stats["obstacle_spoken"] += 1

    def depth_diagnostics(self):
        from ..inference.metrics import latency_summary
        return {"enabled": Config.DEPTH_ESTIMATION, "max_age_s": Config.DEPTH_MAX_AGE,
                "metric_fusion": Config.DEPTH_METRIC_FUSION, **dict(self._depth_stats),
                "processing_ms": latency_summary(list(self._depth_processing_ms)),
                "age_at_use_ms": latency_summary(list(self._depth_age_ms))}

    # ── Danger zone check ─────────────────────────────
    def _check_danger_zone(self, label, x1, y1, x2, y2, frame_w, frame_h, priority, direction=None, track=None):
        """Speak "Danger! <object> is very close" when the box fills its class's share of the
        frame. Each hazard (tracked object, and label + direction) has its own cooldown, so a
        second close hazard is not hidden behind the first one. The short gap only applies to
        the same kind of object; a different hazard is never held back."""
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
        if track is not None and track.danger_warned_at and now - track.danger_warned_at < Config.DANGER_COOLDOWN:
            return False
        if (now - self._last_danger_by_key.get(label, 0)) < Config.DANGER_MIN_GAP:
            return False
        en_msg, ar_msg = phrases.danger_phrase(label)
        self._say(en_msg, ar_msg, "danger", label, "very close",
                  reason=f"box covers {ratio:.0%} of the view (rule: >= {threshold:.0%} for {priority} objects)",
                  track_id=track.id if track is not None else None)
        self._last_danger = now
        self._last_danger_by_key[key] = now
        self._last_danger_by_key[label] = now
        if track is not None:
            track.danger_warned_at = now
        return True

    def _check_approach(self, track, label, priority, direction, box, frame_w, frame_h, mono_now):
        """'Caution! <object> approaching' for a vehicle/person/dog in the walking corridor
        whose box grows fast enough to reach the camera within APPROACH_TTC_SECONDS."""
        if not Config.APPROACH_WARNINGS or priority not in Config.APPROACH_PRIORITIES:
            return False
        x1, y1, x2, y2 = box
        if (x2 - x1) * (y2 - y1) / (frame_w * frame_h) < Config.APPROACH_MIN_AREA:
            return False
        left, right = Config.PATH_CORRIDOR
        if x2 < left * frame_w or x1 > right * frame_w:
            return False                                   # beside the path, not in it
        ttc = track.time_to_contact(mono_now)
        if ttc is None or ttc > Config.APPROACH_TTC_SECONDS:
            return False
        if track.approach_warned_at is not None and mono_now - track.approach_warned_at < Config.DANGER_COOLDOWN:
            return False
        en_msg, ar_msg = phrases.approach_phrase(label, direction)
        self._say(en_msg, ar_msg, priority, label, f"approaching {direction[0]}",
                  reason=f"box growing in the walking path: time to contact {ttc:.1f} s "
                         f"(rule: <= {Config.APPROACH_TTC_SECONDS:g} s)", track_id=track.id)
        track.approach_warned_at = mono_now
        return True

    def _say(self, en_msg, ar_msg, priority, label, where, reason=None, track_id=None, source="coco",
             ann=None, on_done=None, valid=None):
        """Queue an alert and list it. `ann` (AlertPolicy.begin) ties it to the state of its object:
        an alert that is not heard to the end becomes due again there. Never waits for speech."""
        if ann is None:
            ann = Announcement(None, None, label)
        if ann.state is None:             # else AlertPolicy.begin counted it
            self._policy.delivery["queued"] += 1
        policy = self._hazard_policy if source == "hazard" else self._policy
        if ann.state is not None:
            def relevant():
                return policy.relevant(ann, time.monotonic(), Config.MAX_FRAME_AGE) and (valid is None or valid())
            ann.valid = relevant
        else:
            ann.valid = valid
        ann.text = en_msg
        if ann.entry is None:
            ann.entry = self._log_alert(en_msg, priority, label, where, reason, track_id, source)
        else:                             # another attempt at the same alert: one line in the list
            ann.entry.update(text=en_msg, where=where, track_id=track_id)
        ann.entry.update(status=QUEUED, outcome=None, attempts=ann.attempt)
        self._queue_speech(ann, en_msg, ar_msg, priority, on_done)

    def _queue_speech(self, ann, en_msg, ar_msg, priority, on_done=None):
        ann.lead = self._in_flight.get(en_msg)
        self._in_flight[en_msg] = ann

        def done(outcome):                # voice thread
            self._outcomes.append((ann, outcome, time.monotonic()))
            if on_done is not None:
                on_done(outcome)
        # A close-range warning ("stop immediately") cuts off a vehicle description that is playing:
        # both are "danger", and an equal is otherwise never interrupted (up to 3.9 s on Piper).
        extra = {"preempt": True} if ann.kind == CLOSE and priority == "danger" else {}
        self.voice.say(en_msg, ar_msg, priority, on_done=done, valid=ann.valid,
                       on_start=lambda: self._outcomes.append((ann, STARTED, time.monotonic())), **extra)
        self._settle_announcements()
        ann.lead = None                   # DUPLICATE is reported from inside say(), so it is dealt with

    def _settle_announcements(self):
        """Apply what the voice reported since the last call. Detector thread only."""
        while self._outcomes:
            ann, outcome, at = self._outcomes.popleft()
            if outcome == STARTED:
                self._delivery_policy(ann).delivery[STARTED] += 1
                for one in (ann, *ann.followers):
                    self._delivery_policy(one).started(one)
                    if one.entry is not None:
                        one.entry["status"] = STARTED
                continue
            if outcome == DUPLICATE and ann.lead is not None and not ann.lead.settled:
                # The same sentence is already on its way for another object: one playing serves
                # both, and if it is not heard, both are still to be said.
                self._in_flight[ann.text] = ann.lead
                ann.lead.followers.append(ann)
                if ann.entry is not None and ann.lead.entry is not None:
                    ann.entry["status"] = ann.lead.entry["status"]
                ann.lead = None
                continue
            if self._in_flight.get(ann.text) is ann:
                del self._in_flight[ann.text]
            waiting = [ann]
            while waiting:
                one = waiting.pop()
                waiting += one.followers
                self._settle_one(one, outcome, at)

    def _delivery_policy(self, ann):
        return self._hazard_policy if ann.entry is not None and ann.entry["experimental"] else self._policy

    def _settle_one(self, ann, outcome, at):
        status = delivery_status(outcome)
        ann.settled, ann.lead, ann.followers = True, None, []
        if ann.entry is not None:
            ann.entry.update(status=status, outcome=outcome)
        self._delivery_policy(ann).settle(ann, status, outcome, at)
        if ann.on_settled is not None:
            ann.on_settled(status, at)
        if outcome == SPOKEN and (ann.valid is None or ann.valid()):
            for en, ar in ann.follow_ups:
                self.voice.say(en, ar, "low")

    def _log_alert(self, en_msg, priority, label, where, reason, track_id, source="coco"):
        entry = {"time": time.time(), "label": label, "where": where,
                 "priority": priority, "text": en_msg, "reason": reason,
                 "track_id": track_id, "source": source,
                 "experimental": source == "hazard",
                 "status": QUEUED,        # queued, started, completed, interrupted, expired, discarded
                 "outcome": None,         # the voice engine's reason, once it is over
                 "attempts": 1}
        self.recent_alerts.append(entry)
        return entry

    @staticmethod
    def _new_policy():
        params = AlertParams(
            exit_factor=Config.DANGER_EXIT_FACTOR, exit_seconds=Config.DANGER_EXIT_SECONDS,
            escalation_growth=Config.DANGER_ESCALATION_GROWTH,
            escalation_frames=Config.DANGER_ESCALATION_FRAMES,
            reminder_seconds=Config.DANGER_REMINDER_SECONDS,
            direction_dwell=Config.DIRECTION_DWELL_SECONDS,
            direction_update_gap=Config.DIRECTION_UPDATE_GAP,
            label_dwell=Config.LABEL_DWELL_SECONDS, reassoc_seconds=Config.ALERT_REASSOC_SECONDS,
            approach_clear_seconds=Config.APPROACH_CLEAR_SECONDS,
            approach_min_gap=Config.DANGER_COOLDOWN,
            distance_change_m=Config.DISTANCE_CHANGE_M,
            distance_change_share=Config.DISTANCE_CHANGE_SHARE,
            distance_dwell=Config.DISTANCE_DWELL_SECONDS,
            retry_seconds=Config.ALERT_RETRY_SECONDS)
        return AlertPolicy(params, lambda label: Config.OBJECTS.get(label, ("low",))[0])

    def _priority_rank(self, label):
        return PRIORITY_RANK.get(Config.OBJECTS.get(label, ("low",))[0], 3)

    def _handle_object(self, det, track, tracker, frame, orig_w, orig_h, now, mono_now,
                       alerts_allowed, depth_map, experimental=False):
        """Decide what to say about one detected object and return its display/API record.
        `experimental`: from the hazard specialist. Spoken only if its class passed the held-out
        gate, always as "Possible ...", and never through the box-size danger or approach rules,
        which were not validated for these classes."""
        label  = track.label if track.label in self._active_objects else det.label
        conf   = det.confidence

        priority, _, _, cooldown = Config.OBJECTS[label]
        x1, y1, x2, y2 = det.bbox_xyxy
        cx1, cy1, cx2, cy2 = int(x1), int(y1), int(x2), int(y2)

        direction = phrases.DIRECTIONS[track.direction]
        dir_en    = direction[0]
        dist      = None if experimental else self._distance(
            label, (x1 / orig_w, y1 / orig_h, x2 / orig_w, y2 / orig_h), depth_map)

        confirmed = tracker.confirmed(track)
        status = self._hazard.status_of(label) if experimental else "supported"
        speakable = not experimental or self._hazard.speakable(label)
        spoken = alerts_allowed and label in self._spoken_objects and confirmed and speakable
        in_danger = False
        policy = self._hazard_policy if experimental else self._policy
        state = policy.observe(track, mono_now, self._frame_ts) if Config.EVENT_ALERTS else None
        if spoken and not experimental and state is not None:
            in_danger = self._check_close_event(state, label, (x1, y1, x2, y2), orig_w, orig_h,
                                                priority, track, mono_now, dist)
            if not in_danger:
                in_danger = self._check_approach_event(state, track, label, priority, direction,
                                                       (x1, y1, x2, y2), orig_w, orig_h, mono_now, dist)
        elif spoken and not experimental:
            in_danger = self._check_danger_zone(
                label, cx1, cy1, cx2, cy2, orig_w, orig_h, priority, dir_en, track)
            if not in_danger:
                in_danger = self._check_approach(track, label, priority, direction,
                                                 (x1, y1, x2, y2), orig_w, orig_h, mono_now)

        # ── Color detection (fast — stays synchronous) ──
        color_en, color_ar = None, None
        # With clothing colours on, a person gets those instead of the whole-box colour (which
        # mixes in background, skin and hair).
        if Config.COLOR_DETECTION and label in Config.COLOR_DESCRIBE_OBJECTS                 and not (label == "person" and Config.CLOTHING_COLOR_ENABLED):
            color_en, color_ar = get_dominant_color(frame, cx1, cy1, cx2, cy2)

        # ── One YuNet crop supplies identity and optional emotion, for THIS track only ──
        object_key = f"{label}_{dir_en}"     # legacy timer key (BASIRA_EVENT_ALERTS=0) only
        name_en = name_ar = emotion_en = emotion_ar = None
        face_work = (Config.FACE_RECOGNITION or Config.EMOTION_DETECTION) and label == "person" \
            and not experimental
        if face_work:
            name_en, name_ar = self._faces.identity(track.id)
            emotion_en, emotion_ar = self._faces.emotion(track.id, mono_now, Config.FACE_EMOTION_TTL)
            if not self._emotion_busy and track.id in self._face_clear \
                    and self._faces.wants_check(track.id, mono_now):
                self._submit_face(frame, cx1, cy1, cx2, cy2, track.id, mono_now)

        # ── Build announcement ─────────────────
        if state is not None:
            self._announce_event(state, policy, track, tracker, label, conf, priority, direction,
                                 dist, (name_en, name_ar), (color_en, color_ar),
                                 (emotion_en, emotion_ar), spoken, in_danger, experimental,
                                 now, mono_now)
        else:
            self._announce_legacy(track, tracker, label, conf, priority, cooldown, direction, dist,
                                  (name_en, name_ar), (color_en, color_ar), (emotion_en, emotion_ar),
                                  spoken, in_danger, experimental, object_key, now)
        if name_en and spoken and not in_danger:
            self._announce_identity(track, direction, mono_now, state)

        return {
            "label":      label,
            "conf":       conf,
            "priority":   priority,
            "coords":     (cx1, cy1, cx2, cy2),
            "dist":       dist,
            "direction":  dir_en,
            "color_en":   color_en,
            "clothing":   None,          # {"upper": .., "lower": ..} once stable (_update_clothing)
            "emotion_en": emotion_en,
            "name_en":    name_en,
            "track_id":   track.id,
            "confirmed":  confirmed,
            "source":     "hazard" if experimental else "coco",
            "status":     status,
        }

    def _speak_object(self, track, label, priority, direction, dist, names, colors, emotions,
                      reason, experimental, ann=None):
        """The descriptive announcement for one object: core phrase, then colour and emotion as
        short standalone phrases (pre-warmed, so they never cause a cache miss)."""
        name_en, name_ar = names
        ann = ann or Announcement(None, None, label)
        ann.follow_ups = self._details(names, colors, emotions)
        # Core phrase — always in prewarm cache → instant playback
        if label == "person":
            # Only a name confirmed for this very track; unknown faces stay anonymous.
            en_msg, ar_msg = phrases.person_phrase(direction, dist, name_en, name_ar)
        else:
            en_msg, ar_msg = phrases.object_phrase(label, direction, dist)
        # The position of a person is always said when the alert policy says it is news. The
        # name cooldown no longer silences the whole person alert (BUG-012).
        token = self._faces.begin_announcement(track.id, time.monotonic(), position_news=True) if name_en else None
        self._say(en_msg, ar_msg, priority, label, direction[0], reason=reason, track_id=track.id,
                  source="hazard" if experimental else "coco",
                  ann=ann, on_done=self._name_outcome(token) if token else None,
                  valid=(lambda: self._faces.announcement_valid(token, time.monotonic())) if token else None)

    @staticmethod
    def _details(names, colors, emotions):
        """Said only after the object itself was heard: "It's red" alone means nothing."""
        name_en, name_ar = names
        color_en, color_ar = colors
        emotion_en, emotion_ar = emotions
        details = []
        if color_en:
            details.append((f"It's {color_en}", f"لونه {color_ar}"))
        if emotion_en:
            en_subject = f"{name_en}, looks" if name_en else "Looks"
            ar_subject = f"{name_ar} يبدو" if name_ar else "يبدو"
            details.append((f"{en_subject} {emotion_en}", f"{ar_subject} {emotion_ar}"))
        return details

    def _announce_legacy(self, track, tracker, label, conf, priority, cooldown, direction, dist,
                         names, colors, emotions, spoken, in_danger, experimental, object_key, now):
        """BASIRA_EVENT_ALERTS=0: the earlier timer rules, unchanged (rollback path). An unchanged
        object is announced again whenever its cooldown has passed."""
        if in_danger:
            self._last_spoken[object_key] = now     # the danger alert already covered it
        last = self._last_spoken.get(object_key, 0)
        # The same object drifting sideways is not news; moving into the path ahead is.
        moved_ahead = (track.announced_direction is not None and track.direction != track.announced_direction
                       and direction[0] == "ahead")
        # ...and an object now recognised as something else (chair -> person) is new.
        already_said = (track.announced_at is not None and now - track.announced_at < cooldown
                        and track.announced_label == label and not moved_ahead)
        if spoken and not in_danger and not already_said and ((now - last) >= cooldown or moved_ahead):
            reason = self._announce_reason(track, tracker, label, conf, moved_ahead, experimental)
            self._speak_object(track, label, priority, direction, dist, names, colors, emotions,
                               reason, experimental)
            self._last_spoken[object_key] = now
            track.announced_at, track.announced_direction, track.announced_label = now, track.direction, label
        elif in_danger:
            track.announced_at, track.announced_direction, track.announced_label = now, track.direction, label

    # Below "danger" and "high" on purpose: a name is information, not a hazard. It never interrupts
    # or drops a warning; a warning that drops the name only postpones it (begin_announcement).
    IDENTITY_PRIORITY = "medium"

    def _name_outcome(self, token):
        """The voice engine's on_done for a sentence with a name in it: only a sentence that was
        played to the end counts as announced. Runs on the voice thread; does not block."""
        def done(outcome):
            self._faces.finish_announcement(token, outcome == SPOKEN, time.monotonic(), outcome)
        return done

    def _announce_identity(self, track, direction, mono_now, state=None):
        """Say who a recognised person is, until it was heard once for this track. Called on every
        frame that shows the person with a confirmed name; begin_announcement() decides whether the
        name is due. The same name is not repeated within FACE_ANNOUNCEMENT_COOLDOWN even if the
        person was re-tracked. No distance: the sentence is then always a prepared one."""
        token = self._faces.begin_announcement(track.id, mono_now)
        if token is None:
            return
        en_msg, ar_msg = phrases.person_phrase(direction, None, token.name_en, token.name_ar)
        reason = (f"face recognised in {Config.FACE_CONFIRM_REQUIRED} of the last "
                  f"{Config.FACE_CONFIRM_WINDOW} checks of this tracked person")

        def heard(status, at):   # the app's alert list shows what was said, not every attempt
            if status == COMPLETED:
                entry = self._log_alert(en_msg, self.IDENTITY_PRIORITY, "person", direction[0], reason, track.id)
                entry.update(status=status, outcome=SPOKEN)

        # The name sentence also says where the person is, so it stands in for the description.
        ann = (self._policy.begin(IDENTITY, state, track, mono_now, dist=state.spoken_dist)
               if state is not None else Announcement(IDENTITY, None, "person"))
        if state is None:
            self._policy.delivery["queued"] += 1
        ann.entry, ann.text, ann.on_settled = None, en_msg, heard
        ann.valid = lambda: self._faces.announcement_valid(token, time.monotonic())
        self._queue_speech(ann, en_msg, ar_msg, self.IDENTITY_PRIORITY, self._name_outcome(token))

    _EVENT_REASONS = {
        "relabel_urgent": "re-recognised as a more urgent class ({label}, was {was})",
        "relabel": "class settled on {label} (was {was})",
        "moved_ahead": "moved into the path ahead",
        "moved_side": "settled on a new side: {where}",
        "distance": "distance changed from {said} m to {dist} m (lens/calibration estimate)",
    }

    def _announce_event(self, state, policy, track, tracker, label, conf, priority, direction, dist,
                        names, colors, emotions, spoken, in_danger, experimental, now, mono_now):
        """BASIRA_EVENT_ALERTS=1: announce an object once, then again only on a change the
        policy recognises (never because a timer ran out)."""
        if in_danger:
            # The close-range or approach alert names this object here (AlertPolicy.begin).
            track.announced_at, track.announced_direction, track.announced_label = now, track.direction, label
            return
        if not spoken:
            return
        kind = policy.describe_reason(state, track, mono_now, dist)
        if kind is None:
            return
        if kind == "new":
            reason = self._announce_reason(track, tracker, label, conf, False, experimental)
        else:
            reason = self._EVENT_REASONS[kind].format(label=label, was=state.spoken_label,
                                                      where=direction[0], dist=dist,
                                                      said=state.spoken_dist)
            if experimental:
                reason = f"EXPERIMENTAL hazard model; {reason}"
        self._speak_object(track, label, priority, direction, dist, names, colors, emotions,
                           reason, experimental, policy.begin(DESCRIBE, state, track, mono_now, kind, dist))
        track.announced_at, track.announced_direction, track.announced_label = now, track.direction, label

    def _check_close_event(self, state, label, box, frame_w, frame_h, priority, track, mono_now, dist=None):
        """Close range from the box's share of the view (a proxy, NOT a distance): said once per
        episode, again on marked growth (escalation). Returns True if an alert was queued."""
        threshold = Config.DANGER_ZONE_RATIOS.get(priority)
        if threshold is None:
            return False
        x1, y1, x2, y2 = box
        ratio = (x2 - x1) * (y2 - y1) / (frame_w * frame_h)
        kind = self._policy.close_update(state, ratio, threshold, mono_now)
        if kind is None:
            return False
        # Two boxes of one class at the same moment are often one object seen twice: a short
        # per-label gap. The pending alert stays due and is said on a following frame.
        if mono_now - self._last_danger_mono.get(label, float("-inf")) < Config.DANGER_MIN_GAP:
            self._policy.suppressed["close: same-kind short gap (deferred)"] += 1
            return False
        was = state.close_announced_ratio
        en_msg, ar_msg = phrases.danger_phrase(label)
        rule = f"box covers {ratio:.0%} of the view (rule: >= {threshold:.0%} for {priority} objects)"
        reason = {"new": f"entered close range: {rule}",
                  "escalation": f"box grew from {was:.0%} to {ratio:.0%} while close",
                  "reminder": f"reminder after {Config.DANGER_REMINDER_SECONDS:g} s: {rule}"}[kind]
        self._say(en_msg, ar_msg, "danger", label, "very close", reason=reason, track_id=track.id,
                  ann=self._policy.begin(CLOSE, state, track, mono_now, kind, dist, ratio))
        self._last_danger_mono[label] = mono_now
        self._last_danger = time.time()
        track.danger_warned_at = mono_now
        return True

    def _check_approach_event(self, state, track, label, priority, direction, box, frame_w, frame_h,
                              mono_now, dist=None):
        """The time-to-contact rule of _check_approach, said once per approach episode."""
        if not Config.APPROACH_WARNINGS or priority not in Config.APPROACH_PRIORITIES:
            return False
        x1, y1, x2, y2 = box
        ttc = None
        left, right = Config.PATH_CORRIDOR
        if (x2 - x1) * (y2 - y1) / (frame_w * frame_h) >= Config.APPROACH_MIN_AREA \
                and not (x2 < left * frame_w or x1 > right * frame_w):
            ttc = track.time_to_contact(mono_now)
        approaching = ttc is not None and ttc <= Config.APPROACH_TTC_SECONDS
        if not self._policy.approach_update(state, approaching, mono_now):
            return False
        en_msg, ar_msg = phrases.approach_phrase(label, direction)
        self._say(en_msg, ar_msg, priority, label, f"approaching {direction[0]}",
                  reason=f"box growing in the walking path: time to contact {ttc:.1f} s "
                         f"(rule: <= {Config.APPROACH_TTC_SECONDS:g} s)", track_id=track.id,
                  ann=self._policy.begin(APPROACH, state, track, mono_now, dist=dist))
        track.approach_warned_at = mono_now
        return True

    def _announce_reason(self, track, tracker, label, conf, moved_ahead, experimental):
        """Why this object is being announced now, in words shown in the diagnostics view."""
        if moved_ahead:
            reason = "moved into the path ahead"
        elif track.announced_label not in (None, label):
            reason = f"re-recognised as {label} (was {track.announced_label})"
        elif conf >= tracker.instant_confidence:
            reason = f"new object, confidence {conf:.2f} >= {tracker.instant_confidence:.2f}"
        else:
            seen = sum(list(track.seen_frames)[-tracker.confirm_window:])
            reason = f"new object, seen in {seen} of the last {tracker.confirm_window} frames"
        if experimental:
            entry = ((self._hazard.report or {}).get("classes") or {}).get(label) or {}
            metrics = ""
            if entry.get("precision") is not None and entry.get("recall") is not None:
                metrics = f", held-out precision {entry['precision']:.2f} recall {entry['recall']:.2f}"
            reason = f"EXPERIMENTAL hazard model{metrics}; {reason}"
        return reason

    # ── Clothing colour (prototype) ───────────────────
    def _update_clothing(self, frame, detections, tracks, boxes, alerts_allowed):
        """Sample the clothing colours of up to CLOTHING_MAX_PEOPLE people (most urgent first),
        record the stable ones in their box records, and say a person's colours once.
        `detections`, `tracks` and `boxes` are the COCO results of this frame, in step."""
        if not Config.CLOTHING_COLOR_ENABLED:
            return
        live = {t.id for t in self._tracker.tracks}
        for track_id in [k for k in self._clothing if k not in live]:
            del self._clothing[track_id]
        mono = time.monotonic()
        brightness, gains, sampled = None, None, 0
        method = Config.CLOTHING_METHOD
        for det, track, box in zip(detections, tracks, boxes):
            if box["label"] != "person":
                continue
            state = self._clothing.get(track.id)
            if state is None:
                state = self._clothing[track.id] = ClothingColorTracker(
                    Config.CLOTHING_CONFIRM_WINDOW, Config.CLOTHING_CONFIRM_REQUIRED,
                    Config.CLOTHING_SAMPLE_SECONDS)
            if sampled < Config.CLOTHING_MAX_PEOPLE and state.due(mono):
                if brightness is None:
                    brightness = scene_brightness(frame)
                    gains = illuminant_gains(frame) if method == "lab" else None
                others = [d.bbox_xyxy for d in detections if d is not det]
                state.add(describe_clothing(
                    frame, det.bbox_xyxy, others, brightness=brightness,
                    min_box_height=Config.CLOTHING_MIN_BOX_HEIGHT,
                    min_scene_brightness=Config.CLOTHING_MIN_BRIGHTNESS,
                    min_share=Config.CLOTHING_MIN_SHARE, min_margin=Config.CLOTHING_MIN_MARGIN,
                    method=method, gains=gains), mono)
                sampled += 1
            upper, lower = state.stable()
            if upper is None:
                continue
            box["clothing"] = {"upper": upper, "lower": lower}
            if not state.announced and self._clothing_may_speak(box, track, alerts_allowed, mono):
                state.announced = True
                key = (upper, lower)
                if mono - self._clothing_said.get(key, float("-inf")) < Config.CLOTHING_REPEAT_SECONDS:
                    continue   # the same person, re-tracked (or someone dressed alike): said already
                self._clothing_said[key] = mono
                direction = phrases.DIRECTIONS[track.direction]
                en_msg, ar_msg = phrases.clothing_phrase(direction, upper, lower)
                result = state.last_result
                detail = f"upper {result.upper.reason}" + (f", lower {result.lower.reason}" if lower else "")
                self._say(en_msg, ar_msg, "low", "person", direction[0], track_id=track.id,
                          reason=f"PROTOTYPE clothing colour, same in {Config.CLOTHING_CONFIRM_REQUIRED} "
                                 f"of {Config.CLOTHING_CONFIRM_WINDOW} samples; {detail}")

    def _clothing_may_speak(self, box, track, alerts_allowed, mono):
        """Clothing is extra detail: only about a confirmed person who has already been
        announced, on a fresh frame, and never while or just after a warning."""
        if not (alerts_allowed and box["confirmed"] and "person" in self._spoken_objects):
            return False
        if track.announced_at is None:
            return False
        quiet = Config.CLOTHING_QUIET_AFTER_DANGER
        if time.time() - self._last_danger < quiet:
            return False
        return all(t is None or mono - t >= quiet for t in (track.danger_warned_at, track.approach_warned_at))

    # ── Scene summary ─────────────────────────────────
    def _speak_scene_summary(self, boxes):
        """`boxes`: confirmed objects of the current frame. Supported (COCO) objects are listed
        with counts; experimental hazards that passed the held-out gate are added as "possibly",
        so the two are never confused."""
        english_only, self._scene_english = self._scene_english, False
        supported = [b for b in boxes if b.get("source", "coco") == "coco"]
        possible = sorted({b["label"] for b in boxes if b.get("source") == "hazard"
                           and self._hazard is not None and self._hazard.speakable(b["label"])})
        extra_en, extra_ar = phrases.possible_hazards_sentence(possible)
        if not supported:
            en_text, ar_text = phrases.NOTHING_AHEAD
            if extra_en:
                en_text, ar_text = f"{en_text}. {extra_en}", f"{ar_text}. {extra_ar}"
            self.voice.say(en_text, None if english_only else ar_text, "low")
            self._summary_spoken(en_text)
            return

        counts = Counter(b["label"] for b in supported)
        parts_ar = []
        for label, count in counts.most_common(5):
            _, ar_name = phrases.spoken_name(label)
            parts_ar.append(f"{count} {ar_name}" if count > 1 else ar_name)

        en_text = phrases.summary_sentence(counts.most_common(5)) + (" " + extra_en if extra_en else "")
        ar_text = "أمامك: " + "، ".join(parts_ar) + (" " + extra_ar if extra_ar else "")
        if Config.CLOTHING_COLOR_ENABLED:
            clothes_en, clothes_ar = self._clothing_sentences(supported)
            if clothes_en:
                en_text, ar_text = f"{en_text} {clothes_en}", f"{ar_text}. {clothes_ar}"
        self.voice.say(en_text, None if english_only else ar_text, "medium")
        self._summary_spoken(en_text)

    def _clothing_sentences(self, supported):
        """Clothing of up to two confirmed people, for the scene summary: (en, ar), "" if none."""
        directions = {d[0]: d for d in phrases.DIRECTIONS}
        said = [phrases.clothing_phrase(directions[b["direction"]], b["clothing"]["upper"],
                                        b["clothing"]["lower"])
                for b in supported if b["label"] == "person" and b.get("clothing")][:2]
        return " ".join(en + "." for en, _ in said), " ".join(ar + "." for _, ar in said)

    def _summary_spoken(self, en_text):
        self.last_summary = {"time": time.time(), "text": en_text, "ok": True}
        self.summary_count += 1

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
        if self._scene_requested:
            reason = self._scene_unavailable_reason()
            if reason is None and time.monotonic() - self._scene_requested_at > Config.SCENE_SUMMARY_TIMEOUT:
                reason = f"no fresh frame within {Config.SCENE_SUMMARY_TIMEOUT:g} s"
            if reason:
                self._answer_scene_unavailable(reason)
        if frame is None:
            time.sleep(0.02)
            return

        if frame_id == self._last_frame_id:
            time.sleep(0.01)
            return

        now = time.monotonic()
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
        self._frame_ts = frame_ts
        orig_h, orig_w = frame.shape[:2]
        # Squashing beats letterboxing at 224-320 px on 4:3 frames: no input pixels are spent
        # on padding (measured, see docs/performance_report.md). Re-measure for 16:9 capture.
        # runtime_predict is shared with tools/calibrate.py so both see the same boxes.
        try:
            result, scaled = runtime_predict(
                self._models, frame,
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
            print(format_status(self.status(system_max_age=float("inf"))))

        boxes = []
        now   = time.time()

        # Relative depth is used for metres only with DEPTH_METRIC_FUSION (off, unvalidated), and
        # only from a map whose source frame is at most DEPTH_FUSION_MAX_AGE old.
        depth_result, depth_map = None, None
        if Config.DEPTH_ESTIMATION:
            depth_result = self._current_depth(time.monotonic())
            if Config.DEPTH_METRIC_FUSION and depth_result is not None \
                    and depth_result.age(time.monotonic()) <= Config.DEPTH_FUSION_MAX_AGE:
                depth_map = depth_result.depth

        detections = [d for d in scaled
                      if d.confidence >= Config.CONFIDENCE and d.label in self._active_objects]

        def urgency(det):
            x1, y1, x2, y2 = det.bbox_xyxy
            area = (x2 - x1) * (y2 - y1) / (orig_w * orig_h)
            return rank_key(Config.OBJECTS[det.label][0], (x1 + x2) / 2 / orig_w, area)

        # One object reported as two classes (car + truck): one announcement, safest label.
        detections = merge_cross_class_duplicates(detections, lambda label: Config.OBJECTS[label][0])
        detections.sort(key=urgency)

        # One identity per object across frames: stable label (no car/truck flicker), stable
        # direction near the third boundaries, and how fast its box grows. Only objects the
        # model detected in THIS frame are used; history never fills in a miss.
        mono_now = time.monotonic()
        tracks = self._tracker.update(
            [(d.label, d.confidence, d.bbox_xyxy) for d in detections], orig_w, orig_h, mono_now)
        self._settle_announcements()
        self._policy.begin_frame(mono_now, {t.id for t in self._tracker.tracks})
        if Config.FACE_RECOGNITION or Config.EMOTION_DETECTION:
            self._plan_faces(detections, tracks, mono_now)
        for det, track in zip(detections, tracks):
            boxes.append(self._handle_object(det, track, self._tracker, frame, orig_w, orig_h,
                                             now, mono_now, alerts_allowed, depth_map))

        # Experimental hazard specialist. It runs after every COCO alert of this frame has been
        # queued, so a supported warning is never delayed by the second model. Only objects it
        # detected in THIS run are reported; nothing is carried over from an earlier run.
        hazard_ran, hazard_ms = False, None
        if self._hazard is not None and self._hazard.loaded and self._hazard.due(force=self._scene_requested):
            hazard_ran = True
            hazard_dets = [d for d in self._hazard.detect(frame, detections, self._priority_rank)
                           if d.label in self._active_objects]
            hazard_ms = self._hazard.last_ms
            hazard_dets.sort(key=urgency)
            # The second inference took time: check freshness again before speaking.
            hazard_fresh = alerts_allowed and (time.monotonic() - frame_ts) <= Config.MAX_FRAME_AGE
            mono_now = time.monotonic()
            hazard_tracks = self._hazard_tracker.update(
                [(d.label, d.confidence, d.bbox_xyxy) for d in hazard_dets], orig_w, orig_h, mono_now)
            self._hazard_policy.begin_frame(mono_now, {t.id for t in self._hazard_tracker.tracks})
            for det, track in zip(hazard_dets, hazard_tracks):
                boxes.append(self._handle_object(det, track, self._hazard_tracker, frame, orig_w, orig_h,
                                                 time.time(), mono_now, hazard_fresh, None, experimental=True))

        # Clothing colours last: every warning of this frame is already queued.
        self._update_clothing(frame, detections, tracks, boxes[:len(detections)], alerts_allowed)

        self._record_gap(result.total_ms + (hazard_ms or 0.0))
        self.last_frame_info = {
            "frame_id": frame_id, "width": orig_w, "height": orig_h, "processed_at": time.time(),
            "processed_mono": time.monotonic(),       # ages are measured with this, not the wall clock
            "frame_age_ms": round(frame_age_ms, 1), "inference_ms": round(result.total_ms, 1),
            "hazard_ran": hazard_ran, "hazard_ms": None if hazard_ms is None else round(hazard_ms, 1),
            "alerts_allowed": alerts_allowed,
        }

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
            coco_boxes = [b for b in boxes if b.get("source", "coco") == "coco"]
            self._submit_depth(frame, frame_id, frame_ts, coco_boxes, time.monotonic())
            if alerts_allowed:
                self._check_path_obstacle(depth_result, orig_w, orig_h, time.monotonic())

        with self.lock:
            self.latest_boxes = boxes
            self._preview_source = (frame, frame_id, boxes, self.last_frame_info)

        if self._scene_requested and alerts_allowed:
            # Only objects confirmed across frames: one stray frame is not "what I can see".
            self._speak_scene_summary([b for b in boxes if b["confirmed"]])
            self._scene_requested = False

    def _plan_faces(self, detections, tracks, mono_now):
        """Before any face result is read this frame: keep identities in step with the tracker.
        Tracks that are gone are forgotten (their late results become stale), people overlapping
        another person lose their name (the tracker may swap ids while boxes overlap), and only
        people whose face crop contains nobody else may be sent to recognition."""
        self._faces.prune({t.id for t in self._tracker.tracks})
        people = [(t.id, d.bbox_xyxy) for d, t in zip(detections, tracks) if t.label == "person"]
        for track_id, _ in people:
            self._faces.observe(track_id, mono_now)
        crossing, self._face_clear = plan_people(people, Config.FACE_CROSSING_IOU, Config.FACE_CROP_MAX_SHARED)
        for track_id in crossing:
            self._faces.invalidate(track_id, "overlap")

    def _submit_face(self, frame, left, top, right, bottom, track_id, mono_now):
        job = self._faces.begin_job(track_id, mono_now)
        if job is None:
            return
        self._emotion_busy = True
        snapshot = frame.copy()

        def _face_task():
            roi = self._face_recognizer.upper_person_region(snapshot, left, top, right, bottom)
            if roi is None:
                return None, (None, None)
            observation, aligned = self._face_recognizer.identify(roi)
            emotion = (detect_emotion_from_face(aligned)
                       if Config.EMOTION_DETECTION and aligned is not None
                       else (None, None))
            return (observation if Config.FACE_RECOGNITION else None), emotion

        def _on_face_done(fut):
            try:
                observation, emotion = fut.result()
                outcome = self._faces.finish_job(job, observation or FaceObservation(NO_FACE),
                                                 time.monotonic(), emotion)
                if outcome != "accepted":
                    print(f"[Face] Dropped a {outcome.replace('_', ' ')} result for track {job.track_id}")
            except Exception as e:
                print(f"[Face] Error: {e}")
            finally:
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
