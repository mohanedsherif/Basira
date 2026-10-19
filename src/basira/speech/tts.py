"""
speech/tts.py — Non-blocking voice engine.
Supports English + Arabic. Priority queue with interrupt. Audio caching + prewarm.
"""

import asyncio
import hashlib
import os
import queue
import sys
import threading
import time
import uuid

from ..config import Config
from . import piper as piper_tts
from .phrases import ASSISTANT_PHRASES

PRIORITY_ORDER = {"danger": 0, "high": 1, "medium": 2, "low": 3}
MAX_QUEUE_SIZE = 2

CUE_MUTE, CUE_UNMUTE = "cue_mute", "cue_unmute"   # tone files, queued with dynamic = "cue"


def write_cue(path, rising, rate=22050):
    """Two short tones (~0.25 s): falling = muted, rising = sound on. Stdlib + numpy only."""
    import wave

    import numpy as np
    tones = (660, 990) if rising else (990, 660)
    t = np.arange(int(rate * 0.11)) / rate
    fade = np.minimum(1, np.minimum(t, t[::-1]) / 0.01)          # no clicks
    pcm = np.concatenate([np.sin(2 * np.pi * f * t) * fade for f in tones]) * 0.4 * 32767
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.astype("<i2").tobytes())


class Utterance:
    """
    One piece of free text queued with VoiceEngine.speak(), which the caller can
    wait for (done) and cancel. `reason` once done:
        played | interrupted (a higher-priority alert cut in) | cancelled | muted | failed
    """
    __slots__ = ("text", "voice", "slow", "local_only", "done", "reason", "cancelled")

    def __init__(self, text, voice, slow=False, local_only=False):
        self.text, self.voice, self.slow, self.local_only = text, voice, slow, local_only
        self.done = threading.Event()
        self.reason = None
        self.cancelled = False

    def finish(self, reason):
        if not self.done.is_set():
            self.reason = reason
            self.done.set()

    @property
    def completed(self):
        return self.reason == "played"

    def __lt__(self, other):       # queue tuples never need to order by this
        return False

