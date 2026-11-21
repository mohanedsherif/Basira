"""
speech/voice.py — Non-blocking voice engine.
Supports English + Arabic. Priority queue with interrupt. Offline speech with audio caching.

Callers never wait: say() only queues. The voice thread picks the most urgent item, plays
it from cache or synthesises it offline, and any more urgent item interrupts playback.
Alerts expire quickly, because a late warning is misleading. Reading text aloud does not:
those items survive alerts and resume afterwards.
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
from dataclasses import dataclass

from ..config import Config
from ..inference.metrics import latency_summary
from . import phrases
from .tts import build_engines, build_player

PRIORITY_ORDER = {"danger": 0, "high": 1, "medium": 2, "reading": 2.5, "low": 3}
MAX_QUEUE_SIZE = 2
LANG_OF_VOICE = {Config.VOICE_EN: "en", Config.VOICE_AR: "ar"}


@dataclass
class Speech:
    text: str
    voice: str
    priority: float
    queued_at: float
    ttl: float
    persist: bool = False      # reading aloud: survives alerts instead of being dropped
    alt_text: str = None       # English wording if this language cannot be synthesised


class VoiceEngine:
    def __init__(self):
        self._queue            = queue.PriorityQueue()
        self._seq              = itertools.count()
        self._lock             = threading.Lock()   # guards _in_queue and queue rewrites
        self._running          = False
        self._thread           = None
        self._in_queue         = set()
        self._muted            = False
        self._playing_priority = 999
        self._interrupt        = threading.Event()
        self._loop             = None   # persistent asyncio event loop, cloud voices only
        self._engines          = build_engines()
        self._player           = build_player()
        self.spoken_count      = 0
        self.failed_count      = 0
        self.last_error        = None
        self.spoken_log        = deque(maxlen=200)   # most recent sentences actually handled
        self.start_latency_ms  = deque(maxlen=200)   # say() until the audio starts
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
        print("[Voice] Engine started — language:", Config.LANGUAGE,
              "| offline engines:", ", ".join(e.name for e in self._engines) or "none")

        if Config.PREWARM_AUDIO:
            threading.Thread(target=self._prewarm, daemon=True,
                             name="voice-prewarm").start()

    def stop(self):
        self._running = False
        self._interrupt.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=3.0)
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
        }

    def say(self, en_text, ar_text=None, priority="medium"):
        if self._muted and priority != "danger" and en_text not in phrases.MUTE_EXEMPT:
            return

        p = PRIORITY_ORDER.get(priority, 2)

        if p < self._playing_priority:
            self._interrupt.set()
        self._drain_lower_priority(p)

        # System and SOS messages (camera back, "emergency alert sent", ...) say what the device
        # is doing; they must neither be dropped by the alert cap nor expire behind a long
        # warning the way a stale "chair ahead" should.
        system = en_text in phrases.MUTE_EXEMPT
        if priority != "danger" and not system and self._alerts_waiting() >= MAX_QUEUE_SIZE:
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

        for text, voice, alt in messages:
            self._enqueue(Speech(text, voice, p, time.time(), ttl, alt_text=alt))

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
        with self._lock:
            if item.text in self._in_queue:
                return
            self._in_queue.add(item.text)
            self._queue.put((item.priority, next(self._seq), item))

    def _alerts_waiting(self):
        with self._lock:
            return sum(1 for _, _, item in list(self._queue.queue) if not item.persist)

    def _drain_lower_priority(self, threshold_p):
        with self._lock:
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
            for entry in kept:
                self._queue.put(entry)

    def _cache_path(self, text, voice):
        key = hashlib.md5(f"{voice}:{text}".encode()).hexdigest()
        return os.path.join(Config.AUDIO_CACHE_DIR, f"{key}.mp3")

    def _offline_cache_path(self, text, lang):
        key = hashlib.md5(f"offline:{lang}:{Config.VOICE_RATE}:{text}".encode()).hexdigest()
        return os.path.join(Config.AUDIO_CACHE_DIR, f"{key}.wav")

    def _cacheable_phrases(self):
        from ..perception.distance import load_calibration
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

        distances = [0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0] if load_calibration() else []
        phrase_set = set()
        for en, ar in phrases.all_fixed_phrases(active_objects, distances):
            if Config.LANGUAGE != "ar":
                phrase_set.add((en, Config.VOICE_EN))
            if Config.LANGUAGE != "en":
                phrase_set.add((ar, Config.VOICE_AR))
        return phrase_set

    def _should_cache(self, text, voice):
        if not hasattr(self, "_cacheable"):
            self._cacheable = self._cacheable_phrases()
        return (text, voice) in self._cacheable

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
                    print(f"[Voice] Cloud TTS failed ({e} / {e2}): {text[:40]}")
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
        if self._synthesize(text, lang, offline_path):
            return offline_path, cacheable
        return None, False

    # ── Playback ──────────────────────────────────────────────

    def _play(self, path, priority_level):
        # Clear before publishing the priority: a more urgent say() landing in between then
        # sees "idle", sets the flag, and still stops this sentence.
        self._interrupt.clear()
        self._playing_priority = priority_level
        try:
            result = self._player.play(path, self._interrupt.is_set)
        finally:
            self._playing_priority = 999
        if result == "corrupt":
            try:
                os.remove(path)
            except OSError:
                pass
        return result

    def _speak(self, item):
        if not self._engines and not self._loop:
            # Simulation: no speech engine by design, so this is not a failure.
            self.spoken_log.append(item.text)
            self.spoken_count += 1
            return
        path, keep = self._audio_file(item.text, item.voice)
        if path is None and item.alt_text:
            path, keep = self._audio_file(item.alt_text, Config.VOICE_EN)
        if path is None:
            self.failed_count += 1
            self.last_error = f"no speech engine could say: {item.text[:40]}"
            print(f"[Voice] {self.last_error}")
            return

        self.start_latency_ms.append((time.time() - item.queued_at) * 1000)
        result = self._play(path, item.priority)
        if result in ("done", "interrupted"):
            self.spoken_count += 1
            self.spoken_log.append(item.text)
        else:
            self.failed_count += 1
            self.last_error = f"playback: {result}"
        if not keep:
            try:
                os.remove(path)
            except OSError:
                pass
        if result == "interrupted" and item.persist and self._running:
            self._enqueue(item)

    # ── Main voice thread ─────────────────────────────────────

    def _run(self):
        while self._running:
            try:
                _, _, item = self._queue.get(timeout=1)
                with self._lock:
                    self._in_queue.discard(item.text)

                if time.time() - item.queued_at > item.ttl:
                    continue
                self._speak(item)

            except queue.Empty:
                continue
            except Exception as e:
                self.last_error = f"{type(e).__name__}: {e}"
                print(f"[Voice] Error: {self.last_error}")

    # ── Prewarm cache ─────────────────────────────────────────

    def prewarm_offline(self):
        """Synthesise every fixed phrase now, so alerts play instantly. Returns (new, total)."""
        phrase_list = sorted(self._cacheable_phrases())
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
        print("[Voice] Prewarm started")
        generated, total = self.prewarm_offline()
        print(f"[Voice] Prewarm done — {generated} new of {total} phrases.")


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
