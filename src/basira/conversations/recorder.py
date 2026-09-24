"""
conversations/recorder.py — Turn what the wearer hears into processed conversations.

Flow (adapted from Omi's listen → finalize → process_conversation pipeline):
    add(text, speaker)          every utterance that isn't a command
    silence > CONVERSATION_TIMEOUT  → the conversation is saved as "pending"
    worker thread               discard check → title / overview / action items / facts

The discard rule follows Omi: long transcripts (> CONVERSATION_KEEP_WORDS) are
always kept, shorter ones are judged by the LLM, and an LLM error keeps them
(fail open). Conversations still pending at shutdown, or when Ollama was
unreachable, are processed on the next start.
"""

import json
import queue
import threading
import time
from collections import namedtuple
from datetime import datetime

import requests

from ..config import Config
from .prompts import DISCARD_PROMPT, SHORT_NOTE, STRUCTURE_PROMPT
from .store import ConversationStore

Segment = namedtuple("Segment", "ts speaker text")

CATEGORIES = {"personal", "education", "health", "finance", "work", "social", "travel", "shopping", "other"}


def output_language():
    return "Arabic" if Config.LANGUAGE == "ar" else "English"


def format_transcript(segments):
    return "\n".join(f"[{datetime.fromtimestamp(s.ts).strftime('%H:%M:%S')}] {s.speaker}: {s.text}"
                     for s in segments)


def parse_json(content, default):
    try:
        data = json.loads(content)
        return data if isinstance(data, dict) else default
    except (ValueError, TypeError):
        return default


def _str_list(value, limit=10):
    if not isinstance(value, list):
        return []
    return [str(v).strip() for v in value if str(v).strip()][:limit]


class ConversationRecorder:
    def __init__(self, llm, store=None, memory=None):
        self.llm      = llm
        self.store    = store or ConversationStore()
        self.memory   = memory
        self._segments = []
        self._lock     = threading.Lock()
        self._jobs     = queue.Queue()
        self._running  = False

    # ── Lifecycle ─────────────────────────────────────

    def start(self):
        self._running = True
        for conversation_id in self.store.pending_ids():   # left over from last run
            self._jobs.put(conversation_id)
        threading.Thread(target=self._watch, daemon=True, name="conversation-watch").start()
        threading.Thread(target=self._work, daemon=True, name="conversation-worker").start()
        print(f"[Conversations] Started — ends after {Config.CONVERSATION_TIMEOUT}s of silence")

    def stop(self):
        with self._lock:
            self._finalize_locked()   # saved as pending; processed on the next start
        self._running = False

    # ── Input ─────────────────────────────────────────

    def add(self, text, speaker, ts=None):
        ts = ts or time.time()
        with self._lock:
            if self._segments and ts - self._segments[-1].ts > Config.CONVERSATION_TIMEOUT:
                self._finalize_locked()
            self._segments.append(Segment(ts, speaker, text.strip()))

    def in_progress(self):
        """Transcript of the conversation happening now (not yet saved)."""
        with self._lock:
            return format_transcript(self._segments)

    def _finalize_locked(self):
        if not self._segments:
            return
        segs, self._segments = self._segments, []
        conversation_id = self.store.create(segs[0].ts, segs[-1].ts, format_transcript(segs))
        print(f"[Conversations] Saved conversation {conversation_id} ({len(segs)} lines)")
        self._jobs.put(conversation_id)

    def _watch(self):
        while self._running:
            time.sleep(5)
            with self._lock:
                if self._segments and time.time() - self._segments[-1].ts > Config.CONVERSATION_TIMEOUT:
                    self._finalize_locked()

    def _work(self):
        while self._running:
            try:
                conversation_id = self._jobs.get(timeout=1)
            except queue.Empty:
                continue
            try:
                self.process(conversation_id)
            except requests.RequestException as e:
                print(f"[Conversations] LLM unavailable ({e}) — will retry on next start")
            except Exception as e:
                print(f"[Conversations] Error processing {conversation_id}: {e}")

    # ── Processing ────────────────────────────────────

    def process(self, conversation_id):
        """Discard or structure one saved conversation; returns the structure dict or None."""
        row = self.store.get(conversation_id)
        if row is None:
            return None
        _id, started, finished, transcript, *_rest = row
        words = len(transcript.split())
        if words <= Config.CONVERSATION_KEEP_WORDS and self._should_discard(
                transcript, finished - started, words):
            self.store.mark_discarded(conversation_id)
            print(f"[Conversations] Discarded conversation {conversation_id}")
            return None

        data = parse_json(self.llm.chat(STRUCTURE_PROMPT.format(
            user_name=Config.USER_NAME, transcript=transcript, language=output_language(),
            started_at=datetime.fromtimestamp(started).strftime("%A %Y-%m-%d %H:%M"))), {})
        title    = str(data.get("title") or "Conversation").strip()
        overview = str(data.get("overview") or "").strip()
        category = str(data.get("category") or "other").strip().lower()
        category = category if category in CATEGORIES else "other"
        tasks, facts = _str_list(data.get("action_items")), _str_list(data.get("facts"))
        self.store.save_structure(conversation_id, title, overview, category, tasks, facts)
        if self.memory:
            self.memory.add("conversation", f"{title}: {overview}", ts=started)
        print(f"[Conversations] {title} — {len(tasks)} tasks, {len(facts)} facts")
        return {"title": title, "overview": overview, "category": category,
                "action_items": tasks, "facts": facts}

    def _should_discard(self, transcript, duration, words):
        prompt = DISCARD_PROMPT.format(
            transcript=transcript, duration=int(duration), words=words,
            short_note=SHORT_NOTE if duration < 120 else "")
        try:
            return bool(parse_json(self.llm.chat(prompt), {}).get("discard", False))
        except requests.RequestException:
            raise
        except Exception as e:
            print(f"[Conversations] Discard check failed ({e}) — keeping")
            return False
