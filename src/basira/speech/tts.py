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

from ..config import Config
from . import piper as piper_tts
from .phrases import ASSISTANT_PHRASES

PRIORITY_ORDER = {"danger": 0, "high": 1, "medium": 2, "low": 3}
MAX_QUEUE_SIZE = 2

class VoiceEngine:
    def __init__(self):
        self._queue            = queue.PriorityQueue()
        self._running          = False
        self._thread           = None
        self._in_queue         = set()
        self._muted            = False
        self._playing_priority = 999
        self._interrupt_flag   = False
        self._speaking         = False
        self._keep             = set()   # queued texts that never go stale (SOS feedback)
        self._loop             = None   # persistent asyncio event loop
        self._tmp_dir          = os.path.join(str(Config.RUNTIME_DIR), "tts_tmp")
        os.makedirs(Config.AUDIO_CACHE_DIR, exist_ok=True)
        os.makedirs(self._tmp_dir, exist_ok=True)

    def start(self):
        self._running = True

        # Dedicated asyncio loop — shared by voice thread and prewarm thread
        # so we never create/destroy event loops per call (eliminates 10-50ms overhead
        # and prevents rare freeze from loop teardown under load)
        self._loop = asyncio.new_event_loop()
        threading.Thread(target=self._loop.run_forever,
                         daemon=True, name="voice-asyncio").start()

        try:
            import pygame
            pygame.mixer.init()
            print("[Voice] pygame.mixer initialized")
        except Exception as e:
            print(f"[Voice] pygame.mixer init failed: {e}")

        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        print("[Voice] Engine started — language:", Config.LANGUAGE)

        threading.Thread(target=self._prewarm, daemon=True,
                         name="voice-prewarm").start()

    def stop(self):
        self._running = False
        if self._loop:
            self._loop.call_soon_threadsafe(self._loop.stop)

    def mute(self):
        self._muted = True

    def unmute(self):
        self._muted = False

    def toggle_mute(self):
        self._muted = not self._muted
        print(f"[Voice] {'Muted' if self._muted else 'Unmuted'}")

    def say(self, en_text, ar_text=None, priority="medium"):
        if self._muted:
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
        if self._muted:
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
        if self._muted:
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
        if self._muted or not text or text in self._in_queue:
            return
        p = PRIORITY_ORDER.get(priority, 1)
        if p < self._playing_priority:
            self._interrupt_flag = True
            self._drain_lower_priority(p)
        self._queue.put((p, time.time(), text, voice, True))
        self._in_queue.add(text)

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
            except queue.Empty:
                break
        for item in remaining:
            self._queue.put(item)

    def _cache_path(self, text, voice):
        key = hashlib.md5(f"{voice}:{text}".encode()).hexdigest()
        return os.path.join(Config.AUDIO_CACHE_DIR, f"{key}.mp3")

    # ── TTS generation (runs on persistent asyncio loop) ──────

    async def _generate(self, text, voice, path):
        tmp = path + ".tmp"
        try:
            import edge_tts
            comm = edge_tts.Communicate(text, voice=voice, rate=Config.VOICE_RATE)
            await comm.save(tmp)
            if os.path.exists(tmp) and os.path.getsize(tmp) > 500:
                os.replace(tmp, path)
            else:
                raise RuntimeError("edge_tts output too small")
        except Exception as e:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
                from gtts import gTTS
                lang = "ar" if "ar-" in voice else "en"
                gTTS(text, lang=lang).save(tmp)
                if os.path.exists(tmp) and os.path.getsize(tmp) > 500:
                    os.replace(tmp, path)
                else:
                    raise RuntimeError("gTTS output too small")
            except Exception as e2:
                # Offline (e.g. the Pi away from WiFi): Piper, fully local.
                # WAV data in a .mp3-named file is fine — pygame detects the format.
                if piper_tts.available() and piper_tts.synthesize(text, tmp, "ar-" in voice):
                    os.replace(tmp, path)
                else:
                    print(f"[Voice] TTS failed ({e} / {e2}): {text[:40]}")

    def _generate_background(self, text, voice, path):
        """Fire-and-forget cloud generation — never blocks the voice thread."""
        asyncio.run_coroutine_threadsafe(
            self._generate(text, voice, path), self._loop)

    def _generate_sync(self, text, voice, path):
        """Blocking generation — only used by prewarm thread, not voice thread."""
        future = asyncio.run_coroutine_threadsafe(
            self._generate(text, voice, path), self._loop)
        try:
            future.result(timeout=10)
        except Exception:
            pass

    # ── Local TTS fallback (offline, instant, no network) ─────

    def _speak_local(self, text):
        """
        Plays text immediately — zero network, zero freeze.
        Tries three methods in order: pywin32 SAPI → pyttsx3 → PowerShell SAPI.
        At least one will work on any Windows machine with no extra install.
        On Linux (Raspberry Pi) Piper is used instead.
        """
        if sys.platform != "win32":
            self._speak_piper(text)
            return

        # 1. pywin32 SAPI — fastest, often already installed as a dependency
        try:
            import win32com.client
            speaker = win32com.client.Dispatch("SAPI.SpVoice")
            speaker.Rate = 2   # slightly faster than default
            speaker.Speak(text)
            return
        except Exception:
            pass

        # 2. pyttsx3 — if installed
        try:
            import pyttsx3
            engine = pyttsx3.init()
            engine.setProperty("rate", 200)
            engine.say(text)
            engine.runAndWait()
            engine.stop()
            return
        except Exception:
            pass

        # 3. PowerShell System.Speech — always available on Windows, no install needed
        try:
            import subprocess
            text_safe = text.replace("'", "''")
            cmd = (
                "Add-Type -AssemblyName System.Speech; "
                "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                "$s.Rate = 2; "
                f"$s.Speak('{text_safe}')"
            )
            subprocess.run(
                ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", cmd],
                timeout=15
            )
        except Exception as e:
            print(f"[Voice] All local TTS methods failed: {e}")

    def _speak_piper(self, text):
        arabic = any("؀" <= ch <= "ۿ" for ch in text)
        path = os.path.join(self._tmp_dir, f"local_{time.time_ns()}.wav")
        if piper_tts.available() and piper_tts.synthesize(text, path, arabic):
            self._play(path, PRIORITY_ORDER["high"])
            try:
                os.remove(path)
            except OSError:
                pass
        else:
            print(f"[Voice] No local TTS (pip install piper-tts + voices in models/piper): {text[:40]}")

    # ── Playback ──────────────────────────────────────────────

    def _play(self, path, priority_level):
        try:
            import pygame
            self._playing_priority = priority_level
            self._interrupt_flag   = False
            pygame.mixer.music.load(path)
            pygame.mixer.music.play()
            while pygame.mixer.music.get_busy():
                if self._interrupt_flag:
                    pygame.mixer.music.stop()
                    self._interrupt_flag = False
                    break
                time.sleep(0.02)
            pygame.mixer.music.unload()   # release the file handle (Windows)
        except Exception as e:
            print(f"[Voice] Playback error: {e}")
            try:
                os.remove(path)
            except OSError:
                pass
        finally:
            self._playing_priority = 999

    def _speak_dynamic(self, text, voice, priority_level):
        """Generate one-off speech (not cached), play it, then delete it."""
        key  = hashlib.md5(f"{voice}:{text}:{time.time()}".encode()).hexdigest()
        path = os.path.join(self._tmp_dir, f"{key}.mp3")
        future = asyncio.run_coroutine_threadsafe(
            self._generate(text, voice, path), self._loop)
        try:
            future.result(timeout=30)
        except Exception:
            pass

        if os.path.exists(path):
            self._play(path, priority_level)
            try:
                os.remove(path)
            except OSError:
                pass
        else:
            print(f"[Voice] Dynamic TTS failed — local TTS: {text[:50]}")
            self._speak_local(text)

    # ── Main voice thread ─────────────────────────────────────

    def _run(self):
        while self._running:
            try:
                p, ts, text, voice, dynamic = self._queue.get(timeout=1)
                self._in_queue.discard(text)
                keep = text in self._keep
                self._keep.discard(text)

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
                    self._speak_local(text)
                    self._generate_background(text, voice, cache)

            except queue.Empty:
                continue
            except Exception as e:
                print(f"[Voice] Error: {e}")
            finally:
                self._speaking = False

    # ── Prewarm cache ─────────────────────────────────────────

    def _prewarm(self):
        directions_en = ["on your left", "ahead", "on your right"]
        directions_ar = ["على يسارك", "أمامك", "على يمينك"]
        distances     = [0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0]

        phrases = []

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
            ("No objects detected ahead", Config.VOICE_EN),
            ("لا يوجد عوائق أمامك",       Config.VOICE_AR),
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
