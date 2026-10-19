"""
ui/display.py — Video window with detection boxes, FPS, keyboard controls.

Keys:
  Q — quit
  S — speak scene summary
  M — mute / unmute voice
  + — increase confidence threshold
  - — decrease confidence threshold
  L — switch language (en / ar / both)
  D — AI scene description          (needs Ollama)
  R — read visible text aloud       (needs Ollama)
  A — ask a question by voice       (needs Ollama + mic)
  T — today's recap from memory     (needs Ollama)
"""

import time

import cv2
import numpy as np

from ..config import Config


class DisplayLoop:
    def __init__(self, streamer, detector, voice, assistant=None):
        self.streamer  = streamer
        self.detector  = detector
        self.voice     = voice
        self.assistant = assistant
        self._fps_time   = time.time()
        self._fps_count  = 0
        self._fps        = 0
        self._lang_cycle = ["both", "en", "ar"]
        self._lang_idx   = 0

    def run(self):
        print("[Display] Waiting for first frame...")
        wait_started = time.monotonic()
        announced = False
        unavailable_announced = False
        last_frame_id = -1
        try:
            while True:
                # A real window and keyboard polling exist even before the first
                # camera frame, so Q always works while a camera is disconnected.
                frame, frame_id = self.streamer.get_frame_with_id()
                if frame is None:
                    self._show_camera_status()
                    if (not unavailable_announced and
                            time.monotonic() - wait_started >= Config.CAMERA_FIRST_FRAME_TIMEOUT):
                        self.voice.say("Camera unavailable. Retrying.",
                                       "الكاميرا غير متاحة. أحاول مرة أخرى.", "high")
                        unavailable_announced = True
                elif not announced:
                    print("[Display] Stream active!")
                    self._announce_start()
                    announced = True

                key = cv2.waitKey(20 if frame is None else 1) & 0xFF
                if not self._handle_key(key):
                    break

                if frame is None or frame_id == last_frame_id:
                    time.sleep(0.005)
                    continue

                last_frame_id = frame_id
                boxes = self.detector.get_boxes()
                self._draw(frame, boxes)
                self._draw_hud(frame)
                cv2.imshow(Config.WINDOW_NAME, frame)
        finally:
            cv2.destroyAllWindows()

    def _handle_key(self, key):
        if key == ord('q'):
            return False
        if key == ord('s'):
            print("[Key] Scene summary requested")
            self.detector.request_scene_summary()
        elif key == ord('m'):
            muted = self.voice.toggle_mute()     # tone before muting, "Sound on" after unmuting
            print(f"[Key] Voice {'Muted' if muted else 'Unmuted'}")
        elif key == ord('+') or key == ord('='):
            Config.CONFIDENCE = min(0.95, round(Config.CONFIDENCE + 0.05, 2))
            print(f"[Key] Confidence: {Config.CONFIDENCE}")
        elif key == ord('-'):
            Config.CONFIDENCE = max(0.20, round(Config.CONFIDENCE - 0.05, 2))
            print(f"[Key] Confidence: {Config.CONFIDENCE}")
        elif key == ord('l'):
            self._lang_idx = (self._lang_idx + 1) % len(self._lang_cycle)
            Config.LANGUAGE = self._lang_cycle[self._lang_idx]
            print(f"[Key] Language: {Config.LANGUAGE}")
        elif self.assistant and key == ord('d'):
            print("[Key] AI scene description requested")
            self.assistant.describe()
        elif self.assistant and key == ord('r'):
            print("[Key] Read text requested")
            self.assistant.read_text()
        elif self.assistant and key == ord('x'):
            print("[Key] Stop reading")
            self.assistant.stop_reading()
        elif self.assistant and key == ord('a'):
            print("[Key] Voice question requested")
            self.assistant.ask_by_voice()
        elif self.assistant and key == ord('t'):
            print("[Key] Daily recap requested")
            self.assistant.recap()
        return True

    def _show_camera_status(self):
        status = self.streamer.connection_status() if hasattr(self.streamer, "connection_status") else {}
        canvas = np.zeros((360, 640, 3), dtype=np.uint8)
        cv2.putText(canvas, "Camera unavailable - retrying", (45, 150),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 200, 255), 2)
        detail = status.get("error") or status.get("status") or "waiting for first frame"
        cv2.putText(canvas, str(detail)[:70], (45, 190),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.45, (180, 180, 180), 1)
        cv2.putText(canvas, "Press Q to quit", (45, 235),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (230, 230, 230), 1)
        cv2.imshow(Config.WINDOW_NAME, canvas)

    def _announce_start(self):
        self.voice.say(
            "Smart glasses are ready",
            "النظارة الذكية جاهزة",
            "low"
        )

    def _draw(self, frame, boxes):
        for b in boxes:
            x1, y1, x2, y2 = b["coords"]
            color = Config.BOX_COLORS.get(b["priority"], (0, 255, 0))

            cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2)

            # Build label text
            parts = [b["label"]]
            if b.get("color_en"):
                parts[0] = f"{b['color_en']} {b['label']}"
            if b.get("dist"):
                # "~": an estimate; uncalibrated (no tools/calibrate run) it is rougher still
                parts.append(f"~{b['dist']}m" + ("" if Config.DISTANCE_CALIBRATED else "?"))
            parts.append(b["direction"])
            parts.append(f"{b['conf']:.0%}")
            if b.get("emotion_en"):
                parts.append(b["emotion_en"])

            label_txt = " | ".join(parts)

            # Background for text
            (tw, th), _ = cv2.getTextSize(
                label_txt, cv2.FONT_HERSHEY_SIMPLEX, 0.45, 1)
            cv2.rectangle(frame,
                          (x1, max(0, y1 - th - 10)),
                          (x1 + tw + 6, y1),
                          color, -1)
            cv2.putText(frame, label_txt,
                        (x1 + 3, max(10, y1 - 4)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 0, 0), 1)

    def _draw_hud(self, frame):
        h, w = frame.shape[:2]

        # FPS
        self._fps_count += 1
        now = time.time()
        if now - self._fps_time >= 1.0:
            self._fps       = self._fps_count
            self._fps_count = 0
            self._fps_time  = now

        # Top-left info panel
        info = [
            f"FPS: {self._fps}",
            f"Conf: {Config.CONFIDENCE:.0%}",
            f"Lang: {Config.LANGUAGE.upper()}",
            f"{'[MUTED]' if self.voice.muted else '[SOUND ON]'}",
        ]
        obstacles = self.detector.get_obstacles()
        if obstacles:
            info.append("Depth L/A/R: " + " ".join(
                f"{d:.1f}" if d < 10 else "far" for d in obstacles))
        for idx, line in enumerate(info):
            color = (0, 0, 255) if "[MUTED]" in line else (0, 255, 0)
            cv2.putText(frame, line, (10, 25 + idx * 22),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, color, 2)

        # Bottom controls hint
        hint = "S=Summary  M=Mute  L=Language  +/-=Confidence  Q=Quit"
        cv2.putText(frame, hint, (10, h - 10),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.4, (200, 200, 200), 1)
        if self.assistant:
            ai_hint = "AI: D=Describe  R=Read  A=Ask  T=Today"
            cv2.putText(frame, ai_hint, (10, h - 26),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.4, (200, 200, 200), 1)
