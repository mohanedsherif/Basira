"""
perception/scene_describer.py — On-demand scene description from a local Ollama vision model.

Only ever runs when the user asks. It is a separate process with its own memory, called from
a worker thread, so a slow or crashed model cannot delay an obstacle warning.
"""

import base64

import cv2
import requests

from ..config import Config

MAX_SIDE = 768
PROMPTS = {
    "en": "Describe this scene for a blind person in two short sentences. Mention people, "
          "obstacles and where they are. Do not guess distances.",
    "ar": "صف هذا المشهد لشخص كفيف في جملتين قصيرتين. اذكر الأشخاص والعوائق وأماكنهم. لا تخمن المسافات.",
}


class SceneDescriber:
    @property
    def enabled(self):
        return Config.SCENE_VLM_ENABLED

    @staticmethod
    def _encode(frame):
        h, w = frame.shape[:2]
        scale = MAX_SIDE / max(h, w)
        if scale < 1:
            frame = cv2.resize(frame, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
        ok, jpeg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
        if not ok:
            raise RuntimeError("could not encode the frame")
        return base64.b64encode(jpeg.tobytes()).decode("ascii")

    def describe(self, frame, language="en"):
        if frame is None:
            raise RuntimeError("no camera frame")
        response = requests.post(
            f"{Config.OLLAMA_URL.rstrip('/')}/api/generate",
            json={"model": Config.OLLAMA_MODEL, "prompt": PROMPTS[language],
                  "images": [self._encode(frame)], "stream": False},
            timeout=(3.0, Config.SCENE_VLM_TIMEOUT),
        )
        response.raise_for_status()
        text = response.json().get("response", "").strip()
        if not text:
            raise RuntimeError("the model returned no text")
        return text
