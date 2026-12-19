"""
speech/voice.py — Non-blocking voice engine.
Supports English + Arabic. Priority queue with interrupt. Offline speech with audio caching.

Callers never wait: say() only queues. The voice thread picks the most urgent item, plays
it from cache or synthesises it offline, and any more urgent item interrupts playback.
Alerts expire quickly, because a late warning is misleading. Reading text aloud does not:
those items survive alerts and resume afterwards.

Queued is not spoken: an item can be dropped by the queue cap, drained by a more urgent alert,
expire during a slow synthesis, be interrupted, or meet a dead audio output. A caller that must
know passes on_done to say(); it is told exactly once what happened (SPOKEN or a reason). on_start
tells it when the audio begins.
"""

import argparse
import asyncio
import hashlib
import itertools
import os
import queue
import threading
import time
from collections import deque
from dataclasses import dataclass, field

from ..config import Config
from ..inference.metrics import latency_summary
from . import phrases
from .tts import build_engines, build_player

PRIORITY_ORDER = {"danger": 0, "high": 1, "medium": 2, "reading": 2.5, "low": 3}
MAX_QUEUE_SIZE = 2
LANG_OF_VOICE = {Config.VOICE_EN: "en", Config.VOICE_AR: "ar"}

# What became of a say(), as told to its on_done callback. Only SPOKEN means it was played to the end.
SPOKEN, INTERRUPTED, EXPIRED, SUPERSEDED = "spoken", "interrupted", "expired", "superseded"
QUEUE_FULL, DUPLICATE, MUTED, INVALID, FAILED = "queue_full", "duplicate", "muted", "invalid", "failed"


# The same, as the life of an announcement: queued -> (started) -> one of these four.
QUEUED, STARTED, COMPLETED, DISCARDED = "queued", "started", "completed", "discarded"


def delivery_status(outcome):
    """COMPLETED (heard to the end), INTERRUPTED (cut off), EXPIRED (too old before it could start)
    or DISCARDED (never played for another reason; the outcome names it)."""
    return {SPOKEN: COMPLETED, INTERRUPTED: INTERRUPTED, EXPIRED: EXPIRED}.get(outcome, DISCARDED)


class Delivery:
    """Reports the outcome of one say() once, when all its messages (one per language) are over.
    It counts as spoken when at least one language was played to the end."""

    def __init__(self, messages, callback, on_start=None):
        self._left, self._callback, self._spoken = messages, callback, False
        self._on_start = on_start
        self._lock = threading.Lock()

    def started(self):
        """The audio of one message begins. Told once, for the first language."""
        with self._lock:
            callback, self._on_start = self._on_start, None
        if callback is not None:
            self._tell(callback)

    def settle(self, outcome):
        with self._lock:
            self._left -= 1
            self._spoken = self._spoken or outcome == SPOKEN
            if self._left != 0:
                return
        if self._callback is not None:
            self._tell(self._callback, SPOKEN if self._spoken else outcome)

    @staticmethod
    def _tell(callback, *args):
        try:
            callback(*args)
        except Exception as e:                  # a caller's bookkeeping must never stop the voice
            print(f"[Voice] delivery callback failed: {type(e).__name__}: {e}")


@dataclass
class Speech:
    text: str
    voice: str
    priority: float
    queued_at: float
    ttl: float
    persist: bool = False      # reading aloud: survives alerts instead of being dropped
    alt_text: str = None       # English wording if this language cannot be synthesised
    audio: str = None          # path of ready-to-play audio, once found or synthesised
    keep: bool = True          # False: a one-off file, deleted after playing
    delivery: Delivery = None  # told once what became of this item
    valid: object = None       # callable: False = no longer true, do not say it
    # Expiry uses this clock: the Pi's wall clock jumps when it gets the time from the network, which
    # could keep an old warning alive (or drop a new one).
    queued_mono: float = field(default_factory=time.monotonic)
    # A close-range "stop immediately": it may cut off a playing sentence of its own priority (a
    # vehicle description is also "danger"), but never another such warning, a reading or a
    # system/SOS message.
    preempt: bool = False


