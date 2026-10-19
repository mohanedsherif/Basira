"""
assistant/assistant.py — AI assistant features inspired by Omi / omiGlass:
  - describe the scene with a local vision LLM (Ollama)
  - read visible text aloud: offline OCR (vision/ocr_service.py) spoken by a
    ReadingSession with stop / pause / continue / again / slowly / next paragraph;
    the vision LLM only when no OCR engine is installed
  - background memory: silently store what the glasses see every N seconds
  - ask a question (by voice), answered from memory + the current view
  - daily recap of what was seen today

All LLM work runs on one worker thread so the video and YOLO loops never block.
"""

import queue
import threading
import time
from collections import deque
from datetime import datetime

import cv2
import numpy as np
import requests

from ..config import Config
from ..sos.triggers import match_sos_phrase
from ..speech.listener import Listener
from ..speech.phrases import ASSISTANT_PHRASES
from .commands import (
    NAMED_COMMANDS,
    READING_CONTROLS,
    match_named_command,
    read_mode,
    route_command,
    split_wake_word,
)
from .context import build_ask_context
from .llm import ARABIC_CHARS, VisionLLM, parse_bilingual
from .memory import Memory, sample_rows
from .prompts import ASK_PROMPT, CAPTURE_PROMPT, DESCRIBE_PROMPT, IDENTIFY_PROMPT, READ_PROMPT, RECAP_PROMPT
from .reading_session import ReadingSession

# Image problem → phrase asking the wearer to fix it (OCR)
_OCR_HINTS = {"dark": "ocr_dark", "blurry": "ocr_blurry", "glare": "ocr_glare", "tilted": "ocr_tilted",
              "closer": "ocr_closer"}