class VoiceEngine:
    def __init__(self):
        self._queue            = queue.PriorityQueue()
        self._running          = False
        self._thread           = None
        self._in_queue         = set()
        self._muted            = False
        self._volume           = Config.VOICE_VOLUME
        self._playing_priority = 999
        self._interrupt_flag   = False
        self._speaking         = False
        self._keep             = set()   # queued texts that never go stale (SOS feedback)
        self._always           = set()   # queued texts that play even when muted (say_lang: SOS)
        self._current          = None    # Utterance being spoken, if any
        self._loop             = None   # persistent asyncio event loop
        self._loop_thread      = None
        self._prewarm_thread   = None
        self._generation_lock  = threading.Lock()
        self._generating       = set()
        self._tmp_dir          = os.path.join(str(Config.RUNTIME_DIR), "tts_tmp")
        os.makedirs(Config.AUDIO_CACHE_DIR, exist_ok=True)
        os.makedirs(self._tmp_dir, exist_ok=True)

    def start(self):
        self._running = True

        # Dedicated asyncio loop — shared by voice thread and prewarm thread
        # so we never create/destroy event loops per call (eliminates 10-50ms overhead
        # and prevents rare freeze from loop teardown under load)
        self._loop = asyncio.new_event_loop()
        self._loop_thread = threading.Thread(target=self._loop.run_forever,
                                             daemon=True, name="voice-asyncio")
        self._loop_thread.start()

        try:
            import pygame
            pygame.mixer.init()
            print("[Voice] pygame.mixer initialized")
        except Exception as e:
            print(f"[Voice] pygame.mixer init failed: {e}")

        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        print("[Voice] Engine started — language:", Config.LANGUAGE)

        self._prewarm_thread = threading.Thread(target=self._prewarm, daemon=True,
                                                name="voice-prewarm")
        self._prewarm_thread.start()

    def stop(self):
        self._running = False
        if self._current is not None:
            self.cancel(self._current)
        while not self._queue.empty():
            try:
                item = self._queue.get_nowait()
                if isinstance(item[4], Utterance):
                    item[4].finish("cancelled")
            except queue.Empty:
                break
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=3)
        if self._loop:
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._loop_thread and self._loop_thread is not threading.current_thread():
            self._loop_thread.join(timeout=3)

    @property
    def muted(self):
        """The one mute state: the display, keys and buttons all read this."""
        return self._muted

    @property
    def volume(self):
        return self._volume

    def change_volume(self, amount):
        self._volume = min(1.0, max(0.0, round(self._volume + amount, 2)))
        try:
            import pygame
            pygame.mixer.music.set_volume(self._volume)
        except Exception:
            pass
        return self._volume

    def mute(self, cue=False):
        """
        Silence speech at once: what is playing is cut off and everything queued is
        dropped (reading ends as "muted"). cue=True first plays a short falling tone,
        not words, so the wearer knows it worked without anything spoken after muting.
        Danger alerts (Config.MUTE_ALLOWS_DANGER) and SOS feedback still play.
        """
        if self._muted:
            return
        self._muted = True
        self._interrupt_flag = True
        self._drain_for_mute()
        if cue:
            self._queue.put((0, time.time(), CUE_MUTE, None, "cue"))

    def unmute(self, announce=False):
        """Speech back on; announce=True confirms it with a rising tone and "Sound on"."""
        if not self._muted:
            return
        self._muted = False
        if announce:
            # priority 0: same-tick timestamps would otherwise order by text, words before the tone
            self._queue.put((0, time.time(), CUE_UNMUTE, None, "cue"))
            self.say(*ASSISTANT_PHRASES["sound_on"], "high")

    def toggle_mute(self):
        """M key / button: mute with a tone, unmute with "Sound on". Returns the new state."""
        if self._muted:
            self.unmute(announce=True)
        else:
            self.mute(cue=True)
        print(f"[Voice] {'Muted' if self._muted else 'Unmuted'}")
        return self._muted

    def _silenced(self, priority):
        """True if mute keeps this priority quiet."""
        return self._muted and not (priority == "danger" and Config.MUTE_ALLOWS_DANGER)

    def say(self, en_text, ar_text=None, priority="medium"):
        if self._silenced(priority):
            return

        p = PRIORITY_ORDER.get(priority, 2)

        if p < self._playing_priority:
            self._interrupt_flag = True
            self._drain_lower_priority(p)

        if priority != "danger" and self._queue.qsize() >= MAX_QUEUE_SIZE:
            return

        if Config.LANGUAGE == "en" or ar_text is None:
            messages = [(en_text, Config.VOICE_EN)]
        elif Config.LANGUAGE == "ar":
            messages = [(ar_text, Config.VOICE_AR)]
        else:
            messages = [(en_text, Config.VOICE_EN), (ar_text, Config.VOICE_AR)]

        for text, voice in messages:
            if text not in self._in_queue:
                self._queue.put((p, time.time(), text, voice, False))
                self._in_queue.add(text)

    def say_en_only(self, text, priority="medium"):
        if self._silenced(priority):
            return
        if text not in self._in_queue:
            p = PRIORITY_ORDER.get(priority, 2)
            self._queue.put((p, time.time(), text, Config.VOICE_EN, False))
            self._in_queue.add(text)

    def say_lang(self, text, lang, priority="high", fallback=None, keep=False):
        """
        Speak a fixed phrase in one language ("en" / "ar"), ignoring the language
        setting and mute: used for SOS feedback, which the wearer must always hear.
        Cached like say(), so pre-warmed phrases play instantly.

        fallback: a pre-warmed phrase to say instead when `text` is not cached and
        this device has no local TTS to synthesise it (e.g. a countdown offline).
        keep: never drop it as stale while it waits in the queue.
        Only queues: never blocks the caller.
        """
        voice = Config.VOICE_AR if lang == "ar" else Config.VOICE_EN
        if fallback and not os.path.exists(self._cache_path(text, voice)) and not self.local_tts_available():
            text = fallback
        if not text or text in self._in_queue:
            return
        p = PRIORITY_ORDER.get(priority, 1)
        if p < self._playing_priority:
            self._interrupt_flag = True
            self._drain_lower_priority(p)
        if keep:
            self._keep.add(text)
        self._always.add(text)
        self._queue.put((p, time.time(), text, voice, False))
        self._in_queue.add(text)

    @staticmethod
    def local_tts_available():
        """Offline synthesis for uncached text: Windows SAPI, or Piper on the Pi."""
        return sys.platform == "win32" or piper_tts.available()

    def say_text(self, en_text, ar_text=None, priority="high"):
        """
        Speak free-form text (LLM answers). Unlike say(), it is never dropped
        for queue size or age, and is generated with edge-tts on demand
        instead of going through the phrase cache.
        """
        if self._silenced(priority):
            return

        p = PRIORITY_ORDER.get(priority, 1)
        if p < self._playing_priority:
            self._interrupt_flag = True
            self._drain_lower_priority(p)

        if Config.LANGUAGE == "en" or not ar_text:
            messages = [(en_text, Config.VOICE_EN)]
        elif Config.LANGUAGE == "ar" or not en_text:
            messages = [(ar_text, Config.VOICE_AR)]
        else:
            messages = [(en_text, Config.VOICE_EN), (ar_text, Config.VOICE_AR)]

        for text, voice in messages:
            if text and text not in self._in_queue:
                self._queue.put((p, time.time(), text, voice, True))
                self._in_queue.add(text)

    def say_raw(self, text, voice, priority="high"):
        """Speak free-form text in a specific voice, ignoring the language setting."""
        if self._silenced(priority) or not text or text in self._in_queue:
            return
        p = PRIORITY_ORDER.get(priority, 1)
        if p < self._playing_priority:
            self._interrupt_flag = True
            self._drain_lower_priority(p)
        self._queue.put((p, time.time(), text, voice, True))
        self._in_queue.add(text)

    def speak(self, text, voice, slow=False, local_only=False, priority="high"):
        """
        Queue free text (e.g. OCR text) and return its Utterance, so a reading
        session can wait for each chunk, cancel it, and notice when an alert cut in.
        local_only: synthesise only with offline voices (Piper / Windows SAPI), so
        the text never leaves the device. slow: a slower speaking rate.
        """
        utt = Utterance(text, voice, slow, local_only)
        if self._muted or not text:
            utt.finish("muted" if self._muted else "played")
            return utt
        p = PRIORITY_ORDER.get(priority, 1)
        if p < self._playing_priority:
            self._interrupt_flag = True
            self._drain_lower_priority(p)
        self._queue.put((p, time.time(), text, voice, utt))
        return utt

    def cancel(self, utt):
        """Stop an Utterance: dropped if still queued, cut off if playing."""
        if utt is None:
            return
        utt.cancelled = True            # checked by the voice thread before and while playing
        if self._current is not utt:
            utt.finish("cancelled")     # still queued: the voice thread will skip it

    def is_busy(self):
        """True while anything is queued or playing (voice commands ignore the mic then)."""
        return self._speaking or not self._queue.empty()

    def wait_until_idle(self, timeout=10):
        """Block until nothing is queued or playing (e.g. before recording the mic)."""
        end, idle_checks = time.time() + timeout, 0
        while time.time() < end:
            # Require a few consecutive idle checks: an item can be between
            # queue.get() and _speaking = True for a moment
            idle_checks = idle_checks + 1 if (self._queue.empty() and not self._speaking) else 0
            if idle_checks >= 3:
                return True
            time.sleep(0.05)
        return False

    # ── Helpers ───────────────────────────────────────────────

    def _drain_lower_priority(self, threshold_p):
        remaining = []
        while not self._queue.empty():
            try:
                item = self._queue.get_nowait()
                if item[0] <= threshold_p:
                    remaining.append(item)
                else:
                    self._in_queue.discard(item[2])
                    if isinstance(item[4], Utterance):
                        item[4].finish("interrupted")
            except queue.Empty:
                break
        for item in remaining:
            self._queue.put(item)

    def _drain_for_mute(self):
        """Drop everything queued except SOS feedback (and danger alerts when they pass mute)."""
        remaining = []
        while not self._queue.empty():
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                break
            if item[2] in self._always or (item[0] == 0 and Config.MUTE_ALLOWS_DANGER and item[4] != "cue"):
                remaining.append(item)
                continue
            self._in_queue.discard(item[2])
            if isinstance(item[4], Utterance):
                item[4].finish("muted")
        for item in remaining:
            self._queue.put(item)

    def _play_cue(self, name):
        """A short tone (no words) — mute / unmute feedback. Generated once, kept in tts_tmp."""
        path = os.path.join(self._tmp_dir, f"{name}.wav")
        if not os.path.exists(path):
            write_cue(path, rising=(name == CUE_UNMUTE))
        self._play(path, PRIORITY_ORDER["danger"])

    def _cache_path(self, text, voice):
        key = hashlib.md5(f"{voice}:{text}".encode()).hexdigest()
        return os.path.join(Config.AUDIO_CACHE_DIR, f"{key}.mp3")

    # ── TTS generation (runs on persistent asyncio loop) ──────

    async def _generate(self, text, voice, path, slow=False):
        tmp = f"{path}.{uuid.uuid4().hex}.tmp"
        arabic = "ar-" in voice
        # Prefer the fully local voice. Network synthesis is only a fallback.
        if piper_tts.available(arabic) and piper_tts.synthesize(
                text, tmp, arabic, Config.OCR_SLOW_LENGTH_SCALE if slow else None):
            os.replace(tmp, path)
            return True
        if not Config.TTS_ALLOW_NETWORK:
            return False
        try:
            import edge_tts
            comm = edge_tts.Communicate(text, voice=voice, rate=Config.OCR_SLOW_RATE if slow else Config.VOICE_RATE)
            await comm.save(tmp)
            if os.path.exists(tmp) and os.path.getsize(tmp) > 500:
                os.replace(tmp, path)
                return True
            else:
                raise RuntimeError("edge_tts output too small")
        except Exception as exc:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
            print(f"[Voice] TTS failed ({type(exc).__name__}): {text[:40]}")
            return False

    def _generate_background(self, text, voice, path):
        """Deduplicated cache fill; never blocks the voice worker."""
        if self._loop is None or not self._loop.is_running() or os.path.exists(path):
            return None
        with self._generation_lock:
            if path in self._generating:
                return None
            self._generating.add(path)

        async def generate_once():
            try:
                return await self._generate(text, voice, path)
            finally:
                with self._generation_lock:
                    self._generating.discard(path)

        return asyncio.run_coroutine_threadsafe(generate_once(), self._loop)

    def _generate_sync(self, text, voice, path):
        """Blocking generation for cache warmup; returns actual success."""
        future = self._generate_background(text, voice, path)
        if future is None:
            return os.path.exists(path)
        try:
            return bool(future.result(timeout=Config.TTS_GENERATION_TIMEOUT))
        except Exception:
            future.cancel()
            return False

    # ── Local TTS fallback (offline, instant, no network) ─────

    def _speak_local(self, text, slow=False, utt=None):
        """
        Plays text immediately — zero network, zero freeze. Returns True if it was spoken.
        Tries three methods in order: pywin32 SAPI → pyttsx3 → PowerShell SAPI.
        At least one will work on any Windows machine with no extra install.
        On Linux (Raspberry Pi) Piper is used instead.
        """
        if sys.platform != "win32":
            return self._speak_piper(text, slow, utt)
        rate = -2 if slow else 2   # SAPI: -10..10; normally slightly faster than default

        # 1. pywin32 SAPI — fastest, often already installed as a dependency
        try:
            import win32com.client
            speaker = win32com.client.Dispatch("SAPI.SpVoice")
            speaker.Rate = rate
            speaker.Speak(text)
            return True
        except Exception:
            pass

        # 2. pyttsx3 — if installed
        try:
            import pyttsx3
            engine = pyttsx3.init()
            engine.setProperty("rate", 140 if slow else 200)
            engine.say(text)
            engine.runAndWait()
            engine.stop()
            return True
        except Exception:
            pass

        # 3. PowerShell System.Speech — always available on Windows, no install needed
        try:
            import subprocess
            text_safe = text.replace("'", "''")
            cmd = (
                "$ErrorActionPreference = 'Stop'; Add-Type -AssemblyName System.Speech; "
                "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                f"$s.Rate = {rate}; "
                f"$s.Speak('{text_safe}')"
            )
            subprocess.run(
                ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", cmd],
                timeout=15, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            )
            return True
        except Exception as e:
            print(f"[Voice] All local TTS methods failed: {e}")
            return False

    def _speak_piper(self, text, slow=False, utt=None):
        arabic = any("؀" <= ch <= "ۿ" for ch in text)
        path = os.path.join(self._tmp_dir, f"local_{time.time_ns()}.wav")
        if piper_tts.available() and piper_tts.synthesize(
                text, path, arabic, Config.OCR_SLOW_LENGTH_SCALE if slow else None):
            played = self._play(path, PRIORITY_ORDER["high"], utt)
            try:
                os.remove(path)
            except OSError:
                pass
            return played
        print("[Voice] No local TTS (pip install piper-tts + voices in models/piper)"
              + ("" if utt else f": {text[:40]}"))
        return False

    # ── Playback ──────────────────────────────────────────────

    def _play(self, path, priority_level, utt=None):
        """Play a file; True if it played to the end, False if interrupted or failed."""
        if utt is not None and utt.cancelled:
            return False
        try:
            import pygame
            self._playing_priority = priority_level
            self._interrupt_flag   = False
            pygame.mixer.music.load(path)
            pygame.mixer.music.set_volume(self._volume)
            pygame.mixer.music.play()
            finished = True
            while pygame.mixer.music.get_busy():
                if self._interrupt_flag or (utt is not None and utt.cancelled):
                    pygame.mixer.music.stop()
                    self._interrupt_flag = False
                    finished = False
                    break
                time.sleep(0.02)
            pygame.mixer.music.unload()   # release the file handle (Windows)
            return finished
        except Exception as e:
            print(f"[Voice] Playback error: {e}")
            try:
                os.remove(path)
            except OSError:
                pass
            return False
        finally:
            self._playing_priority = 999

    def _speak_dynamic(self, text, voice, priority_level, utt=None):
        """Generate one-off speech (not cached), play it, then delete it. True if played to the end."""
        key  = hashlib.md5(f"{voice}:{text}:{time.time()}".encode()).hexdigest()
        path = os.path.join(self._tmp_dir, f"{key}.mp3")
        future = asyncio.run_coroutine_threadsafe(
            self._generate(text, voice, path, slow=bool(utt and utt.slow)), self._loop)
        try:
            future.result(timeout=30)
        except Exception:
            pass

        if os.path.exists(path):
            played = self._play(path, priority_level, utt)
            try:
                os.remove(path)
            except OSError:
                pass
            return played
        print("[Voice] Dynamic TTS failed — local TTS" + ("" if utt else f": {text[:50]}"))
        return self._speak_local(text, bool(utt and utt.slow), utt)

    def _speak_utterance(self, utt, priority_level):
        """Speak an Utterance from speak(); returns its finish reason."""
        if utt.cancelled:
            return "cancelled"
        if utt.local_only:
            if not self.local_tts_available():
                print("[Voice] Text not spoken: OCR_TTS_LOCAL_ONLY needs Piper (pip install piper-tts "
                      "+ voices in models/piper)")
                return "failed"
            played = self._speak_local(utt.text, utt.slow, utt)
        else:
            played = self._speak_dynamic(utt.text, utt.voice, priority_level, utt)
        if played:
            return "played"
        if utt.cancelled:
            return "cancelled"
        return "muted" if self._muted else "interrupted"   # muted: reading ends, not retried

    # ── Main voice thread ─────────────────────────────────────

    def _run(self):
        while self._running:
            try:
                p, ts, text, voice, dynamic = self._queue.get(timeout=1)
                if dynamic == "cue":
                    self._speaking = True
                    self._play_cue(text)
                    continue
                if isinstance(dynamic, Utterance):
                    if self._muted:
                        dynamic.finish("muted")
                        continue
                    utt = dynamic
                    self._current, self._speaking = utt, True
                    try:
                        utt.finish(self._speak_utterance(utt, p))
                    finally:
                        utt.finish("failed")      # no-op unless an exception skipped the line above
                        self._current = None
                    continue
                self._in_queue.discard(text)
                keep = text in self._keep
                self._keep.discard(text)
                always = text in self._always
                self._always.discard(text)
                # Muted between queueing and now: only SOS feedback and passing danger alerts play
                if not always and self._silenced("danger" if p == 0 else "high"):
                    continue

                # Live alerts go stale fast; requested answers and SOS feedback never expire
                max_age = 5 if p == 0 else 2
                if not dynamic and not keep and time.time() - ts > max_age:
                    continue

                self._speaking = True
                if dynamic:
                    self._speak_dynamic(text, voice, p)
                    continue

                cache = self._cache_path(text, voice)
                if os.path.exists(cache):
                    # High-quality cached audio — instant play
                    self._play(cache, p)
                else:
                    # Cache miss: speak via local TTS NOW (no network, no freeze),
                    # then generate the quality version in background for next time.
                    print(f"[Voice] Cache miss — local TTS: {text[:50]}")
                    spoken = self._speak_local(text)
                    if Config.TTS_BACKGROUND_CACHE:
                        self._generate_background(text, voice, cache)
                    elif not spoken and self._generate_sync(text, voice, cache):
                        self._play(cache, p)

            except queue.Empty:
                continue
            except Exception as e:
                print(f"[Voice] Error: {e}")
            finally:
                self._speaking = False

    # ── Prewarm cache ─────────────────────────────────────────

    def _prewarm(self):
        if not Config.TTS_PREWARM_ENABLED or Config.TTS_PREWARM_LIMIT <= 0:
            print("[Voice] Prewarm disabled")
            return

        # Keep startup bounded. SOS and system-state feedback come first, then
        # the finite obstacle vocabulary. Combinatorial object/distance phrases
        # are synthesized on demand instead of hammering cloud services.
        phrases = []
        from ..sos.messages import SPOKEN
        for texts in SPOKEN.values():
            phrases.append((texts["en"], Config.VOICE_EN))
            phrases.append((texts["ar"], Config.VOICE_AR))
        phrases += [
            ("Smart glasses are ready", Config.VOICE_EN),
            ("النظارة الذكية جاهزة", Config.VOICE_AR),
            ("Camera unavailable. Retrying.", Config.VOICE_EN),
            ("الكاميرا غير متاحة. أحاول مرة أخرى.", Config.VOICE_AR),
        ]
        for en_s, ar_s in ASSISTANT_PHRASES.values():
            phrases.extend(((en_s, Config.VOICE_EN), (ar_s, Config.VOICE_AR)))
        from ..vision.obstacles import obstacle_phrases
        for en_s, ar_s in obstacle_phrases():
            phrases.extend(((en_s, Config.VOICE_EN), (ar_s, Config.VOICE_AR)))

        phrases = list(dict.fromkeys(phrases))[:Config.TTS_PREWARM_LIMIT]
        generated = failed = cached = 0
        print(f"[Voice] Prewarm started — checking at most {len(phrases)} essential phrases...")
        for text, voice in phrases:
            if not self._running:
                break
            path = self._cache_path(text, voice)
            if os.path.exists(path):
                cached += 1
            elif self._generate_sync(text, voice, path):
                generated += 1
            else:
                failed += 1
        print(f"[Voice] Prewarm done — {generated} new, {cached} cached, {failed} unavailable.")
        return

        directions_en = ["on your left", "ahead", "on your right"]
        directions_ar = ["على يسارك", "أمامك", "على يمينك"]
        distances     = [0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0]

        phrases = []

        # Obstacle warnings first: a stop warning must never wait for synthesis
        from ..vision.obstacles import obstacle_phrases
        for en, ar in obstacle_phrases():
            phrases.append((en, Config.VOICE_EN))
            phrases.append((ar, Config.VOICE_AR))

        # Object + direction + distance combinations
        for priority, en_prefix, ar_prefix, _ in Config.OBJECTS.values():
            for dir_en, dir_ar in zip(directions_en, directions_ar):
                phrases.append((f"{en_prefix}, {dir_en}", Config.VOICE_EN))
                phrases.append((f"{ar_prefix}، {dir_ar}", Config.VOICE_AR))
                for dist in distances:
                    phrases.append((f"{en_prefix}, {dir_en}, {dist} meters", Config.VOICE_EN))
                    phrases.append((f"{ar_prefix}، {dir_ar}، {dist} متر", Config.VOICE_AR))
            if priority in ("danger", "high"):
                en_name = en_prefix.replace("Warning, ", "")
                ar_name = ar_prefix.replace("تحذير، ", "")
                phrases.append((f"Danger! {en_name} is very close, stop immediately", Config.VOICE_EN))
                phrases.append((f"خطر! {ar_name} قريب جداً، توقف فوراً", Config.VOICE_AR))

        # Short color phrases (spoken separately — always instant)
        for en_c, ar_c in [("red","أحمر"), ("blue","أزرق"), ("green","أخضر"),
                            ("yellow","أصفر"), ("orange","برتقالي"), ("purple","بنفسجي"),
                            ("pink","وردي"), ("white","أبيض"), ("black","أسود"),
                            ("gray","رمادي"), ("brown","بني"), ("unknown","غير محدد")]:
            phrases.append((f"It's {en_c}", Config.VOICE_EN))
            phrases.append((f"لونه {ar_c}",  Config.VOICE_AR))

        # Short emotion phrases (spoken separately — always instant)
        for en_e, ar_e in [("happy","سعيد"), ("sad","حزين"), ("angry","غاضب"),
                            ("surprised","متفاجئ"), ("scared","خائف"),
                            ("disgusted","متضايق"), ("neutral","محايد")]:
            phrases.append((f"Looks {en_e}", Config.VOICE_EN))
            phrases.append((f"يبدو {ar_e}",  Config.VOICE_AR))

        # System messages
        phrases += [
            ("Smart glasses are ready", Config.VOICE_EN),
            ("النظارة الذكية جاهزة",     Config.VOICE_AR),
        ]

        # Assistant status phrases
        for en_s, ar_s in ASSISTANT_PHRASES.values():
            phrases.append((en_s, Config.VOICE_EN))
            phrases.append((ar_s, Config.VOICE_AR))

        # SOS feedback must play instantly, even offline later
        from ..sos.messages import SPOKEN
        for texts in SPOKEN.values():
            phrases.append((texts["en"], Config.VOICE_EN))
            phrases.append((texts["ar"], Config.VOICE_AR))

        print(f"[Voice] Prewarm started — {len(phrases)} phrases to check...")
        generated = 0
        for text, voice in phrases:
            if not self._running:
                break
            cache = self._cache_path(text, voice)
            if not os.path.exists(cache):
                try:
                    self._generate_sync(text, voice, cache)
                    generated += 1
                except Exception:
                    pass

        print(f"[Voice] Prewarm done — {generated} new, "
              f"{len(phrases) - generated} already cached.")