URGENT_PRIORITY = PRIORITY_ORDER["high"]   # danger and high are synthesised on their own lane


class VoiceEngine:
    """Playback and synthesis run on separate threads.

    `_queue` holds items to play. The playback thread (`_run`) plays items whose audio is
    ready (cached, or synthesised already) and never synthesises itself. Anything else goes to
    a synthesis lane: "urgent" for danger/high, "bulk" for the rest (including long OCR text).
    A finished item returns to `_queue`. So a danger alert is never stuck behind the synthesis
    of a long sentence, and while an urgent alert is being synthesised the playback thread
    does not start lower-priority speech.
    """

    def __init__(self):
        self._queue            = queue.PriorityQueue()
        self._seq              = itertools.count()
        self._lock             = threading.Lock()   # guards _in_queue, counters and queue rewrites
        self._running          = False
        self._thread           = None
        self._lanes            = {"urgent": queue.PriorityQueue(), "bulk": queue.PriorityQueue()}
        self._lane_threads     = []
        self._synthesising     = 0      # alerts (not readings) inside a synthesis lane
        self._urgent_pending   = 0      # items in the urgent lane, waiting or in progress
        self._drain_marks      = deque(maxlen=32)   # (priority, time) of recent drains
        self._in_queue         = set()  # texts queued, being synthesised or ready to play
        self._prewarming       = False  # one background prewarm at a time
        self._prewarm_again    = False  # the language changed during a prewarm
        self._name_phrases     = frozenset()   # (text, voice) for enrolled people, see prepare_names
        self._muted            = False
        self._playing_priority = 999
        self._playing_item     = None
        self._interrupt        = threading.Event()
        self._loop             = None   # persistent asyncio event loop, cloud voices only
        self._engines          = build_engines()
        self._player           = build_player()
        self.spoken_count      = 0
        self.failed_count      = 0
        self.last_error        = None
        self.spoken_log        = deque(maxlen=200)   # most recent sentences actually handled
        self.start_latency_ms  = deque(maxlen=200)   # say() until the audio starts
        # The most recent text read aloud (OCR): when its audio started and how long after it was
        # queued. Per reading, for the OCR validation (scripts/evaluation/cloud_ocr_session.py).
        self.last_reading_start = None
        os.makedirs(Config.AUDIO_CACHE_DIR, exist_ok=True)

    def start(self):
        self._running = True
        self._cacheable = self._cacheable_phrases()
        self._prune_cache()

        if Config.TTS_ALLOW_CLOUD:
            # Dedicated asyncio loop shared by the voice and prewarm threads, so event loops
            # are not created and destroyed per call.
            self._loop = asyncio.new_event_loop()
            threading.Thread(target=self._loop.run_forever,
                             daemon=True, name="voice-asyncio").start()

        for engine in self._engines:
            if hasattr(engine, "warm"):
                threading.Thread(target=engine.warm, daemon=True, name="voice-warm").start()

        self._thread = threading.Thread(target=self._run, daemon=True, name="voice")
        self._thread.start()
        self._lane_threads = [
            threading.Thread(target=self._synthesis_worker, args=(lane,), daemon=True,
                             name=f"voice-synth-{lane}")
            for lane in self._lanes
        ]
        for thread in self._lane_threads:
            thread.start()
        print("[Voice] Engine started — language:", Config.LANGUAGE,
              "| offline engines:", ", ".join(e.name for e in self._engines) or "none")

        if Config.PREWARM_AUDIO:
            self.language_changed()

    def stop(self):
        self._running = False
        self._interrupt.set()
        for thread in (self._thread, *self._lane_threads):
            if thread and thread is not threading.current_thread():
                # A synthesis lane may be inside an engine call (espeak has a 15 s timeout);
                # the threads are daemons, so do not hold shutdown hostage to it.
                thread.join(timeout=3.0 if thread is self._thread else 1.0)
        if self._loop:
            self._loop.call_soon_threadsafe(self._loop.stop)
        self._player.close()

    def mute(self):
        """Silence everyday speech. Danger, system and SOS messages still play (MUTE_EXEMPT)."""
        self._muted = True
        self.say(*phrases.MUTED, "high")

    def unmute(self):
        self._muted = False
        self.say(*phrases.UNMUTED, "high")

    def toggle_mute(self):
        if self._muted:
            self.unmute()
        else:
            self.mute()
        print(f"[Voice] {'Muted (danger warnings stay on)' if self._muted else 'Unmuted'}")

    @property
    def muted(self):
        return self._muted

    def status(self):
        return {
            "running": self._running,
            "muted": self._muted,
            "audio_output_ok": self._player.ok,
            "engines": [e.name for e in self._engines],
            "spoken": self.spoken_count,
            "failed": self.failed_count,
            "last_error": self.last_error,
            "start_latency_ms": latency_summary(self.start_latency_ms),
            "last_reading_start": self.last_reading_start,
        }

    def _cuts_in(self, priority, preempt):
        """Should a sentence of this priority stop what is playing now?"""
        if priority < self._playing_priority:
            return True
        playing = self._playing_item
        return bool(preempt and playing is not None and playing.priority == priority and not playing.preempt
                    and not playing.persist and playing.text not in phrases.MUTE_EXEMPT)

    def say(self, en_text, ar_text=None, priority="medium", on_done=None, valid=None, on_start=None,
            preempt=False):
        """Queue a sentence. on_done(outcome) is called exactly once, from any thread (possibly
        before say() returns), and must not block; on_start() at most once before it, when the audio
        begins. valid() is asked again just before synthesis and
        before playback: when it has become False the sentence is dropped (INVALID)."""
        if self._muted and priority != "danger" and en_text not in phrases.MUTE_EXEMPT:
            if on_done:
                Delivery(1, on_done).settle(MUTED)
            return

        p = PRIORITY_ORDER.get(priority, 2)
        preempt = bool(preempt) and priority == "danger"

        if self._cuts_in(p, preempt):
            self._interrupt.set()
        self._drain_lower_priority(p)

        # System and SOS messages (camera back, "emergency alert sent", ...) say what the device
        # is doing; they must neither be dropped by the alert cap nor expire behind a long
        # warning the way a stale "chair ahead" should.
        system = en_text in phrases.MUTE_EXEMPT
        if priority != "danger" and not system and self._alerts_waiting() >= MAX_QUEUE_SIZE:
            if on_done:
                Delivery(1, on_done).settle(QUEUE_FULL)
            return

        if priority == "danger":
            ttl = max(Config.DANGER_TTL, Config.SYSTEM_TTL) if system else Config.DANGER_TTL
        else:
            ttl = Config.SYSTEM_TTL if system else Config.SPEECH_TTL
        if Config.LANGUAGE == "en" or ar_text is None:
            messages = [(en_text, Config.VOICE_EN, None)]
        elif Config.LANGUAGE == "ar":
            messages = [(ar_text, Config.VOICE_AR, en_text)]
        else:
            messages = [(en_text, Config.VOICE_EN, None), (ar_text, Config.VOICE_AR, None)]

        delivery = Delivery(len(messages), on_done, on_start) if on_done or on_start else None
        for text, voice, alt in messages:
            item = Speech(text, voice, p, time.time(), ttl, alt_text=alt, delivery=delivery, valid=valid,
                          preempt=preempt)
            if not self._enqueue(item):
                self._settle(item, DUPLICATE)

    def say_en_only(self, text, priority="medium", persist=False):
        self._say_one(text, Config.VOICE_EN, priority, persist)


    def read_aloud(self, text, language="en"):
        """Long-form text (OCR, scene description): kept until spoken, yields to alerts."""
        self._say_one(text, Config.VOICE_AR if language == "ar" else Config.VOICE_EN, "reading", True)

    def _say_one(self, text, voice, priority, persist):
        if self._muted:
            return
        ttl = Config.READING_TTL if persist else Config.SPEECH_TTL
        self._enqueue(Speech(text, voice, PRIORITY_ORDER.get(priority, 2), time.time(), ttl, persist))

    # ── Helpers ───────────────────────────────────────────────

    def _enqueue(self, item):
        """Queue an item unless the same text is already on its way. Returns True if queued."""
        with self._lock:
            # Alerts are de-duplicated; read text is not: a sign may repeat a line ("EXIT ... EXIT"),
            # and every line the reader found is spoken (audit GAP-OCR-08).
            if item.text in self._in_queue and not item.persist:
                return False
            self._in_queue.add(item.text)
            self._queue.put((item.priority, next(self._seq), item))
            return True

    def _alerts_waiting(self):
        """Alerts not yet spoken: queued ones and those still being synthesised."""
        with self._lock:
            return self._synthesising + sum(1 for _, _, item in list(self._queue.queue) if not item.persist)

    def _superseded(self, item):
        """A more urgent alert was said after this one was queued (it would have been drained
        had it been in the queue rather than in a synthesis lane at the time)."""
        return not item.persist and any(item.priority > p and item.queued_at <= t
                                        for p, t in list(self._drain_marks))

    def _expired(self, item):
        return time.monotonic() - item.queued_mono > item.ttl

    def _why_not(self, item):
        """The reason this item must not be said any more, or None."""
        if self._expired(item):
            return EXPIRED
        if self._superseded(item):
            return SUPERSEDED
        if item.valid is not None and not item.valid():
            return INVALID
        return None

    @staticmethod
    def _settle(item, outcome):
        """Tell the caller what became of the item, once. Never called with self._lock held."""
        delivery, item.delivery = item.delivery, None
        if delivery is not None:
            delivery.settle(outcome)

    def _discard(self, item, outcome):
        """Forget an item that will not be played, and delete its one-off audio."""
        with self._lock:
            self._in_queue.discard(item.text)
        self._delete_unkept(item)
        self._settle(item, outcome)

    @staticmethod
    def _delete_unkept(item):
        if item.audio and not item.keep:
            try:
                os.remove(item.audio)
            except OSError:
                pass

    def _drain_lower_priority(self, threshold_p):
        dropped = []
        with self._lock:
            self._drain_marks.append((threshold_p, time.time()))
            kept = []
            while not self._queue.empty():
                try:
                    entry = self._queue.get_nowait()
                except queue.Empty:
                    break
                if entry[0] <= threshold_p or entry[2].persist:
                    kept.append(entry)
                else:
                    self._in_queue.discard(entry[2].text)
                    self._delete_unkept(entry[2])
                    dropped.append(entry[2])
            for entry in kept:
                self._queue.put(entry)
        for item in dropped:
            self._settle(item, SUPERSEDED)

    def _cache_path(self, text, voice):
        key = hashlib.md5(f"{voice}:{text}".encode()).hexdigest()
        return os.path.join(Config.AUDIO_CACHE_DIR, f"{key}.mp3")

    def _offline_cache_path(self, text, lang):
        key = hashlib.md5(f"offline:{lang}:{Config.VOICE_RATE}:{text}".encode()).hexdigest()
        return os.path.join(Config.AUDIO_CACHE_DIR, f"{key}.wav")

    @staticmethod
    def _languages_in_use():
        return {"en": ("en",), "ar": ("ar",)}.get(Config.LANGUAGE, ("en", "ar"))

    def _cacheable_phrases(self, languages=("en", "ar")):
        """Fixed sentences worth keeping on disk, in the given languages. Caching decisions
        use both languages, so a language switched at runtime is cached like the start one."""
        from ..perception.distance import load_calibration, spoken_distance_model
        requested = Config.DETECT_OBJECTS.lower()
        if requested in ("all", "*"):
            active_objects = set(Config.OBJECTS)
        elif requested:
            active_objects = {
                label.strip() for label in requested.split(",")
                if label.strip() in Config.OBJECTS
            }
        elif Config.LOW_LATENCY:
            active_objects = {
                label for label, (priority, _, _, _) in Config.OBJECTS.items()
                if priority in ("danger", "high", "medium")
            }
        else:
            active_objects = set(Config.OBJECTS)

        distances = ([0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5, 5.0, 6.0, 7.0, 8.0]
                     if load_calibration() or spoken_distance_model() else [])
        phrase_set = set()
        for en, ar in phrases.all_fixed_phrases(active_objects, distances):
            if "en" in languages:
                phrase_set.add((en, Config.VOICE_EN))
            if "ar" in languages:
                phrase_set.add((ar, Config.VOICE_AR))
        return phrase_set

    def _should_cache(self, text, voice):
        if not hasattr(self, "_cacheable"):
            self._cacheable = self._cacheable_phrases()
        return (text, voice) in self._cacheable or (text, voice) in self._name_phrases

    def _prune_cache(self):
        max_files = max(0, int(Config.AUDIO_CACHE_MAX_FILES))
        try:
            names = os.listdir(Config.AUDIO_CACHE_DIR)
            for name in names:
                if name.endswith(".tmp"):       # left behind by a crash or a failed download
                    try:
                        os.remove(os.path.join(Config.AUDIO_CACHE_DIR, name))
                    except OSError:
                        pass
            if max_files == 0:
                return
            files = [
                os.path.join(Config.AUDIO_CACHE_DIR, name)
                for name in names
                if name.endswith((".mp3", ".wav"))
            ]
            overflow = len(files) - max_files
            if overflow <= 0:
                return
            files.sort(key=lambda path: os.path.getmtime(path))
            for path in files[:overflow]:
                try:
                    os.remove(path)
                except OSError:
                    pass
            print(f"[Voice] Audio cache pruned: removed {overflow} old files")
        except OSError:
            pass

    # ── Cloud voices (optional, needs internet) ───────────────

    async def _generate(self, text, voice, path):
        tmp = f"{path}.{threading.get_ident()}.tmp"
        try:
            try:
                import edge_tts
                comm = edge_tts.Communicate(text, voice=voice, rate=Config.VOICE_RATE)
                await comm.save(tmp)
                if not (os.path.exists(tmp) and os.path.getsize(tmp) > 500):
                    raise RuntimeError("edge_tts output too small")
            except Exception as e:
                try:
                    from gtts import gTTS
                    lang = "ar" if "ar-" in voice else "en"
                    gTTS(text, lang=lang).save(tmp)
                except Exception as e2:
                    print(f"[Voice] Cloud TTS failed ({e} / {e2})")
                    return
            if os.path.exists(tmp) and os.path.getsize(tmp) > 500:
                os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    def _generate_background(self, text, voice, path):
        """Fire-and-forget cloud generation — never blocks the voice thread."""
        future = asyncio.run_coroutine_threadsafe(
            self._generate(text, voice, path), self._loop)
        future.add_done_callback(lambda _future: self._prune_cache())

    # ── Offline synthesis ─────────────────────────────────────

    def _synthesize(self, text, lang, path):
        """Try each offline engine until one writes `path`. Returns the engine name or None."""
        tmp = f"{path}.{threading.get_ident()}.tmp"
        try:
            for engine in self._engines:
                try:
                    if engine.synthesize(text, lang, tmp) and os.path.getsize(tmp) > 44:
                        os.replace(tmp, path)
                        return engine.name
                except Exception as e:
                    self.last_error = f"{engine.name}: {type(e).__name__}: {e}"
                    print(f"[Voice] {self.last_error}")
            return None
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    def _cached_audio(self, text, voice):
        """Path of audio that already exists for this sentence, or None. Never synthesises."""
        for path in (self._cache_path(text, voice),
                     self._offline_cache_path(text, LANG_OF_VOICE.get(voice, "en"))):
            if os.path.exists(path):
                return path
        return None

    def _audio_file(self, text, voice):
        """(path, keep) for ready-to-play audio, synthesising it if needed; (None, False) on failure."""
        cloud_path = self._cache_path(text, voice)
        if os.path.exists(cloud_path):
            return cloud_path, True

        cacheable = self._should_cache(text, voice)
        if self._loop is not None and cacheable:
            self._generate_background(text, voice, cloud_path)

        lang = LANG_OF_VOICE.get(voice, "en")
        offline_path = self._offline_cache_path(text, lang)
        if os.path.exists(offline_path):
            return offline_path, True
        if not cacheable:
            # One-off text (OCR, scene): a private file, so two lanes or a cache hit can never
            # delete each other's audio.
            offline_path = f"{offline_path}.{next(self._seq)}.wav"
        if self._synthesize(text, lang, offline_path):
            return offline_path, cacheable
        return None, False

    # ── Playback ──────────────────────────────────────────────

    def _play(self, path, priority_level, item=None):
        # Clear before publishing the priority: a more urgent say() landing in between then
        # sees "idle", sets the flag, and still stops this sentence.
        self._interrupt.clear()
        self._playing_item = item
        self._playing_priority = priority_level
        try:
            result = self._player.play(path, self._interrupt.is_set)
        finally:
            self._playing_priority = 999
            self._playing_item = None
        if result == "corrupt":
            try:
                os.remove(path)
            except OSError:
                pass
        return result

    def _play_item(self, item):
        with self._lock:
            self._in_queue.discard(item.text)
        now = time.time()
        self.start_latency_ms.append((now - item.queued_at) * 1000)
        if item.priority == PRIORITY_ORDER["reading"]:
            self.last_reading_start = {"at": round(now, 3), "queued_at": round(item.queued_at, 3),
                                       "latency_ms": round((now - item.queued_at) * 1000)}
        if item.delivery is not None:
            item.delivery.started()
        result = self._play(item.audio, item.priority, item)
        # The callback comes last, so a caller that reacts to it sees the counters already updated.
        outcome = {"done": SPOKEN, "interrupted": INTERRUPTED}.get(result, FAILED)
        if result in ("done", "interrupted"):
            self.spoken_count += 1
            self.spoken_log.append(item.text)
        else:
            self.failed_count += 1
            self.last_error = f"playback: {result}"
        if result == "corrupt":
            item.audio = None                       # _play deleted it; resynthesise if resumed
        if result == "interrupted" and item.persist and self._running and self._enqueue(item):
            return                                  # resumes later with the same audio
        self._delete_unkept(item)
        self._settle(item, outcome)

    # ── Synthesis lanes ───────────────────────────────────────

    def _send_to_synthesis(self, item):
        lane = "urgent" if item.priority <= URGENT_PRIORITY else "bulk"
        with self._lock:
            if not item.persist:
                self._synthesising += 1
            if lane == "urgent":
                self._urgent_pending += 1
        self._lanes[lane].put((item.priority, next(self._seq), item))

    def _synthesis_worker(self, lane):
        work = self._lanes[lane]
        while self._running:
            try:
                _, _, item = work.get(timeout=0.2)
            except queue.Empty:
                continue
            ready, outcome = False, FAILED
            try:
                outcome = self._why_not(item)
                if outcome:
                    continue
                outcome = FAILED
                path, keep = self._audio_file(item.text, item.voice)
                if path is None and item.alt_text:
                    path, keep = self._audio_file(item.alt_text, Config.VOICE_EN)
                if path is None:
                    self.failed_count += 1
                    # Fixed phrases are named; one-off text (a reading) never goes to the log.
                    said = item.text[:40] if self._should_cache(item.text, item.voice) \
                        else f"<{len(item.text)} characters>"
                    self.last_error = f"no speech engine could say: {said}"
                    print(f"[Voice] {self.last_error}")
                    continue
                item.audio, item.keep = path, keep
                outcome = self._why_not(item)
                ready = outcome is None
            except Exception as e:
                self.failed_count += 1
                self.last_error = f"{type(e).__name__}: {e}"
                print(f"[Voice] Synthesis error ({lane}): {self.last_error}")
            finally:
                with self._lock:
                    if not item.persist:
                        self._synthesising -= 1
                    if lane == "urgent":
                        self._urgent_pending -= 1
                    if ready:
                        # Back to the playback queue; the text is still in _in_queue.
                        self._queue.put((item.priority, next(self._seq), item))
                if not ready:
                    self._discard(item, outcome or FAILED)
            if ready and self._cuts_in(item.priority, item.preempt):
                self._interrupt.set()               # e.g. a danger alert vs. a reading

    # ── Playback thread ───────────────────────────────────────

    def _run(self):
        while self._running:
            try:
                entry = self._queue.get(timeout=0.2)
            except queue.Empty:
                continue
            item = entry[2]
            try:
                reason = self._why_not(item)
                if reason:
                    self._discard(item, reason)
                    continue
                if not self._engines and not self._loop:
                    # Simulation: no speech engine by design, so this is not a failure.
                    self.spoken_log.append(item.text)
                    self.spoken_count += 1
                    if item.delivery is not None:
                        item.delivery.started()
                    self._discard(item, SPOKEN)
                    continue
                if item.audio is None:
                    path = self._cached_audio(item.text, item.voice)
                    if path is None:
                        self._send_to_synthesis(item)
                        continue
                    item.audio, item.keep = path, True
                if self._urgent_pending and item.priority > URGENT_PRIORITY:
                    # A danger/high alert is being synthesised: do not start ordinary speech
                    # that it would only have to interrupt. Same entry, so the order of
                    # waiting sentences (lines of a reading) is kept.
                    self._queue.put(entry)
                    time.sleep(0.02)
                    continue
                self._play_item(item)
            except Exception as e:
                self.last_error = f"{type(e).__name__}: {e}"
                print(f"[Voice] Error: {self.last_error}")
                self._discard(item, FAILED)

    # ── Prewarm cache ─────────────────────────────────────────

    def language_changed(self):
        """The language was switched at runtime: synthesise its fixed phrases in the background
        (on the Pi a cold Piper phrase takes long enough to delay a first warning)."""
        with self._lock:
            if self._prewarming:
                self._prewarm_again = True        # finish this pass, then one more
                return
            self._prewarming = True
        threading.Thread(target=self._prewarm, daemon=True, name="voice-prewarm").start()

    def prepare_names(self, people):
        """`people`: [(name_en, name_ar)] enrolled for face recognition. Their announcements become
        fixed phrases: synthesised now in the background (whatever PREWARM_AUDIO says) and kept, so a
        recognised person is named at once instead of after a cold synthesis that outlives the
        announcement. Audio of people who are no longer enrolled is deleted."""
        wanted = set()
        for name_en, name_ar in people:
            for en, ar in phrases.name_phrases(name_en, name_ar):
                wanted |= {(en, Config.VOICE_EN), (ar, Config.VOICE_AR)}
        with self._lock:
            removed, self._name_phrases = self._name_phrases - wanted, frozenset(wanted)
        for text, voice in removed:
            for path in (self._cache_path(text, voice), self._offline_cache_path(text, LANG_OF_VOICE.get(voice, "en"))):
                try:
                    os.remove(path)
                except OSError:
                    pass
        if wanted and self._engines:
            threading.Thread(target=self._prepare_names, daemon=True, name="voice-names").start()

    def _prepare_names(self):
        started = time.monotonic()
        try:
            generated, total = self._synthesise_missing(self._names_in_use())
            print(f"[Voice] Announcements of enrolled people ready: {generated} new of {total} "
                  f"in {time.monotonic() - started:.1f} s")         # never the names
        except Exception as e:
            self.last_error = f"names: {type(e).__name__}: {e}"
            print(f"[Voice] {self.last_error}")

    def _names_in_use(self, languages=None):
        languages = languages or self._languages_in_use()
        return {(text, voice) for text, voice in self._name_phrases if LANG_OF_VOICE.get(voice, "en") in languages}

    def prewarm_offline(self, languages=None):
        """Synthesise every fixed phrase of the languages in use (or `languages`) now, so
        alerts play instantly. Returns (new, total)."""
        phrase_set = self._cacheable_phrases(languages or self._languages_in_use())
        if Config.VOICE_ASSISTANT_ENABLED:
            # The voice assistant answers in English even when the glasses speak Arabic.
            phrase_set |= {(en, Config.VOICE_EN) for en, _ in phrases.VOICE_ASSISTANT_PHRASES}
        return self._synthesise_missing(phrase_set | self._names_in_use(languages))

    def _synthesise_missing(self, phrase_set):
        """Synthesise the (text, voice) pairs that have no audio yet. Returns (new, total)."""
        phrase_list = sorted(phrase_set)
        generated = 0
        for text, voice in phrase_list:
            lang = LANG_OF_VOICE.get(voice, "en")
            path = self._offline_cache_path(text, lang)
            if os.path.exists(path) or os.path.exists(self._cache_path(text, voice)):
                continue
            if self._synthesize(text, lang, path):
                generated += 1
        return generated, len(phrase_list)

    def _prewarm(self):
        try:
            while True:
                print(f"[Voice] Prewarm started ({Config.LANGUAGE})")
                generated, total = self.prewarm_offline()
                print(f"[Voice] Prewarm done — {generated} new of {total} phrases.")
                with self._lock:
                    if not self._prewarm_again:
                        return
                    self._prewarm_again = False
        except Exception as e:
            self.last_error = f"prewarm: {type(e).__name__}: {e}"
            print(f"[Voice] {self.last_error}")
        finally:
            with self._lock:
                self._prewarming = False


