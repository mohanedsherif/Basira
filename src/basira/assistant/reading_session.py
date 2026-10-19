"""
assistant/reading_session.py — Speaks an OcrResult in chunks, with reading controls.

    session.load(result, intro=["ocr_unsure"])   start reading (stops anything being read)
    session.stop() / pause() / resume()          "stop reading" / "pause reading" / "continue reading"
    session.again() / slower() / next_paragraph() "read again" / "read slowly" / "read next paragraph"

Text is split into paragraphs → sentences → chunks of at most OCR_CHUNK_CHARS,
and each chunk into runs of one script, so Arabic is spoken with the Arabic
voice and English with the English voice, even inside one line. Words are
passed to TTS unchanged.

One chunk is queued at a time and the session waits for it to finish, so stop
and pause take effect within one chunk and replay comes from memory, never
from a new photo. A danger alert (car, "Stop! Obstacle ahead", SOS) cuts the
chunk off in the voice engine; the session waits for the alert to finish and
then repeats that chunk. The text is dropped after OCR_KEEP_RESULT_S.
"""

import re
import threading
import time
from dataclasses import dataclass

from ..config import Config
from ..speech.phrases import ASSISTANT_PHRASES
from ..vision.text_layout import letter_counts

MAX_INTERRUPTS = 5      # an alert may cut the same chunk off this often before reading pauses
CHUNK_TIMEOUT  = 90     # seconds: synthesis + playback of one chunk

_SENTENCE_END = re.compile(r"(?<=[.!?؟…;؛])\s+")


@dataclass
class Chunk:
    paragraph: int
    text: str


def split_sentences(text):
    out = []
    for line in re.split(r"\n+", text or ""):
        out += [s.strip() for s in _SENTENCE_END.split(line) if s.strip()]
    return out


def _split_long(sentence, max_chars):
    """Split an over-long sentence at commas, then at spaces; never inside a word."""
    if len(sentence) <= max_chars:
        return [sentence]
    parts, current = [], ""
    for piece in re.split(r"(?<=[,،])\s+|\s+", sentence):
        if current and len(current) + 1 + len(piece) > max_chars:
            parts.append(current); current = piece
        else:
            current = f"{current} {piece}" if current else piece
    if current:
        parts.append(current)
    return parts


def make_chunks(paragraphs, max_chars=None):
    max_chars = max_chars or Config.OCR_CHUNK_CHARS
    chunks = []
    for i, para in enumerate(paragraphs):
        current = ""
        for sentence in split_sentences(para):
            for piece in _split_long(sentence, max_chars):
                if current and len(current) + 1 + len(piece) > max_chars:
                    chunks.append(Chunk(i, current)); current = piece
                else:
                    current = f"{current} {piece}" if current else piece
        if current:
            chunks.append(Chunk(i, current))
    return chunks


def script_runs(text):
    """[(text, "ar"|"en")]: consecutive words of one script; numbers/punctuation join their neighbours."""
    runs, pending = [], []
    for word in text.split():
        ar, la = letter_counts(word)
        lang = None if not (ar or la) else ("ar" if ar >= la else "en")
        if lang is None:
            pending.append(word)
            continue
        if runs and runs[-1][1] == lang:
            runs[-1][0].extend(pending + [word])
        elif runs and pending:
            runs[-1][0].extend(pending)        # "Page 2 | صفحة": the number stays with what it follows
            runs.append([[word], lang])
        else:
            runs.append([pending + [word], lang])
        pending = []
    if pending:
        if runs:
            runs[-1][0].extend(pending)
        else:
            ar_default = letter_counts(text)[0] > 0 or Config.LANGUAGE == "ar"
            runs.append([pending, "ar" if ar_default else "en"])
    return [(" ".join(words), lang) for words, lang in runs]


