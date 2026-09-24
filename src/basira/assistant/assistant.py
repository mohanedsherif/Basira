"""
core/assistant.py — AI assistant features inspired by Omi / omiGlass:
  - describe the scene with a local vision LLM (Ollama)
  - read visible text aloud
  - background memory: silently store what the glasses see every N seconds
  - ask a question (by voice), answered from memory + the current view
  - daily recap of what was seen today

All LLM work runs on one worker thread so the video and YOLO loops never block.
"""

import base64
import json
import queue
import re
import threading
import time

import cv2
import numpy as np
import requests

from ..config import Config
from .listener import Listener
from .memory import Memory
from .voice import ASSISTANT_PHRASES

ARABIC_CHARS = re.compile(r"[؀-ۿ]")

SYSTEM_PROMPT = (
    "You are Basira, the assistant inside smart glasses worn by a blind or visually "
    "impaired person. You see through the glasses' camera. Speak directly to the "
    "wearer in short, plain sentences meant to be read aloud. Put safety first: "
    "mention obstacles and hazards before anything else. Never mention images, "
    "photos, cameras or logs. If you are not sure, say so instead of guessing."
)

DESCRIBE_PROMPT = (
    "Describe what is in front of me in 2 to 3 short sentences: hazards or obstacles "
    "first, then the main objects and where they are (on my left, ahead, on my "
    "right), any people, and any readable text."
)

READ_PROMPT = (
    "Read out all readable text in view, exactly as written, in natural reading "
    "order, in its original language. Output only the text itself. If there is no "
    "readable text, output exactly: NO_TEXT"
)

CAPTURE_PROMPT = (
    "In one or two short sentences, note what is here for a later memory log: the "
    "place, main objects, people, and any readable text. English only."
)

IDENTIFY_PROMPT = (
    "Tell me about the person in front of me in 1 to 2 short sentences: where they "
    "are (left, ahead, right), roughly how far, what they look like and their facial "
    "expression. You cannot know who they are, so do not guess a name. If nobody is "
    "in view, say so."
)

ASK_PROMPT = """Answer my question using what you see right now and the log of what my glasses saw earlier (oldest first).

Memory log:
{log}

Question: {question}

Answer in 1 to 3 short sentences. Be specific about times and positions. If the answer is not in the view or the log, say you don't know."""

RECAP_PROMPT = """Here is the log of what my glasses saw today (oldest first):

{log}

Give me a short spoken recap of my day in 4 to 6 sentences, in time order: places I was, people I met, and notable things I read."""

# Voice command patterns (matched on lower-case text). Anything else is a question.
# English patterns are whole-word so "bread" or "what did I read?" don't trigger a read.
COMMANDS = {
    "identify": (r"\bwho('?s| is) (this|that|it|here|there|in front)\b",
                 r"(مين (ده|دي|دا|قدامي)|من هذا|من هذه)"),
    "describe": (r"^describe\b", r"\bwhat'?s in front\b", r"\bwhat is in front\b",
                 r"(وصف|اوصف|أوصف|[اإ]يه قدامي)"),
    "read":     (r"^read\b", r"\bread (this|that|it|the|what)\b", r"^(اقرأ|اقرا|إقرأ|إقرا)"),
    "recap":    (r"\brecap\b", r"\bsummari[sz]e my day\b", r"^(ملخص|لخص)"),
}


# Face commands carry a name. Checked before COMMANDS. Voice commands only run
# remember/forget after the wake word, so a conversation can't save or delete a face.
_DEMONSTRATIVE_AR = r"(?:ده|دي|دا|هذا|هذه|الشخص ده|اللي قدامي)"
FACE_COMMANDS = {
    "remember": (
        r"^(?:please\s+)?(?:remember|save)\s+(?:that\s+)?(?:this person|the person|this|that|him|her)"
        r"\s+(?:is|as)\s+(?P<name>.+)$",
        r"^(?:please\s+)?(?:remember|save)\s+(?P<name>.+?)'?s face$",
        r"^(?:افتكر|إفتكر|احفظ|إحفظ|اتذكر|سجل)\s+(?:ان\s+|إن\s+|أن\s+)?" + _DEMONSTRATIVE_AR +
        r"\s+(?:اسمه\s+|اسمها\s+|هو\s+|هي\s+)?(?P<name>.+)$",
    ),
    "forget": (
        r"^(?:please\s+)?(?:forget|delete)\s+(?P<name>.+?)(?:'s face)?$",
        r"^(?:انسى|انسي|إنسى|امسح)\s+(?:وش\s+)?(?P<name>.+)$",
    ),
    "known": (
        r"\bwho do you (?:know|remember)\b", r"\bwhich (?:people|faces) do you know\b",
        r"(?:مين اللي (?:تعرفهم|انت عارفهم)|تعرف مين)",
    ),
}
_NAME_STOP = re.compile(r"[.!?؟,،]+$")