def main():
    parser = argparse.ArgumentParser(description="Voice engine utilities.")
    parser.add_argument("--prewarm", action="store_true", help="synthesise all fixed phrases offline")
    parser.add_argument("--say", help="speak one sentence and exit")
    parser.add_argument("--lang", default="en", choices=("en", "ar"))
    args = parser.parse_args()
    engine = VoiceEngine()
    if args.prewarm:
        started = time.time()
        generated, total = engine.prewarm_offline()
        print(f"{generated} new, {total} total phrases in {time.time() - started:.1f}s "
              f"-> {Config.AUDIO_CACHE_DIR}")
    if args.say:
        # Exit status is what verify_pi.sh checks: 0 only if the sentence was synthesised and
        # handed to a working audio output. (Whether anyone heard it is a separate question.)
        if not engine._engines:
            print("FAIL: no offline speech engine is available (BASIRA_TTS_ENGINE, Piper voices)")
            raise SystemExit(1)
        engine.start()
        engine.read_aloud(args.say, args.lang)
        deadline = time.monotonic() + 60
        while engine.spoken_count + engine.failed_count == 0 and time.monotonic() < deadline:
            time.sleep(0.05)
        engine.stop()
        status = engine.status()
        print(status)
        ok = status["spoken"] >= 1 and status["failed"] == 0 and status["audio_output_ok"]
        print("RESULT: " + ("PASS" if ok else f"FAIL ({status['last_error'] or 'nothing was played'})"))
        raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