class Assistant:
    def __init__(self, streamer, detector, voice):
        self.streamer = streamer
        self.detector = detector
        self.voice    = voice
        self.memory   = Memory() if Config.MEMORY_ENABLED else None
        self.listener = Listener()
        self.llm      = VisionLLM()

        self._jobs          = queue.Queue()
        self._user_pending  = False   # a user request is queued or running
        self._running       = False
        self._thread        = None
        self._last_capture  = 0
        self._last_thumb    = None
        self._warned_offline = False
        self._history       = deque(maxlen=3)   # (ts, question, answer) for follow-ups
        # Optional parts, set by app.py when available:
        self.faces         = None   # vision.faces.FaceEngine
        self.conversations = None   # conversations.ConversationRecorder
        self.translator    = None   # conversations.LiveTranslator
        self.sos           = None   # sos.SosService ("Basira, help" by push-to-talk)
        self.ocr           = None   # vision.ocr_service.OcrService; None = vision-LLM read
        # Optional callable returning a better still for describe/read/identify/ask
        # (e.g. an Omi Glass photo); falls back to the live camera frame.
        self.snapshot_provider = None
        self.reading       = ReadingSession(voice)
        self._ocr_cancel   = None   # threading.Event of the OCR request in progress

    # ── Lifecycle ─────────────────────────────────────

    def start(self):
        self._running = True
        self._thread  = threading.Thread(target=self._run, daemon=True, name="assistant")
        self._thread.start()
        print(f"[Assistant] Started — model: {Config.VISION_MODEL}, "
              f"memory: {'on' if self.memory else 'off'}")

    def stop(self):
        self._running = False
        self.preempt_for_sos()
        self.reading.clear()
        if self.memory:
            self.memory.close()

    # ── Public requests (called from the display loop, never block) ──

    def describe(self):
        self._submit(self._do_describe, "looking")

    def read_text(self, mode="text"):
        self._submit(lambda: self._do_read(mode), "reading")

    def reading_active(self):
        """True while text is being read aloud."""
        return self.reading.active

    def ocr_in_progress(self):
        """True while a "read this" request is capturing / recognising (before reading aloud)."""
        return self._ocr_cancel is not None

    def stop_reading(self, confirm=False):
        """Stop reading aloud at once, and cancel OCR still in progress so its text is never read.
        True if something was stopped; confirm=True then says a short "Stopped reading"."""
        cancel = self._ocr_cancel
        if cancel is not None:
            cancel.set()
        stopped = self.reading.stop() or cancel is not None
        if stopped and confirm:
            self._say_phrase("ocr_stopped")
        return stopped

    def preempt_for_sos(self, *_args, **_kwargs):
        """An SOS was triggered: cancel OCR in progress (kills Tesseract) and stop reading. Never blocks."""
        cancel = self._ocr_cancel
        if cancel is not None:
            cancel.set()
        self.reading.stop()

    def recap(self):
        self._submit(self._do_recap, "thinking")

    def identify(self):
        self._submit(self._do_identify, "looking")

    def remember_face(self, name):
        self._submit(lambda: self._do_remember_face(name), "looking")

    def forget_face(self, name):
        self._submit(lambda: self._do_forget_face(name), None)

    def known_faces(self):
        self._submit(self._do_known_faces, None)

    def run_command(self, command, text):
        """Dispatch a routed command; `text` is the utterance (for names / questions)."""
        if command == "mute":
            self.voice.mute(cue=True)
            return
        if command == "unmute":
            self.voice.unmute(announce=True)
            return
        if command in ("volume_up", "volume_down"):
            level = self.voice.change_volume(0.1 if command == "volume_up" else -0.1)
            self.voice.say_text(f"Volume {round(level * 100)} percent",
                                f"الصوت {round(level * 100)} في المية", "high")
            return
        if command.startswith("language_"):
            Config.LANGUAGE = {"language_en": "en", "language_ar": "ar",
                               "language_both": "both"}[command]
            self.voice.say_text("Language changed", "تم تغيير اللغة", "high")
            return
        if command == "battery":
            provider = getattr(self, "battery_provider", None)
            level = provider() if provider else None
            if level is None:
                self.voice.say_text("Battery status is unavailable.",
                                    "حالة البطارية غير متاحة.", "high")
            else:
                self.voice.say_text(f"Battery {round(level)} percent",
                                    f"البطارية {round(level)} في المية", "high")
            return
        if command in READING_CONTROLS:
            self.reading_control(command)     # instant, never "busy": not a worker job
            return
        job, phrase_key = self._command_job(command, text)
        if job:
            self._submit(job, phrase_key)

    def _command_job(self, command, text):
        """(job, phrase to say first) for a routed command, or (None, None)."""
        if command in READING_CONTROLS:
            return (lambda: self.reading_control(command), None)
        if command == "read":
            mode = read_mode(text)
            return (lambda: self._do_read(mode), "reading")
        if command in NAMED_COMMANDS and command != "known":
            _cmd, arg = match_named_command(text)
            if not arg:
                return None, None
            named = {
                "remember":  (lambda: self._do_remember_face(arg), "looking"),
                "forget":    (lambda: self._do_forget_face(arg), None),
                "done_task": (lambda: self._do_done_task(arg), None),
            }
            return named.get(command, (lambda: self._say_phrase("voice_only"), None))
        if command == "ask":
            return (lambda: self._do_ask(text), "thinking")
        return {
            "describe":      (self._do_describe, "looking"),
            "identify":      (self._do_identify, "looking"),
            "recap":         (self._do_recap, "thinking"),
            "known":         (self._do_known_faces, None),
            "tasks":         (self._do_tasks, None),
            "translate_on":  (lambda: self._do_translate(True), None),
            "translate_off": (lambda: self._do_translate(False), None),
            # need the glasses mic audio: handled by voice_command.VoiceCommandModule
            "learn_voice":   (lambda: self._say_phrase("voice_only"), None),
            "who_speaking":  (lambda: self._say_phrase("voice_only"), None),
        }.get(command, (None, None))

    def ask_by_voice(self):
        if not Listener.available():
            self._say_phrase("no_mic")
            print("[Assistant] Voice input needs: pip install sounddevice faster-whisper")
            return
        self._submit(self._do_listen_and_answer, None)

    def ask(self, question):
        self._submit(lambda: self._do_ask(question), "thinking")

    # ── Worker ────────────────────────────────────────

    def _submit(self, job, phrase_key):
        # A new request replaces whatever is being read aloud — even when it then has to wait:
        # reading starts inside the read job, just before that job stops counting as busy.
        self.reading.stop()
        if self._user_pending:
            self._say_phrase("busy")
            return
        self._user_pending = True
        if phrase_key:
            self._say_phrase(phrase_key)
        self._jobs.put(job)

    def _run(self):
        while self._running:
            try:
                job = self._jobs.get(timeout=1)
            except queue.Empty:
                try:
                    self._maybe_capture()
                except Exception as e:
                    print(f"[Memory] Capture error: {e}")
                continue
            try:
                job()
            except requests.RequestException as e:
                self._handle_offline(e)
            except Exception as e:
                print(f"[Assistant] Error: {e}")
            finally:
                self._user_pending = False

    # ── Jobs ──────────────────────────────────────────

    def _do_describe(self):
        frame = self._view()
        if frame is None:
            return
        try:
            reply = self._chat(DESCRIBE_PROMPT + VisionLLM.lang_instruction(), frame)
        except requests.RequestException as e:
            self._log_offline(e)
            self._describe_offline()
            return
        en, ar = parse_bilingual(reply)
        self.voice.say_text(en, ar)
        self._remember("described", en or ar)

    def _describe_offline(self):
        """Ollama down: what YOLO (+ depth) recognises, with rough directions and hazards.
        Introduced as a basic description so it never passes for full scene understanding."""
        from ..vision.scene import describe_offline
        boxes, obstacles = self._detections()
        self._say_phrase("offline_basic")
        self.voice.say_text(*describe_offline(boxes, obstacles))

    def _detections(self):
        """(latest YOLO boxes, latest depth distances or None) — empty without a detector."""
        if self.detector is None:
            return [], None
        get_obstacles = getattr(self.detector, "get_obstacles", None)
        return self.detector.get_boxes(), (get_obstacles() if get_obstacles else None)

    def _do_read(self, mode="text", slow=False):
        if self.ocr is None:
            self._do_read_llm()
            return
        from ..vision.ocr_service import CAMERA, CANCELLED, capture_still
        cancel = threading.Event()
        self._ocr_cancel = cancel
        try:
            result = self.ocr.read(
                lambda: capture_still(self.streamer, self.snapshot_provider, cancel=cancel),
                mode, cancel, on_hint=lambda key: self._say_phrase(_OCR_HINTS.get(key, "ocr_closer")))
        finally:
            self._ocr_cancel = None
        print(f"[OCR] {mode}: {result.log_summary()}" + (f" error={result.error}" if result.error else ""))
        if Config.OCR_LOG_TEXT and result.has_text:
            print(f"[OCR] Text: {result.text!r}")

        if result.error == CANCELLED:
            return                                    # an SOS took over: say nothing
        if result.error == CAMERA:
            self._say_phrase("ocr_camera")
            return
        if result.error and not result.has_text:
            self._say_phrase("ocr_failed")
            return
        if not result.has_text:
            issues = result.quality.get("issues", [])
            key = next((k for k in ("dark", "blurry", "glare", "tilted") if k in issues), None)
            # After a recapture the hint was already said: end with the plain "couldn't read"
            self._say_phrase(_OCR_HINTS[key] if key and result.attempts <= 1 else "ocr_no_text")
            return

        intro, outro = [], []
        if result.important and (result.uncertain or {"blurry", "glare", "partial"} & set(result.warnings)):
            intro.append("ocr_verify")
        elif result.uncertain:
            intro.append("ocr_unsure")
        if "partial" in result.warnings:
            outro.append("ocr_partial")
        self.reading.load(result, intro, outro, slow=slow)
        if Config.OCR_REMEMBER_TEXT:
            self._remember("read", result.text)

    def reading_control(self, command):
        """Reading playback commands ("stop reading", "اقرأ ببطء", ...); never blocks."""
        r = self.reading
        if command == "read_stop":
            self.stop_reading(confirm=True)           # spoken "stop": confirm it was heard
        elif command == "read_pause":
            if r.stop():
                self._say_phrase("ocr_paused")
        elif command == "read_resume":
            if not r.resume():
                self._say_phrase("ocr_end" if r.has_text() else "ocr_nothing")
        elif command == "read_again":
            if not r.again():
                self._say_phrase("ocr_nothing")
        elif command == "read_slow":
            if not r.slower():                        # nothing read yet: read what's in front, slowly
                self._submit(lambda: self._do_read("text", slow=True), "reading")
        elif command == "read_next":
            if not r.next_paragraph():
                self._say_phrase("ocr_end" if r.has_text() else "ocr_nothing")
        elif command == "save_text":
            result = r.result
            if result is not None and self.memory:
                self.memory.add("read", result.text)
                self._say_phrase("ocr_saved")
            else:
                self._say_phrase("ocr_nothing")

    def _do_read_llm(self):
        """Fallback without an OCR engine: the vision LLM reads (it may guess; no confidence)."""
        frame = self._view()
        if frame is None:
            return
        try:
            text = self._chat(READ_PROMPT, frame, json_out=False).strip()
        except requests.RequestException as e:
            # No OCR engine and no LLM: say so — never guess at text
            self._log_offline(e)
            print("[OCR] No offline text reader: sudo apt install tesseract-ocr tesseract-ocr-ara tesseract-ocr-eng")
            self._say_phrase("ocr_unavailable")
            return
        if not text or "NO_TEXT" in text:
            self.voice.say_text("I can't find any text", "مش لاقي أي كلام مكتوب")
            return
        voice = Config.VOICE_AR if ARABIC_CHARS.search(text) else Config.VOICE_EN
        self.voice.say_raw(text, voice)
        self._remember("read", text)

    def _do_identify(self):
        frame = self._view()
        if frame is None:
            return
        matches = self.faces.identify(frame) if self.faces else []
        known   = [m for m in matches if m.name]
        if known:
            # Known people: offline and instant, no LLM needed
            self.voice.say_text(", ".join(f"{m.name} {m.dir_en}" for m in known),
                                "، ".join(f"{m.name} {m.dir_ar}" for m in known))
            self._remember("person", "Met " + ", ".join(m.name for m in known))
            if len(known) == len(matches):
                return
        # Unknown person (or no face found): describe them with the vision LLM
        try:
            reply = self._chat(IDENTIFY_PROMPT + VisionLLM.lang_instruction(), frame)
        except requests.RequestException as e:
            self._log_offline(e)
            self._identify_offline(matches)
            return
        en, ar = parse_bilingual(reply)
        self.voice.say_text(en, ar)
        self._remember("person", en or ar)
        if self.faces and len(known) < len(matches):
            self._say_phrase("face_hint")

    def _identify_offline(self, matches):
        """Ollama down: count the faces not recognised, with their rough position in the image.
        Never a guessed name or a description; known names were already said."""
        from ..vision.scene import people_without_faces, unknown_faces_text
        unknown = [m for m in matches if not m.name]
        if unknown:
            self.voice.say_text(*unknown_faces_text(unknown))
            self._say_phrase("face_hint")
            return
        if not self.faces:
            self.voice.say_text("Face recognition is not installed", "التعرف على الوجوه غير مثبت")
        people = people_without_faces(self._detections()[0])
        if people:
            self.voice.say_text(*people)
        elif self.faces:
            self._say_phrase("no_face")

    def _do_remember_face(self, name):
        if not self.faces:
            self.voice.say_text("Face recognition is not installed", "التعرف على الوجوه غير مثبت")
            return
        frame = self._view()
        if frame is None:
            return
        from ..vision.faces import ENROLL_OK, MANY_FACES, NO_FACE, TOO_SMALL
        result = self.faces.enroll(frame, name)
        if result == ENROLL_OK:
            self.voice.say_text(f"Saved. I will remember {name}", f"تمام، هفتكر {name}")
            self._remember("person", f"Saved face of {name}")
        else:
            self._say_phrase({NO_FACE: "no_face", MANY_FACES: "many_faces",
                              TOO_SMALL: "far_face"}[result])

    def _do_forget_face(self, name):
        if self.faces and self.faces.forget(name):
            self.voice.say_text(f"I forgot {name}", f"تمام، نسيت {name}")
        else:
            self.voice.say_text(f"I don't know anyone called {name}", f"مش عارف حد اسمه {name}")

    def _do_known_faces(self):
        names = self.faces.names() if self.faces else []
        if not names:
            self._say_phrase("no_faces_saved")
            return
        self.voice.say_text("I know " + ", ".join(names), "أنا عارف " + "، ".join(names))

    def _do_listen_and_answer(self):
        self._say_phrase("listening")
        self.voice.wait_until_idle(timeout=5)   # don't record our own voice
        question, _lang = self.listener.listen()
        if not question:
            self._say_phrase("not_heard")
            return
        sos_lang = match_sos_phrase(question) if self.sos else None
        if sos_lang:
            print("[Assistant] Voice command: SOS")
            self.sos.trigger("voice", sos_lang)
            return

        # The button press already says "this is for Basira": the wake word is optional here,
        # but must be removed so "Basira, remember this is Ahmed" routes like a voice command
        _woke, question = split_wake_word(question)
        if not question:
            self._say_phrase("not_heard")
            return
        command = route_command(question)
        print(f"[Assistant] Voice command: {command}")
        job, phrase_key = self._command_job(command, question)
        if job:
            if command == "ask":
                self._say_phrase("thinking")
            job()

    def _do_ask(self, question):
        store = self.conversations.store if self.conversations else None
        context = build_ask_context(question, self.memory, store)
        if self.conversations:
            now_talk = self.conversations.in_progress()
            if now_talk:
                context["log"] += "\n\nConversation happening now:\n" + now_talk
        recent = [h for h in self._history if time.time() - h[0] < 600]
        history = "\n".join(f"Me: {q}\nYou: {a}" for _ts, q, a in recent) or "(none)"
        prompt = ASK_PROMPT.format(question=question, history=history,
                                   now=datetime.now().strftime("%A %Y-%m-%d %H:%M"), **context)
        en, ar = parse_bilingual(
            self._chat(prompt + VisionLLM.lang_instruction(), self._view()))
        self.voice.say_text(en, ar)
        self._history.append((time.time(), question, en or ar))
        self._remember("question", question)
        self._remember("answer", en or ar)

    def _do_tasks(self):
        items = self.conversations.store.open_action_items(limit=5) if self.conversations else []
        if not items:
            self.voice.say_text("You have no open tasks", "مفيش عندك مهام")
            return
        texts = [t for _id, t in items]
        if ARABIC_CHARS.search(" ".join(texts)):
            self.voice.say_raw(f"عندك {len(texts)} مهام: " + "، ".join(texts), Config.VOICE_AR)
        else:
            self.voice.say_raw(f"You have {len(texts)} tasks: " + ". ".join(texts), Config.VOICE_EN)

    def _do_done_task(self, description):
        done = self.conversations.store.complete_action_item(description) if self.conversations else None
        if done:
            voice = Config.VOICE_AR if ARABIC_CHARS.search(done) else Config.VOICE_EN
            self.voice.say_raw(("تمام، خلصت: " if voice == Config.VOICE_AR else "Done: ") + done, voice)
        else:
            self.voice.say_text("I can't find that task", "مش لاقي المهمة دي")

    def _do_translate(self, on):
        if not self.translator:
            self.voice.say_text("Translation is not available", "الترجمة مش متاحة")
            return
        self.translator.enabled = on
        if on:
            self.voice.say_text("Translation on", "الترجمة شغالة")
        else:
            self.voice.say_text("Translation off", "وقفت الترجمة")

    def _do_recap(self):
        rows = self.memory.today() if self.memory else []
        if not rows:
            self._say_phrase("no_memory")
            return
        log = Memory.format(sample_rows(rows, 150))
        en, ar = parse_bilingual(
            self._chat(RECAP_PROMPT.format(log=log) + VisionLLM.lang_instruction()))
        self.voice.say_text(en, ar)

    # ── Background memory capture ─────────────────────

    def _maybe_capture(self):
        if not self.memory or (time.time() - self._last_capture) < Config.MEMORY_INTERVAL:
            return
        self._last_capture = time.time()

        frame = self.streamer.get_frame()
        if frame is None or not self._scene_changed(frame):
            return

        objects = sorted({b["label"] for b in self.detector.get_boxes()})
        try:
            note = self._chat(CAPTURE_PROMPT, frame, json_out=False)
        except requests.RequestException as e:
            self._handle_offline(e, silent=True)
            return
        self.memory.add("scene", note, objects)
        print(f"[Memory] Stored: {note[:80]}")

    def _scene_changed(self, frame):
        thumb = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (32, 32)).astype(np.float32)
        changed = (self._last_thumb is None or
                   float(np.mean(np.abs(thumb - self._last_thumb))) >= Config.MEMORY_CHANGE_THRESH)
        if changed:
            self._last_thumb = thumb
        return changed

    # ── Ollama ────────────────────────────────────────

    def _chat(self, prompt, frame=None, json_out=True):
        content = self.llm.chat(prompt, frame, json_out)
        self._warned_offline = False
        return content

    # ── Helpers ───────────────────────────────────────

    def current_view(self):
        """Best still of what the wearer sees (Omi Glass photo or camera frame)."""
        return self._view()

    def _view(self):
        if self.snapshot_provider:
            try:
                frame = self.snapshot_provider()
                if frame is not None:
                    return frame
            except Exception as e:
                print(f"[Assistant] Snapshot failed ({e}) — using camera frame")
        return self.streamer.get_frame()

    def _remember(self, kind, text):
        if self.memory:
            self.memory.add(kind, text)

    def _say_phrase(self, key):
        en, ar = ASSISTANT_PHRASES[key]
        self.voice.say(en, ar, "high")

    def _log_offline(self, error):
        if not self._warned_offline:
            print(f"[Assistant] Ollama unavailable ({error}). Install Ollama, then run: "
                  f"ollama pull {Config.VISION_MODEL}")
            self._warned_offline = True

    def _handle_offline(self, error, silent=False):
        self._log_offline(error)
        if not silent:
            self._say_phrase("offline")
