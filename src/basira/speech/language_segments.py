"""
speech/language_segments.py — split recognised text into Arabic and English spans for Piper.

Piper voices read one language: the English voice skips or garbles Arabic letters and the Arabic
voice does the same with Latin ones. A line such as "Exit مخرج" used to go to ONE voice
(audit GAP-OCR-01), so half of it was lost. Here every line is cut into spans by script and each
span is given to the voice of its own language, in the line's logical (reading) order.

Rules:
  * Strong characters decide a span's language: Arabic letters and Arabic-Indic digits (٠-٩,
    ۰-۹, which the English voice cannot read) are "ar"; Latin letters are "en".
  * Everything else (spaces, ASCII digits, punctuation, symbols) is neutral and is never dropped:
    - neutral text between two spans of the SAME language stays inside that span;
    - at the start of a line it joins the first span, at the end the last one;
    - between spans of DIFFERENT languages it is cut at its last space: what comes before (a
      number with its unit, closing punctuation) ends the previous span, what comes after (an
      opening bracket or quote, a "#") starts the next. "Room 12 غرفة" -> "Room 12" | "غرفة";
      "السعر 50 EGP" -> "السعر 50" | "EGP".
  * A line with no strong character at all ("12:30", "50%") is read in `fallback` language.
"""

from __future__ import annotations

import re

_AR_STRONG = re.compile(r"[ء-يٮ-ۓەۺ-ۿݐ-ݿࢠ-ࣿ"
                        r"ﭐ-﷿ﹰ-﻿٠-٩۰-۹]")
_AR_MARKS = re.compile(r"[ً-ٰٟۖ-ۭـ]")   # harakat, tatweel: join the letter
_EN_STRONG = re.compile(r"[A-Za-zÀ-ɏ]")
_SPEAKABLE = re.compile(r"[\w؀-ۿ]")


def _kind(ch):
    if _AR_STRONG.match(ch) or _AR_MARKS.match(ch):
        return "ar"
    if _EN_STRONG.match(ch):
        return "en"
    return None


def _runs(text):
    runs = []
    for ch in text:
        kind = _kind(ch)
        if runs and runs[-1][0] == kind:
            runs[-1][1] += ch
        else:
            runs.append([kind, ch])
    return runs


def segment_by_script(text, fallback="en"):
    """[(span_text, "ar" | "en")] in reading order. Concatenating the spans (with the spaces they
    were cut at) gives back the line: nothing is translated, reordered or dropped."""
    if not text or not text.strip():
        return []
    runs = _runs(text)
    strong = [i for i, (kind, _) in enumerate(runs) if kind]
    if not strong:
        return [(text.strip(), fallback)]

    spans = []                      # [language, text]
    pending = ""                    # neutral text before the first strong run
    for i, (kind, chunk) in enumerate(runs):
        if kind is None:
            continue
        # neutral text between the previous strong run and this one
        prev_neutral = runs[i - 1][1] if i > 0 and runs[i - 1][0] is None else ""
        if not spans:
            spans.append([kind, pending + prev_neutral + chunk])
            continue
        if spans[-1][0] == kind:
            spans[-1][1] += prev_neutral + chunk
            continue
        cut = max(prev_neutral.rfind(" "), prev_neutral.rfind("\t"))
        before, after = (prev_neutral[:cut + 1], prev_neutral[cut + 1:]) if cut >= 0 else ("", prev_neutral)
        spans[-1][1] += before
        spans.append([kind, after + chunk])
    if runs[-1][0] is None:
        spans[-1][1] += runs[-1][1]

    out = []
    for language, span in spans:
        span = span.strip()
        if not span:
            continue
        if out and (out[-1][1] == language or not _SPEAKABLE.search(span)):
            out[-1] = (f"{out[-1][0]} {span}", out[-1][1])      # punctuation alone is not a span
        else:
            out.append((span, language))
    return out


def cut_at_word(text, budget, allow_partial_word=False):
    """(kept, was_cut): at most `budget` characters, ending at a word boundary. With no boundary
    inside the budget nothing is kept (a word fragment such as "Li" is worse than stopping),
    unless `allow_partial_word` (the very first line: a single very long token, e.g. a URL)."""
    if len(text) <= budget:
        return text, False
    head = text[:budget]
    if budget < len(text) and not text[budget].isspace():
        space = head.rfind(" ")
        if space > 0:
            head = head[:space]
        elif not allow_partial_word:
            return "", True
    return head.rstrip(), True
