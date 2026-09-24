"""
assistant/llm.py — Client for the local vision LLM served by Ollama.
"""

import base64
import json
import re
import time

import cv2
import requests

from ..config import Config
from .prompts import SYSTEM_PROMPT

ARABIC_CHARS = re.compile(r"[؀-ۿ]")


def parse_bilingual(content):
    """Parse the model's {"en": ..., "ar": ...} reply; fall back to plain text."""
    try:
        data = json.loads(content)
        if isinstance(data, dict):
            en = str(data.get("en") or "").strip() or None
            ar = str(data.get("ar") or "").strip() or None
            if en or ar:
                return en, ar
    except (ValueError, TypeError):
        pass
    text = (content or "").strip()
    if ARABIC_CHARS.search(text):
        return None, text
    return text or None, None


class VisionLLM:
    """One chat call = system prompt + a user prompt, optionally with one image."""

    def __init__(self, url=None, model=None, timeout=None):
        self.url     = url or Config.OLLAMA_URL
        self.model   = model or Config.VISION_MODEL
        self.timeout = timeout or Config.LLM_TIMEOUT

    def chat(self, prompt, frame=None, json_out=True):
        """Return the reply text; raises requests.RequestException when Ollama is unavailable."""
        message = {"role": "user", "content": prompt}
        if frame is not None:
            message["images"] = [self.encode(frame)]
        body = {
            "model":    self.model,
            "messages": [{"role": "system", "content": SYSTEM_PROMPT}, message],
            "stream":   False,
            "options":  {"temperature": 0.2},
        }
        if json_out:
            body["format"] = "json"

        t0 = time.time()
        r = requests.post(f"{self.url}/api/chat", json=body, timeout=self.timeout)
        if r.status_code == 404:
            raise requests.RequestException(f"model '{self.model}' not found")
        r.raise_for_status()
        content = r.json()["message"]["content"]
        print(f"[Assistant] LLM reply in {time.time() - t0:.1f}s")
        return content

    @staticmethod
    def encode(frame):
        h, w = frame.shape[:2]
        if w > Config.LLM_IMAGE_WIDTH:
            frame = cv2.resize(frame, (Config.LLM_IMAGE_WIDTH, int(h * Config.LLM_IMAGE_WIDTH / w)))
        ok, jpg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
        return base64.b64encode(jpg.tobytes()).decode("ascii")

    @staticmethod
    def lang_instruction():
        """Suffix asking for a {"en", "ar"} JSON reply matching Config.LANGUAGE."""
        if Config.LANGUAGE == "en":
            keys = '{"en": "<answer in English>"}'
        elif Config.LANGUAGE == "ar":
            keys = '{"ar": "<answer in Arabic>"}'
        else:
            keys = '{"en": "<answer in English>", "ar": "<the same answer in Arabic>"}'
        return f"\n\nReply only with JSON in this form: {keys}"
