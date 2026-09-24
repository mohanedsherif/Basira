"""
assistant/assistant.py — AI assistant features inspired by Omi / omiGlass:
  - describe the scene with a local vision LLM (Ollama)
  - read visible text aloud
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
from .commands import NAMED_COMMANDS, match_named_command, route_command
from .context import build_ask_context
from .llm import ARABIC_CHARS, VisionLLM, parse_bilingual
from .memory import Memory, sample_rows
from .prompts import ASK_PROMPT, CAPTURE_PROMPT, DESCRIBE_PROMPT, IDENTIFY_PROMPT, READ_PROMPT, RECAP_PROMPT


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
        # Optional callable returning a better still for describe/read/identify/ask
        # (e.g. an Omi Glass photo); falls back to the live camera frame.
        self.snapshot_provider = None

    # ── Lifecycle ─────────────────────────────────────

    def start(self):
        self._running = True
        self._thread  = threading.Thread(target=self._run, daemon=True, name="assistant")
        self._thread.start()
        print(f"[Assistant] Started — model: {Config.VISION_MODEL}, "
              f"memory: {'on' if self.memory else 'off'}")

    def stop(self):
        self._running = False
        if self.memory:
            self.memory.close()

    # ── Public requests (called from the display loop, never block) ──

    def describe(self):
        self._submit(self._do_describe, "looking")

    def read_text(self):
        self._submit(self._do_read, "reading")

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
        job, phrase_key = self._command_job(command, text)
        if job:
            self._submit(job, phrase_key)

    def _command_job(self, command, text):
        """(job, phrase to say first) for a routed command, or (None, None)."""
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
            "read":          (self._do_read, "reading"),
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
        en, ar = parse_bilingual(self._chat(DESCRIBE_PROMPT + VisionLLM.lang_instruction(), frame))
        self.voice.say_text(en, ar)
        self._remember("described", en or ar)

    def _do_read(self):
        frame = self._view()
        if frame is None:
            return
        text = self._chat(READ_PROMPT, frame, json_out=False).strip()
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
        en, ar = parse_bilingual(self._chat(IDENTIFY_PROMPT + VisionLLM.lang_instruction(), frame))
        self.voice.say_text(en, ar)
        self._remember("person", en or ar)
        if self.faces and len(known) < len(matches):
            self._say_phrase("face_hint")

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

    def _handle_offline(self, error, silent=False):
        if not self._warned_offline:
            print(f"[Assistant] Ollama unavailable ({error}). Install Ollama, then run: "
                  f"ollama pull {Config.VISION_MODEL}")
            self._warned_offline = True
        if not silent:
            self._say_phrase("offline")