def match_face_command(text):
    """('remember' | 'forget' | 'known', name or None), or (None, None)."""
    t = text.lower().strip().strip(".!?؟ ")
    for command, patterns in FACE_COMMANDS.items():
        for p in patterns:
            m = re.search(p, t)
            if not m:
                continue
            if "name" not in m.groupdict():
                return command, None
            name = _NAME_STOP.sub("", m.group("name")).strip()
            if 0 < len(name) <= 40 and len(name.split()) <= 4:
                # keep the original capitalisation of the name
                i = text.lower().find(name)
                return command, (text[i:i + len(name)] if i >= 0 else name).strip()
    return None, None


def route_command(text):
    """Map a transcribed utterance to a command name, or 'ask' for a free question."""
    face_command, _name = match_face_command(text)
    if face_command:
        return face_command
    t = text.lower().strip().strip(".!?؟ ")
    for command, patterns in COMMANDS.items():
        if any(re.search(p, t) for p in patterns):
            return command
    return "ask"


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


def sample_rows(rows, limit):
    """Evenly thin a long list (e.g. a full day of memories) down to `limit` rows."""
    if len(rows) <= limit:
        return rows
    step = len(rows) / limit
    return [rows[int(i * step)] for i in range(limit)]


class Assistant:
    def __init__(self, streamer, detector, voice):
        self.streamer = streamer
        self.detector = detector
        self.voice    = voice
        self.memory   = Memory() if Config.MEMORY_ENABLED else None
        self.listener = Listener()

        self._jobs          = queue.Queue()
        self._user_pending  = False   # a user request is queued or running
        self._running       = False
        self._thread        = None
        self._last_capture  = 0
        self._last_thumb    = None
        self._warned_offline = False
        self.faces = None   # core.faces.FaceEngine, set by app.py when available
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
        if command in ("remember", "forget"):
            _cmd, name = match_face_command(text)
            if name:
                (self.remember_face if command == "remember" else self.forget_face)(name)
        elif command == "known":
            self.known_faces()
        elif command == "ask":
            self.ask(text)
        else:
            {"describe": self.describe, "read": self.read_text,
             "identify": self.identify, "recap": self.recap}[command]()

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
        en, ar = parse_bilingual(self._chat(DESCRIBE_PROMPT + self._lang_instruction(), frame))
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
        en, ar = parse_bilingual(self._chat(IDENTIFY_PROMPT + self._lang_instruction(), frame))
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
        from .faces import ENROLL_OK, MANY_FACES, NO_FACE, TOO_SMALL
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

        command = route_command(question)
        print(f"[Assistant] Voice command: {command}")
        if command == "describe":
            self._do_describe()
        elif command == "read":
            self._do_read()
        elif command == "recap":
            self._do_recap()
        elif command == "identify":
            self._do_identify()
        elif command in ("remember", "forget"):
            _cmd, name = match_face_command(question)
            if name:
                (self._do_remember_face if command == "remember" else self._do_forget_face)(name)
        elif command == "known":
            self._do_known_faces()
        else:
            self._say_phrase("thinking")
            self._do_ask(question)

    def _do_ask(self, question):
        log = Memory.format(self.memory.recent()) if self.memory else ""
        prompt = ASK_PROMPT.format(log=log or "(empty)", question=question)
        en, ar = parse_bilingual(
            self._chat(prompt + self._lang_instruction(), self._view()))
        self.voice.say_text(en, ar)
        self._remember("question", question)
        self._remember("answer", en or ar)

    def _do_recap(self):
        rows = self.memory.today() if self.memory else []
        if not rows:
            self._say_phrase("no_memory")
            return
        log = Memory.format(sample_rows(rows, 150))
        en, ar = parse_bilingual(
            self._chat(RECAP_PROMPT.format(log=log) + self._lang_instruction()))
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
        message = {"role": "user", "content": prompt}
        if frame is not None:
            message["images"] = [self._encode(frame)]
        body = {
            "model":    Config.VISION_MODEL,
            "messages": [{"role": "system", "content": SYSTEM_PROMPT}, message],
            "stream":   False,
            "options":  {"temperature": 0.2},
        }
        if json_out:
            body["format"] = "json"

        t0 = time.time()
        r = requests.post(f"{Config.OLLAMA_URL}/api/chat", json=body, timeout=Config.LLM_TIMEOUT)
        if r.status_code == 404:
            raise requests.RequestException(f"model '{Config.VISION_MODEL}' not found")
        r.raise_for_status()
        content = r.json()["message"]["content"]
        print(f"[Assistant] LLM reply in {time.time() - t0:.1f}s")
        self._warned_offline = False
        return content

    @staticmethod
    def _encode(frame):
        h, w = frame.shape[:2]
        if w > Config.LLM_IMAGE_WIDTH:
            frame = cv2.resize(frame, (Config.LLM_IMAGE_WIDTH, int(h * Config.LLM_IMAGE_WIDTH / w)))
        ok, jpg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
        return base64.b64encode(jpg.tobytes()).decode("ascii")

    @staticmethod
    def _lang_instruction():
        if Config.LANGUAGE == "en":
            keys = '{"en": "<answer in English>"}'
        elif Config.LANGUAGE == "ar":
            keys = '{"ar": "<answer in Arabic>"}'
        else:
            keys = '{"en": "<answer in English>", "ar": "<the same answer in Arabic>"}'
        return f"\n\nReply only with JSON in this form: {keys}"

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
