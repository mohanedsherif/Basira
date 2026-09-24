"""
assistant/context.py — Gather what the LLM needs to answer "Basira, <question>".

Retrieval follows Omi's chat (backend/utils/llm/chat.py): find the date range
the question is about (retrieve_context_dates_by_question), fetch the matching
conversations, and add the user's facts. Omi asks an LLM for the date range;
on the Pi a few English/Arabic day words are matched instead, which avoids a
second slow LLM call.
"""

import re
from datetime import datetime, timedelta

from .memory import Memory, sample_rows

# Checked in order: "day before yesterday" contains "yesterday"
_DAY_WORDS = (
    (r"\bday before yesterday\b|(?:أول|اول) (?:امبارح|إمبارح|أمس)", 2),
    (r"\byesterday\b|امبارح|إمبارح|أمس|البارحة", 1),
    (r"\btoday\b|\bthis (?:morning|afternoon|evening)\b|\btonight\b|النهارده|انهارده|النهاردة|اليوم|الصبح", 0),
)


def day_window(question, now=None):
    """(start_ts, end_ts, label) of the day a question refers to, or None."""
    now = now or datetime.now()
    q = question.lower()
    for pattern, days_ago in _DAY_WORDS:
        if re.search(pattern, q):
            start = (now - timedelta(days=days_ago)).replace(hour=0, minute=0, second=0, microsecond=0)
            label = {0: "today", 1: "yesterday", 2: "the day before yesterday"}[days_ago]
            return start.timestamp(), (start + timedelta(days=1)).timestamp(), label
    return None


def build_ask_context(question, memory=None, store=None, now=None):
    """Dict of prompt sections: log, conversations, facts, period."""
    window = day_window(question, now)
    if memory is None:
        log = ""
    elif window:
        log = Memory.format(sample_rows(memory.between(window[0], window[1]), 60))
    else:
        log = Memory.format(memory.recent())

    conversations, facts = "", ""
    if store is not None:
        if window:
            rows = store.summaries(start=window[0], end=window[1], limit=10)
        else:
            # keyword matches first, then the latest ones for "what did she say?" questions
            rows = store.summaries(query=question, limit=5)
            seen = {r[0] for r in rows}
            rows += [r for r in store.summaries(limit=3) if r[0] not in seen]
        conversations = store.format_summaries(sorted(rows))
        facts = "\n".join(f"- {f}" for f in store.facts())
    return {
        "log": log or "(empty)",
        "conversations": conversations or "(none)",
        "facts": facts or "(none)",
        "period": f" {window[2]}" if window else "",
    }
