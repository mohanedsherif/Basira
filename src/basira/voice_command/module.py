"""
voice_command/module.py — Hands-free voice commands. Original Basira code.

Pipeline (one background thread):
    glasses mic ──► UtteranceSegmenter (Silero VAD, adapted from Omi)
                ──► STT (Whisper local / Deepgram)
                ──► SpeakerEngine: who said it (optional)
                ──► parse_utterance(): wake word + assistant.route_command()
                ──► Assistant action — or, when it isn't a command, the
                    conversation recorder and the live translator

    "what's in front of me" → describe     "read this"      → read text
    "who is this"           → identify     "recap my day"   → recap
    "Basira, <question>"    → ask (only with the wake word, so ordinary
                              conversation near the wearer never triggers the LLM)
    "Basira, remember this is Ahmed" / "Basira, forget Ahmed" → save / delete a face
                              (wake word required too)
    "who do you know"       → list saved faces
    "Basira, learn my voice" / "Basira, remember this voice is Ahmed" /
    "Basira, forget Ahmed's voice" / "who is talking"  → speaker identification
    "Basira, translate" / "Basira, stop translating"   → live translation
    "what do I need to do" / "Basira, done with <task>" → action items
    "Basira, help" / "يا بصيرة، إلحقني"                → SOS (sos/): matched on the final
                              transcript before any other routing; no LLM involved
    "stop reading" / "وقف القراءة" / "read again" / "عيد الكلام" ... → reading controls

While Basira reads text aloud (Config.OCR_BARGE_IN), the echo guard lets the
mic through so the wearer can say "stop reading" — or "Basira, help" — over
the reading. The mic then also hears the text being read, so in that state only
SOS and reading controls act; everything else is dropped (never recorded as
a conversation, never translated).
"""

import threading
import time

import requests

from ..assistant.commands import READING_CONTROLS, match_named_command, route_command, split_wake_word
from ..config import Config
from ..sos.triggers import match_sos_phrase
from ..speech.phrases import ASSISTANT_PHRASES
from ..speech.speakers import WEARER
from .audio_source import SAMPLE_RATE, make_source
from .stt import make_stt, pcm16_to_float
from .vad import UtteranceSegmenter

# Commands a nearby conversation must never trigger by accident
WAKE_WORD_ONLY = {"ask", "remember", "forget", "name_voice", "forget_voice", "learn_voice",
                  "done_task", "translate_on", "translate_off", "save_text"}
# Commands that need the utterance audio, so they run here instead of in the Assistant
VOICE_COMMANDS = {"learn_voice", "name_voice", "forget_voice", "who_speaking"}
LAST_VOICE_WINDOW = 60   # seconds: "remember this voice" means someone who spoke this recently

def parse_utterance(text):
    """Return (command, remaining_text); command is None when nothing should run."""
    woke, t = split_wake_word(text)
    if not t or (Config.REQUIRE_WAKE_WORD and not woke):
        return None, t
    command = route_command(t)
    # Free questions and anything that saves or deletes data need the wake word
    if command in WAKE_WORD_ONLY and not woke:
        return None, t
    return command, t