class ReadingSession:
    def __init__(self, voice, clock=time.monotonic):
        self.voice   = voice
        self.clock   = clock
        self._lock   = threading.RLock()
        self._result = None
        self._chunks = []
        self._pos    = 0
        self._slow   = False
        self._gen    = 0
        self._playing = False
        self._paused  = False
        self._current = None          # Utterance being spoken
        self._used_at = 0.0
        self._intro, self._outro = [], []
        self.finished = threading.Event()   # set when a run ends for any reason (tests / callers)

    # ── State ─────────────────────────────────────────

    @property
    def active(self):
        """True while text is being read aloud (the mic then listens for reading controls only)."""
        return self._playing

    @property
    def paused(self):
        return self._paused

    @property
    def result(self):
        with self._lock:
            self._expire()
            return self._result

    def has_text(self):
        return self.result is not None

    def progress(self):
        with self._lock:
            n = len(self._chunks)
            para = self._chunks[min(self._pos, n - 1)].paragraph if n else 0
            return {"chunk": self._pos, "chunks": n, "paragraph": para,
                    "paragraphs": (self._chunks[-1].paragraph + 1) if n else 0,
                    "playing": self._playing, "paused": self._paused, "slow": self._slow}

    def _expire(self):
        if self._result is not None and not self._playing and \
                self.clock() - self._used_at > Config.OCR_KEEP_RESULT_S:
            self._drop()

    def _drop(self):
        self._result, self._chunks, self._pos = None, [], 0

    # ── Controls (all return quickly; reading runs on its own thread) ──

    def load(self, result, intro=(), outro=(), slow=False):
        with self._lock:
            self._halt()
            self._result = result
            self._chunks = make_chunks(result.paragraphs)
            self._pos, self._slow = 0, slow
            self._intro, self._outro = list(intro), list(outro)
            self._start()

    def stop(self):
        """Stop reading; "continue reading" can still pick up from here."""
        with self._lock:
            was = self._playing
            self._halt()
            self._paused = was or self._paused
            return was

    pause = stop

    def resume(self):
        with self._lock:
            self._expire()
            if self._result is None or self._pos >= len(self._chunks):
                return False
            if not self._playing:
                self._intro, self._outro = [], []
                self._start()
            return True

    def again(self, slow=None):
        with self._lock:
            self._expire()
            if self._result is None:
                return False
            self._halt()
            self._pos = 0
            if slow is not None:
                self._slow = slow
            self._intro, self._outro = [], []
            self._start()
            return True

    def slower(self):
        """Slow down: the current chunk again, slowly (or the whole text if finished)."""
        with self._lock:
            self._expire()
            if self._result is None:
                return False
            self._halt()
            self._slow = True
            if self._pos >= len(self._chunks):
                self._pos = 0
            self._intro, self._outro = [], []
            self._start()
            return True

    def next_paragraph(self):
        with self._lock:
            self._expire()
            if self._result is None:
                return False
            current = self._chunks[min(self._pos, len(self._chunks) - 1)].paragraph if self._chunks else 0
            nxt = next((i for i, c in enumerate(self._chunks) if c.paragraph > current), None)
            if nxt is None:
                return False
            self._halt()
            self._pos = nxt
            self._intro, self._outro = [], []
            self._start()
            return True

    def clear(self):
        """Stop and forget the text (shutdown, privacy)."""
        with self._lock:
            self._halt()
            self._drop()
            self._paused = False

    # ── Playback thread ───────────────────────────────

    def _halt(self):
        self._gen += 1
        self._playing = False
        self.finished.set()
        if self._current is not None:
            self.voice.cancel(self._current)
            self._current = None

    def _start(self):
        self._gen += 1
        self._playing, self._paused = True, False
        self._used_at = self.clock()
        self.finished.clear()
        threading.Thread(target=self._run, args=(self._gen,), daemon=True, name="reading").start()

    def _live(self, gen):
        return gen == self._gen

    def _say_phrases(self, keys, gen):
        for key in keys:
            if not self._live(gen):
                return
            self.voice.say(*ASSISTANT_PHRASES[key], "high")
        if keys:
            self.voice.wait_until_idle(timeout=8)

    def _run(self, gen):
        try:
            self._say_phrases(self._intro, gen)
            interrupts = 0
            while True:
                with self._lock:
                    if not self._live(gen):
                        return
                    if self._pos >= len(self._chunks):
                        self._playing = False
                        outro = self._outro
                        break
                    chunk, slow = self._chunks[self._pos], self._slow
                reason = self._speak_chunk(chunk.text, slow, gen)
                with self._lock:
                    if not self._live(gen):
                        return
                    self._used_at = self.clock()
                    if reason == "played":
                        self._pos += 1
                        interrupts = 0
                        continue
                    if reason in ("muted", "cancelled"):
                        return
                    if reason == "failed":
                        self._playing = False
                        failed = True
                    else:                                  # interrupted by an alert
                        interrupts += 1
                        failed = False
                        if interrupts > MAX_INTERRUPTS:
                            self._paused = True
                            print("[Reading] Paused: alerts kept interrupting")
                            return
                if failed:
                    no_voice = Config.OCR_TTS_LOCAL_ONLY and not self.voice.local_tts_available()
                    self.voice.say(*ASSISTANT_PHRASES["ocr_no_voice" if no_voice else "ocr_failed"], "high")
                    return
                self.voice.wait_until_idle(timeout=10)     # let the alert finish, then repeat the chunk
            if self._live(gen):
                self._say_phrases(outro, gen)
        finally:
            with self._lock:
                if self._live(gen):          # a superseded run must not signal the newer one
                    self._playing = False
                    self.finished.set()

    def _speak_chunk(self, text, slow, gen):
        """Speak one chunk run by run; returns played | interrupted | cancelled | muted | failed."""
        for run_text, lang in script_runs(text):
            voice = Config.VOICE_AR if lang == "ar" else Config.VOICE_EN
            with self._lock:
                if not self._live(gen):
                    return "cancelled"
                utt = self.voice.speak(run_text, voice, slow=slow, local_only=Config.OCR_TTS_LOCAL_ONLY)
                self._current = utt
            deadline = self.clock() + CHUNK_TIMEOUT
            while not utt.done.wait(0.1):
                if not self._live(gen):
                    self.voice.cancel(utt)
                    return "cancelled"
                if self.clock() > deadline:
                    self.voice.cancel(utt)
                    return "failed"
            with self._lock:
                if self._current is utt:
                    self._current = None
            if utt.reason != "played":
                return utt.reason
        return "played"
