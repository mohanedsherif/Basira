"""
voice_assistant/intents.py — Map a spoken question (Vosk text) to one existing Basira action.

Deliberately small and predictable: keywords and short phrases, matched with some tolerance for
the mistakes the small Vosk model makes ("summarise" -> "some rice", "describe" -> "describes").
Anything else is "unknown", and the user hears what they can ask instead of a guess.

Speech never raises an SOS. Recognition is uncertain, and a false alarm (or a missed one the user
believes was sent) is worse than asking them to hold the SOS button, which is reliable.
"""

import re
from dataclasses import dataclass
from difflib import SequenceMatcher

SUMMARY, DESCRIBE, READ = "summary", "describe", "read"
LABELS = {SUMMARY: "Scene summary", DESCRIBE: "Scene description", READ: "Read text"}

# Checked in this order: the more specific request wins ("describe what you see" is a
# description, "can you see any text" is a reading).
RULES = (
    (READ, {
        "words": ("read", "reading", "reed", "text", "written", "writing", "sign", "label", "letters"),
        "fuzzy": ("reading",),
        "phrases": ("what does this say", "what does it say", "what does that say", "what is written",
                    "what does the sign say", "read it", "read this"),
    }),
    (DESCRIBE, {
        "words": ("describe", "describing", "description", "surroundings", "surrounding", "around"),
        "fuzzy": ("describe", "description", "surroundings"),
        "phrases": ("describe the scene", "describe my surroundings", "where am i", "around me",
                    "what is around me", "tell me about the room"),
    }),
    (SUMMARY, {
        "words": ("see", "seeing", "summary", "summarize", "summarise", "ahead", "front", "objects",
                  "obstacles", "obstacle", "scene", "look", "looking"),
        "fuzzy": ("summary", "summarize", "summarise", "obstacles"),
        "phrases": ("what can you see", "what do you see", "what is in front of me", "in front of me",
                    "what is ahead", "summarize the scene", "what is there", "anything in front"),
    }),
)

EMERGENCY_WORDS = ("emergency", "sos", "ambulance", "police", "help")

# Spoken forms normalised before matching. Vosk's small English model writes "what's" as
# "what's" or "what is"; both become "what is".
CONTRACTIONS = {"what's": "what is", "where's": "where is", "that's": "that is", "it's": "it is",
                "can't": "cannot", "i'm": "i am"}
FUZZY_MIN = 0.8
PHRASE_MIN = 0.82


@dataclass(frozen=True)
class Intent:
    action: str = None          # summary | describe | read, or None
    matched: str = ""           # the word or phrase that decided it (shown in the app)
    emergency: bool = False     # asked for help/SOS: answered with how to raise an SOS

    @property
    def label(self):
        return LABELS.get(self.action, "Not understood")


def normalise(text):
    text = str(text or "").lower()
    words = re.findall(r"[a-z']+", text)
    out = []
    for word in words:
        out.extend(CONTRACTIONS.get(word, word.strip("'")).split())
    return [w for w in out if w]


def _phrase_hit(tokens, phrase):
    """Best match of `phrase` against any window of tokens of about the same length."""
    target = phrase.split()
    joined = " ".join(target)
    best = 0.0
    for size in {len(target) - 1, len(target), len(target) + 1}:
        if size < 1 or size > len(tokens):
            continue
        for start in range(len(tokens) - size + 1):
            window = " ".join(tokens[start:start + size])
            best = max(best, SequenceMatcher(None, window, joined).ratio())
    return best >= PHRASE_MIN


def _match(tokens, rule):
    token_set = set(tokens)
    for word in rule["words"]:
        if word in token_set:
            return word
    for phrase in rule["phrases"]:
        if _phrase_hit(tokens, phrase):
            return phrase
    for word in rule["fuzzy"]:
        for token in tokens:
            if len(token) >= 4 and SequenceMatcher(None, token, word).ratio() >= FUZZY_MIN:
                return word
    return None


def classify(text):
    tokens = normalise(text)
    if not tokens:
        return Intent()
    for action, rule in RULES:
        matched = _match(tokens, rule)
        if matched:
            return Intent(action, matched)
    if any(word in tokens for word in EMERGENCY_WORDS):
        return Intent(None, "emergency", emergency=True)
    return Intent()
