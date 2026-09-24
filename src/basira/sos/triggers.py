"""
sos/triggers.py — Hardware- and model-free SOS trigger logic.

  match_sos_phrase(text)  deliberate phrase match on a *final* transcript:
                          "Basira, help" / "يا بصيرة، إلحقني" → "en" / "ar", else None
  LongPressDetector       press/release events → short / hold / long-press callbacks,
                          measured with a monotonic clock; shared by the GPIO button
                          and the Omi button adapters.

No LLM, no cloud intent classifier and no fuzzy matching: the whole utterance
must be the SOS phrase (optionally with "hey"/"please"/"me"), so sentences that
merely contain "help" — "can you help me read this", "don't say Basira help" —
never trigger.
"""

import re
import threading
import time
import unicodedata

from ..config import Config

_AR_DIACRITICS = re.compile("[ؐ-ًؚ-ٰٟۖ-ۭـ]")   # tashkeel + tatweel
_AR_LETTERS = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ة": "ه", "ى": "ي"})
_NON_WORD = re.compile(r"[^\w\s]+")


def normalize(text):
    """Lower case, no punctuation / Arabic diacritics / letter variants, single spaces."""
    t = unicodedata.normalize("NFKC", text or "").lower()
    t = _AR_DIACRITICS.sub("", t).translate(_AR_LETTERS)
    t = _NON_WORD.sub(" ", t)
    return " ".join(t.split())


def _wake_words(arabic):
    words = {normalize(w) for w in Config.WAKE_WORDS} | ({"بصيره"} if arabic else {"basira"})
    words = {w for w in words if bool(re.search(r"[؀-ۿ]", w)) == arabic}
    return "|".join(sorted(map(re.escape, words), key=len, reverse=True))


_EN = re.compile(r"^(?:(?:hey|ok|okay)\s+)?(?:%s)\s+(?:please\s+)?help(?:\s+help)?(?:\s+me)?(?:\s+please)?$"
                 % _wake_words(False))
_AR = re.compile(r"^(?:يا\s*)?(?:%s)\s+(?:ال|ا)?حق(?:ني|يني)$" % _wake_words(True))


def match_sos_phrase(text):
    """"en" / "ar" when the whole utterance is an SOS phrase, otherwise None."""
    t = normalize(text)
    if _EN.match(t):
        return "en"
    if _AR.match(t):
        return "ar"
    return None


class LongPressDetector:
    """
    One physical button → short press, optional hold, and a long press that
    fires *while still held*, exactly once per press.

        press ─┬─ release < hold_ms          → on_short()
               ├─ release in [hold_ms, long) → on_hold()     (only if on_hold given)
               └─ held ≥ long_ms             → on_long() once; the release does nothing

    Press events while already pressed are duplicates and are ignored; a press
    within debounce_ms of the last release is contact bounce and is ignored.
    cancel() (disconnect / shutdown) drops a pending long press without firing.
    `clock` and `timer_factory` are injectable so tests need no real time.
    """

    def __init__(self, on_long, on_short=None, on_hold=None, long_ms=None, hold_ms=None,
                 debounce_ms=50, clock=time.monotonic, timer_factory=threading.Timer, name="button"):
        self.on_long, self.on_short, self.on_hold = on_long, on_short, on_hold
        self.long_s     = (Config.SOS_LONG_PRESS_MS if long_ms is None else long_ms) / 1000
        self.hold_s     = None if hold_ms is None else hold_ms / 1000
        self.debounce_s = debounce_ms / 1000
        self.clock      = clock
        self.timer_factory = timer_factory
        self.name       = name
        self._lock      = threading.Lock()
        self._pressed   = False
        self._fired     = False
        self._start     = 0.0
        self._released  = None
        self._timer     = None
        self._press_id  = 0

    @property
    def pressed(self):
        return self._pressed

    def press(self):
        with self._lock:
            now = self.clock()
            if self._pressed:
                return                                           # duplicate press event
            if self._released is not None and now - self._released < self.debounce_s:
                return                                           # contact bounce
            self._pressed, self._fired, self._start = True, False, now
            self._press_id += 1
            press_id = self._press_id
            self._timer = self.timer_factory(self.long_s, self._on_timer, args=(press_id,))
            self._timer.daemon = True
            self._timer.start()

    def release(self):
        with self._lock:
            if not self._pressed:
                return                                           # release without press: ignore
            now = self.clock()
            self._pressed, self._released = False, now
            self._cancel_timer()
            if self._fired:
                return                                           # long press already handled
            held = now - self._start
            if held >= self.long_s:                              # timer thread was late
                self._fired = True
                action = self.on_long
            elif self.hold_s is not None and held >= self.hold_s and self.on_hold:
                action = self.on_hold
            else:
                action = self.on_short
        self._run(action)

    def cancel(self):
        """Forget a press in progress (device disconnected / shutting down)."""
        with self._lock:
            self._pressed = False
            self._cancel_timer()

    def _on_timer(self, press_id):
        with self._lock:
            if not self._pressed or self._fired or press_id != self._press_id:
                return
            remaining = self.long_s - (self.clock() - self._start)
            if remaining > 0:                                    # timer woke early: never fire early
                self._timer = self.timer_factory(remaining, self._on_timer, args=(press_id,))
                self._timer.daemon = True
                self._timer.start()
                return
            self._fired = True
        self._run(self.on_long)

    def _cancel_timer(self):
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _run(self, action):
        if action is None:
            return
        try:
            action()
        except Exception as e:
            print(f"[SOS] {self.name} action failed: {type(e).__name__}")