class VoiceCommandModule:
    def __init__(self, assistant, voice, speakers=None, sos=None):
        self.assistant = assistant
        self.voice     = voice
        self.speakers  = speakers    # speech.speakers.SpeakerEngine, optional
        self.sos       = sos         # sos.SosService, optional
        self.source    = make_source()
        self.stt       = make_stt(assistant.listener)
        self._running  = False
        self._last_other = None      # (ts, voiceprint, name) of the last speaker who wasn't the wearer
        self._over_reading = False   # the current utterance overlapped Basira reading aloud

    @staticmethod
    def missing_requirements():
        """Human-readable list of what's missing; empty if the module can run."""
        import importlib.util
        from pathlib import Path

        from .stt import DeepgramSTT, WhisperSTT
        missing = []
        if importlib.util.find_spec("onnxruntime") is None:
            missing.append("pip install onnxruntime")
        if not Path(Config.VAD_MODEL_PATH).exists():
            missing.append(f"VAD model at {Config.VAD_MODEL_PATH}")
        if not (WhisperSTT.available() or DeepgramSTT.available()):
            missing.append("pip install faster-whisper (or set DEEPGRAM_API_KEY)")
        if Config.VOICE_COMMAND_SOURCE == "mic" and importlib.util.find_spec("sounddevice") is None:
            missing.append("pip install sounddevice")
        if Config.VOICE_COMMAND_SOURCE == "omi_ble":
            missing += [f"pip install {m}" for m in ("bleak", "opuslib")
                        if importlib.util.find_spec(m) is None]
        return missing

    def start(self):
        self._running = True
        self.source.start()
        threading.Thread(target=self._run, daemon=True, name="voice-command").start()
        print(f"[VoiceCmd] Started — source: {Config.VOICE_COMMAND_SOURCE}, STT: {self.stt.name}")

    def stop(self):
        self._running = False
        self.source.stop()

    def _run(self):
        segmenter = UtteranceSegmenter(SAMPLE_RATE)
        while self._running:
            chunk = self.source.read()
            if chunk is None:
                continue
            # Echo guard: don't transcribe Basira's own speech picked up by the mic
            # (except while reading aloud, so "stop reading" / SOS can interrupt)
            if self._reading_aloud():
                self._over_reading = True     # this utterance may contain the text read aloud
            elif self._over_reading:
                segmenter.reset()             # reading just ended: drop audio that overlapped it
                self._over_reading = False
                continue
            elif Config.VOICE_COMMAND_ECHO_GUARD and self.voice.is_busy():
                segmenter.reset()
                continue
            utterance = segmenter.process(chunk)
            if utterance:
                try:
                    self._handle(utterance)
                except requests.RequestException as e:
                    print(f"[VoiceCmd] STT request failed: {e}")
                except Exception as e:
                    print(f"[VoiceCmd] Error: {e}")
                self.source.drain()   # skip audio that queued up during STT
                segmenter.reset()

    def _handle(self, utterance):
        translator = self.assistant.translator
        text, lang = self.stt.transcribe(utterance, SAMPLE_RATE,
                                         auto_detect=bool(translator and translator.enabled))
        if not text:
            return
        # SOS first: no wake-word routing, speaker ID or LLM between the wearer and help
        sos_lang = match_sos_phrase(text) if self.sos else None
        if sos_lang:
            print(f"[VoiceCmd] '{text}' -> SOS")
            self.sos.trigger("voice", sos_lang)
            return
        command, rest = parse_utterance(text)
        if self._reading_aloud() or getattr(self, "_over_reading", False):
            # The mic hears the text being read: act only on reading controls
            if command in READING_CONTROLS:
                print(f"[VoiceCmd] reading control -> {command}")
                self.assistant.run_command(command, rest)
            return
        if command in READING_CONTROLS and not self._has_reading():
            command = None       # "stop" / "next" with nothing to read: ordinary speech
        now = time.time()
        emb, speaker = self._identify(utterance)
        if command is None:
            self._heard(text, lang, emb, speaker, now)
            return
        print(f"[VoiceCmd] '{text}' -> {command}")
        if command in VOICE_COMMANDS:
            self._voice_command(command, rest, emb)
        else:
            self.assistant.run_command(command, rest)

    # ── Reading aloud (OCR) ───────────────────────────

    def _reading_aloud(self):
        """Text is being read aloud and barge-in is on: the mic stays open for reading controls."""
        active = getattr(self.assistant, "reading_active", None)
        return bool(Config.OCR_BARGE_IN and active and active())

    def _has_reading(self):
        """A reading session exists (playing, paused, or finished but replayable), or OCR is
        still running — so "stop" right after "read this" cancels it instead of being ignored."""
        reading = getattr(self.assistant, "reading", None)
        ocr_busy = getattr(self.assistant, "ocr_in_progress", None)
        return bool((reading and (reading.active or reading.has_text())) or (ocr_busy and ocr_busy()))

    # ── Speech that isn't a command ───────────────────

    def _identify(self, utterance):
        """(voiceprint, name) of the speaker; name is WEARER, a saved name or None."""
        if not self.speakers:
            return None, None
        emb = self.speakers.embed(pcm16_to_float(utterance), SAMPLE_RATE)
        return emb, self.speakers.identify(emb).name

    def _heard(self, text, lang, emb, speaker, ts):
        is_wearer = speaker == WEARER
        if not is_wearer and emb is not None:
            self._last_other = (ts, emb, speaker)
        label = Config.USER_NAME if is_wearer else (speaker or "Someone")
        if self.assistant.conversations:
            self.assistant.conversations.add(text, label, ts)
        if self.assistant.translator:
            self.assistant.translator.offer(text, lang, is_wearer)

    # ── Speaker commands ──────────────────────────────

    def _voice_command(self, command, rest, emb):
        say = self.voice.say_text
        if not self.speakers:
            say("Voice recognition is not installed", "التعرف على الصوت غير مثبت")
            return
        last = self._last_other
        if last and time.time() - last[0] > LAST_VOICE_WINDOW:
            last = None

        if command == "learn_voice":
            # the command itself was said by the wearer: its audio is the sample
            if self.speakers.enroll(WEARER, emb):
                say("Got it. Say it once or twice more so I learn your voice well",
                    "تمام، قولها مرة أو اتنين كمان عشان أتعلم صوتك كويس")
            else:
                say("Please say it a little longer", "قولها أطول شوية")
        elif command == "name_voice":
            _cmd, name = match_named_command(rest)
            if not name:
                return
            if not last:
                self.voice.say(*ASSISTANT_PHRASES["no_voice"], "high")
                return
            self.speakers.enroll(name, last[1])
            self._last_other = (last[0], last[1], name)
            say(f"Saved. I will recognise {name}'s voice", f"تمام، هعرف صوت {name}")
        elif command == "forget_voice":
            _cmd, name = match_named_command(rest)
            if name and self.speakers.forget(name):
                say(f"I forgot {name}'s voice", f"تمام، نسيت صوت {name}")
            else:
                say(f"I don't know {name}'s voice", f"مش عارف صوت {name}")
        elif command == "who_speaking":
            if not last:
                self.voice.say(*ASSISTANT_PHRASES["no_voice"], "high")
            elif last[2]:
                say(f"{last[2]} is talking", f"{last[2]} بيتكلم")
            else:
                say("I don't know this voice", "مش عارف الصوت ده")
