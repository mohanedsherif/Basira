"""
vision/text_layout.py — Natural reading order for OCR output (Arabic RTL, English LTR, mixed).

OCR engines report words with boxes. Tesseract's TSV lists the words of a line
left to right on the page (its LTR iterator), so an Arabic line comes out
backwards if joined as is. Reversing the *string* would also reverse each
word's letters and any English or numbers inside it, so instead this module
reorders whole *words*, the way the Unicode bidi algorithm places runs:

    RTL line (Arabic first):  reverse the word order, then put each run of
                              left-to-right words (English, numbers) back in
                              its own order        "السعر 20 جنيه" / "اتصل 010 1234 5678"
    LTR line (English first): keep the order, but reverse each run of
                              Arabic words         "Pharmacy صيدلية النور"

The letters inside a word are never touched: engines return each word in
logical order already.

Paragraphs are ordered with a recursive XY-cut: side-by-side columns first
(right column first on an Arabic page), otherwise top to bottom.
"""

import re
from dataclasses import dataclass, field

_ARABIC = re.compile(r"[؀-ٟٮ-ۓە-ۿݐ-ݿࢠ-ࣿﭐ-﷿ﹰ-﻿]")
_LATIN  = re.compile(r"[A-Za-zÀ-ɏ]")
_DIGIT  = re.compile(r"[0-9٠-٩۰-۹]")
_OTHER_LETTER = re.compile(r"[^\W\d_]")   # any letter at all

RTL, LTR = "rtl", "ltr"


def script_of(text):
    """'arabic' | 'latin' | 'mixed' | 'number' | 'other' | 'none' for a piece of text."""
    ar, la = len(_ARABIC.findall(text)), len(_LATIN.findall(text))
    if ar and la:
        return "mixed"
    if ar:
        return "arabic"
    if la:
        return "latin"
    letters = len(_OTHER_LETTER.findall(text))
    if letters:
        return "other"           # Cyrillic, CJK, ...: not a supported script
    return "number" if _DIGIT.search(text) else "none"


def letter_counts(text):
    return len(_ARABIC.findall(text)), len(_LATIN.findall(text))


def _word_class(text):
    """Bidi class of one word: R (Arabic), L (Latin / other letters), EN (number), N (punctuation)."""
    ar, la = letter_counts(text)
    if ar or la:
        return "R" if ar >= la else "L"
    if _OTHER_LETTER.search(text):
        return "L"
    return "EN" if _DIGIT.search(text) else "N"


@dataclass
class Word:
    text: str
    bbox: tuple                    # (x, y, w, h) in the processed image
    confidence: float | None       # engine's own value (Tesseract: 0-100); None if it gives none
    block: int = 0
    paragraph: int = 0
    line: int = 0


@dataclass
class Line:
    words: list
    direction: str
    text: str = ""
    bbox: tuple = (0, 0, 0, 0)
    confidence: float | None = None
    script: str = "none"


@dataclass
class Paragraph:
    lines: list
    direction: str
    text: str = ""
    bbox: tuple = (0, 0, 0, 0)
    confidence: float | None = None
    script: str = "none"
    words: list = field(default_factory=list)


def union_bbox(boxes):
    boxes = [b for b in boxes if b]
    if not boxes:
        return (0, 0, 0, 0)
    x0 = min(b[0] for b in boxes); y0 = min(b[1] for b in boxes)
    x1 = max(b[0] + b[2] for b in boxes); y1 = max(b[1] + b[3] for b in boxes)
    return (x0, y0, x1 - x0, y1 - y0)


def mean_confidence(words):
    """Mean of the engine's word confidences, or None when the engine gave none."""
    values = [w.confidence for w in words if w.confidence is not None]
    return round(sum(values) / len(values), 1) if values else None


def direction_of(text, default=LTR):
    ar, la = letter_counts(text)
    if ar == la:
        return default
    return RTL if ar > la else LTR


def logical_word_order(words, direction):
    """Words of one line (any order) → logical reading order for `direction`."""
    visual = sorted(words, key=lambda w: w.bbox[0] + w.bbox[2] / 2)   # left to right on the page
    classes = [_word_class(w.text) for w in visual]
    # Numbers join the left-to-right runs (bidi W7 for LTR, and digits always read LTR)
    classes = ["L" if c == "EN" else c for c in classes]
    embed = "R" if direction == RTL else "L"
    # Neutrals (punctuation) take their neighbours' direction if both agree, else the line's
    for i, c in enumerate(classes):
        if c != "N":
            continue
        left = next((classes[j] for j in range(i - 1, -1, -1) if classes[j] != "N"), embed)
        right = next((classes[j] for j in range(i + 1, len(classes)) if classes[j] != "N"), embed)
        classes[i] = left if left == right else embed

    order = list(range(len(visual)))
    if direction == RTL:
        order.reverse()
    flip = "L" if direction == RTL else "R"    # runs written against the line direction
    out, i = [], 0
    while i < len(order):
        if classes[order[i]] != flip:
            out.append(order[i]); i += 1
            continue
        j = i
        while j < len(order) and classes[order[j]] == flip:
            j += 1
        out.extend(reversed(order[i:j]))
        i = j
    return [visual[k] for k in out]


