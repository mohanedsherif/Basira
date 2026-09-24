"""
core/display.py — Video window with detection boxes, FPS, keyboard controls.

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

import cv2
import time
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
        self._muted      = False
        self._lang_cycle = ["both", "en", "ar"]
        self._lang_idx   = 0

    def run(self):
        print("[Display] Waiting for first frame...")
        while self.streamer.get_frame() is None:
            time.sleep(0.1)
        print("[Display] Stream active!")
        self._announce_start()

        last_frame_id = -1

        while True:
            # Always poll keyboard so OpenCV stays responsive
            key = cv2.waitKey(1) & 0xFF

            if key == ord('q'):
                break
            elif key == ord('s'):
                print("[Key] Scene summary requested")
                self.detector.request_scene_summary()
            elif key == ord('m'):
                self._muted = not self._muted
                self.voice.toggle_mute()
                print(f"[Key] Voice {'Muted' if self._muted else 'Unmuted'}")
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
            elif self.assistant and key == ord('a'):
                print("[Key] Voice question requested")
                self.assistant.ask_by_voice()
            elif self.assistant and key == ord('t'):
                print("[Key] Daily recap requested")
                self.assistant.recap()

            # Only redraw when a new frame has arrived from the stream
            frame, frame_id = self.streamer.get_frame_with_id()
            if frame is None or frame_id == last_frame_id:
                time.sleep(0.005)
                continue

            last_frame_id = frame_id
            boxes = self.detector.get_boxes()
            self._draw(frame, boxes)
            self._draw_hud(frame)
            cv2.imshow(Config.WINDOW_NAME, frame)

        cv2.destroyAllWindows()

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
                parts.append(f"{b['dist']}m")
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
            f"{'[MUTED]' if self._muted else '[SOUND ON]'}",
        ]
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
