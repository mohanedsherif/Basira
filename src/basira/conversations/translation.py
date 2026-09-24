"""
conversations/translation.py — Live translation of speech around the wearer.

"Basira, translate" turns it on: every sentence heard in another language is
translated into Config.TRANSLATE_TARGET and spoken. The wearer's own voice is
never translated (when speaker identification knows it).

The skip / translate decision mirrors Omi's classify_translation_need()
(backend/utils/translation_language.py): text already in the target language
is skipped. Omi calls Gemini or an NLLB server; Basira uses the local LLM with
Omi's translation prompt (see prompts.py).
"""

import queue
import threading

import requests

from ..config import Config
from .prompts import TRANSLATE_PROMPT

LANGUAGE_NAMES = {"ar": "Arabic", "en": "English", "fr": "French", "de": "German",
                  "es": "Spanish", "it": "Italian", "tr": "Turkish", "ur": "Urdu"}


def needs_translation(lang, target=None):
    """True when speech detected as `lang` is not already in the target language."""
    target = (target or Config.TRANSLATE_TARGET).split("-")[0].lower()
    return bool(lang) and lang.split("-")[0].lower() != target


class LiveTranslator:
    def __init__(self, llm, voice):
        self.llm     = llm
        self.voice   = voice
        self.enabled = False
        self._jobs   = queue.Queue(maxsize=5)   # drop lines rather than fall minutes behind
        self._running = False

    def start(self):
        self._running = True
        threading.Thread(target=self._run, daemon=True, name="translator").start()

    def stop(self):
        self._running = False

    def offer(self, text, lang, is_wearer=False):
        """Queue a heard sentence for translation if translation is on and it is needed."""
        if not self.enabled or is_wearer or not text.strip() or not needs_translation(lang):
            return False
        try:
            self._jobs.put_nowait(text)
        except queue.Full:
            return False
        return True

    def translate(self, text):
        target = LANGUAGE_NAMES.get(Config.TRANSLATE_TARGET, Config.TRANSLATE_TARGET)
        return self.llm.chat(TRANSLATE_PROMPT.format(language=target, text=text), json_out=False).strip()

    def _run(self):
        while self._running:
            try:
                text = self._jobs.get(timeout=1)
            except queue.Empty:
                continue
            try:
                translated = self.translate(text)
            except requests.RequestException as e:
                print(f"[Translate] LLM unavailable: {e}")
                continue
            if translated:
                print(f"[Translate] {text} -> {translated}")
                voice = Config.VOICE_AR if Config.TRANSLATE_TARGET.startswith("ar") else Config.VOICE_EN
                self.voice.say_raw(translated, voice)