def _join_lines(lines):
    """Paragraph text: lines joined by spaces; an English word hyphenated across lines is rejoined."""
    text = ""
    for line in lines:
        t = line.text
        if text.endswith("-") and re.match(r"[a-z]", t) and re.search(r"[A-Za-z]-$", text):
            text = text[:-1] + t                # "infor-" + "mation": pronounceable as one word
        else:
            text = f"{text} {t}" if text else t
    return text


def build_paragraphs(words, page_direction=None):
    """Group engine words (with block / paragraph / line ids) into ordered Paragraphs."""
    words = [w for w in words if w.text.strip()]
    if not words:
        return []
    if page_direction is None:
        page_direction = direction_of(" ".join(w.text for w in words))

    groups = {}
    for w in words:
        groups.setdefault((w.block, w.paragraph), {}).setdefault(w.line, []).append(w)

    paragraphs = []
    for _key, line_map in groups.items():
        lines = []
        for _ln, line_words in line_map.items():
            raw = " ".join(w.text for w in line_words)
            direction = direction_of(raw, page_direction)
            ordered = logical_word_order(line_words, direction)
            lines.append(Line(words=ordered, direction=direction,
                              text=" ".join(w.text for w in ordered),
                              bbox=union_bbox([w.bbox for w in ordered]),
                              confidence=mean_confidence(ordered),
                              script=script_of(raw)))
        lines.sort(key=lambda ln: ln.bbox[1])
        all_words = [w for ln in lines for w in ln.words]
        text = _join_lines(lines)
        paragraphs.append(Paragraph(lines=lines, direction=direction_of(text, page_direction), text=text,
                                    bbox=union_bbox([ln.bbox for ln in lines]),
                                    confidence=mean_confidence(all_words), script=script_of(text),
                                    words=all_words))
    return order_regions(paragraphs, page_direction)


# ── Region order: recursive XY-cut ────────────────────

def _groups_along(items, axis, min_gap):
    """Split items into groups separated by an empty gap along axis 0 (x) or 1 (y)."""
    spans = sorted(items, key=lambda it: it.bbox[axis])
    groups, current, end = [], [], None
    for it in spans:
        start, stop = it.bbox[axis], it.bbox[axis] + it.bbox[axis + 2]
        if current and start > end + min_gap:
            groups.append(current); current = []
        current.append(it)
        end = stop if end is None or not current[:-1] else max(end, stop)
    if current:
        groups.append(current)
    return groups


def _side_by_side(groups):
    """True if the column groups share most of their height (real columns, not a staircase)."""
    boxes = [union_bbox([it.bbox for it in g]) for g in groups]
    for a, b in zip(boxes, boxes[1:]):
        overlap = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
        if overlap < 0.5 * min(a[3], b[3]):
            return False
    return True


def order_regions(items, direction=LTR, depth=0):
    """Order items with a .bbox for reading: columns by direction, then top to bottom."""
    if len(items) <= 1 or depth > 12:
        return list(items)
    page = union_bbox([it.bbox for it in items])
    min_gap_x = max(4, 0.015 * page[2])
    min_gap_y = 2
    cols = _groups_along(items, 0, min_gap_x)
    rows = _groups_along(items, 1, min_gap_y)
    if len(cols) > 1 and (len(rows) == 1 or _side_by_side(cols)):
        cols.sort(key=lambda g: min(it.bbox[0] for it in g), reverse=(direction == RTL))
        return [it for g in cols for it in order_regions(g, direction, depth + 1)]
    if len(rows) > 1:
        rows.sort(key=lambda g: min(it.bbox[1] for it in g))
        return [it for g in rows for it in order_regions(g, direction, depth + 1)]
    if len(cols) > 1:
        cols.sort(key=lambda g: min(it.bbox[0] for it in g), reverse=(direction == RTL))
        return [it for g in cols for it in order_regions(g, direction, depth + 1)]
    sign = -1 if direction == RTL else 1
    return sorted(items, key=lambda it: (it.bbox[1], sign * it.bbox[0]))
