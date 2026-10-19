"""
assistant/commands.py — Map a spoken / typed utterance to an assistant command.

    route_command("read this")                  -> "read"
    route_command("stop reading")               -> "read_stop"
    read_mode("read the sign")                  -> "sign"
    match_named_command("remember this is Ali") -> ("remember", "Ali")

Anything that matches no pattern is a free question ("ask").
"""

import re

from ..config import Config
from ..sos.triggers import normalize

_WAKE = re.compile(
    r"^(?:(?:hey|ok|okay|يا)\s*)?(?:%s)\b[\s,،.!?؟]*" % "|".join(map(re.escape, Config.WAKE_WORDS)))


def split_wake_word(text):
    """(woke, rest): whether the utterance starts with the wake word, and the text after it."""
    original = text.strip().strip(".!?؟ ")
    m = _WAKE.match(original.lower())
    if m is None:
        return False, original
    return True, original[m.end():].strip()   # original case, so saved names stay "Ahmed"

# Text reading (OCR) and its playback controls. Matched on normalize()d text
# (no punctuation, أ/إ/آ → ا, ة → ه, ى → ي), so Whisper's spelling variants match.
# Controls come before "read" because "read again" / "read slowly" start with "read".
# A bare "stop" / "وقف" is a reading control only as the whole utterance.
READING_COMMANDS = {
    "read_stop":   (r"^(?:stop|cancel|quiet|enough|shh+)(?: (?:reading|it|that))?(?: please)?$",
                    r"\bstop reading\b",
                    r"^(?:وقف|اقف|بطل|اسكت|اسكتي|كفايه|خلاص|بس)(?: (?:ال)?(?:قرايه|قراءه|قرايا|كلام))?$",
                    r"^(?:وقف|وقفي|بطل|بطلي) (?:ال)?(?:قرايه|قراءه|قرايا)"),
    "read_pause":  (r"^pause(?: reading| it)?(?: please)?$", r"\bpause reading\b",
                    r"^(?:استني|استنا|استنى|وقف مؤقت|وقفه)$"),
    "read_resume": (r"^(?:continue|resume|keep going|go on|carry on)(?: reading)?(?: please)?$",
                    r"\b(?:continue|resume|keep) reading\b",
                    r"^(?:كمل|كملي|كمّل|استمر|استمري)(?: (?:ال)?(?:قرايه|قراءه|قرايا|كلام|قراءه))?$"),
    "read_again":  (r"\bread (?:it |that |this )?again\b", r"^(?:repeat|again)(?: (?:it|that))?(?: please)?$",
                    r"^say (?:it|that) again\b",
                    r"^(?:عيد|عيدي|اعيد|اعد|كرر|كرري)(?: (?:ال)?(?:كلام|قرايه|قراءه|نص|تاني))*$"),
    "read_slow":   (r"\bread (?:it |that |this )?(?:more )?slow(?:ly|er)?\b",
                    r"^(?:slower|slow down|more slowly)(?: please)?$",
                    r"^(?:اقرا|اقري|اقرئي|اقراي)(?: .*)? (?:ببطء|ببطئ|براحه|بالراحه|على مهلك)$",
                    r"^(?:براحه|بالراحه|ابطا|ابطئ|على مهلك|بشويش)$"),
    "read_next":   (r"\b(?:read )?(?:the )?next (?:paragraph|part|section)\b", r"^(?:next|skip)(?: please)?$",
                    r"(?:الفقره|الجزء|الحته) (?:اللي بعدها|التاليه|الجايه|اللي بعده)",
                    r"^(?:اللي بعده|اللي بعدها|التالي|بعده)$"),
    "save_text":   (r"^(?:save|remember|keep) (?:this|that|the) text\b",
                    r"^(?:احفظ|سجل) (?:ال)?(?:كلام|نص)(?: (?:ده|دا|دي|هذا))?$"),
    "read":        (r"^read\b", r"\bread (?:this|that|it|the|what|text)\b",
                    r"\bwhat does (?:this|that|it) say\b", r"\bwhat(?: s|s| is) written\b",
                    r"^(?:اقرا|اقري|اقرئي|اقراي|اقرالي|اقريلي|اقرئيلي)\b",
                    r"(?:مكتوب ايه|ايه المكتوب|ايه اللي مكتوب)"),
}
READING_CONTROLS = {"read_stop", "read_pause", "read_resume", "read_again", "read_slow", "read_next",
                    "save_text"}

_MODE_SIGN = re.compile(r"\b(?:sign|signboard|signs|plate|board)\b|(?:لافته|يافطه|اليافطه|اللافته|اشاره)")
_MODE_DOC  = re.compile(r"\b(?:page|document|paper|letter|receipt|menu|form|book)\b|"
                        r"(?:صفحه|ورقه|جواب|مستند|فاتوره|منيو|كتاب)")


def read_mode(text):
    """Reading mode asked for: "sign" | "document" | "text" (default)."""
    t = normalize(text)
    if _MODE_SIGN.search(t):
        return "sign"
    if _MODE_DOC.search(t):
        return "document"
    return "text"


def route_reading(text):
    t = normalize(text)
    for command, patterns in READING_COMMANDS.items():
        if any(re.search(p, t) for p in patterns):
            return command
    return None


# Voice command patterns (matched on lower-case text). Anything else is a question.
# English patterns are whole-word so "bread" or "what did I read?" don't trigger a read.
COMMANDS = {
    "mute": (r"^(?:mute|sound off|be quiet)$", r"^(?:اسكت|اقفل الصوت|الصوت اقفل)$"),
    "unmute": (r"^(?:unmute|sound on)$", r"^(?:شغل الصوت|افتح الصوت)$"),
    "volume_up": (r"^(?:volume up|louder|speak louder)$", r"^(?:علي الصوت|ارفع الصوت)$"),
    "volume_down": (r"^(?:volume down|quieter|speak quieter)$", r"^(?:وطي الصوت|اخفض الصوت)$"),
    "language_en": (r"^(?:speak|language) english$", r"^(?:اتكلم|اللغه) انجليزي$"),
    "language_ar": (r"^(?:speak|language) arabic$", r"^(?:اتكلم|اللغه) عربي$"),
    "language_both": (r"^(?:speak|language) both$", r"^(?:اتكلم|اللغه) الاتنين$"),
    "battery": (r"\b(?:battery|charge) (?:level|status)\b", r"(?:البطاريه|الشحن) (?:كام|قد ايه)"),
    "who_speaking": (r"\bwho(?:'s| is) (?:talking|speaking)\b", r"(مين (?:اللي )?بيتكلم)"),
    "identify": (r"\bwho('?s| is) (this|that|it|here|there|in front)\b",
                 r"(مين (ده|دي|دا|قدامي)|من هذا|من هذه)"),
    "describe": (r"^describe\b", r"\bwhat'?s in front\b", r"\bwhat is in front\b",
                 r"(وصف|اوصف|أوصف|[اإ]يه قدامي)"),
    "recap":    (r"\brecap\b", r"\bsummari[sz]e my day\b", r"^(ملخص|لخص)"),
    "tasks":    (r"\bwhat (?:do|should) i (?:need|have) to do\b", r"\bmy (?:tasks|to-?dos?|action items)\b",
                 r"(مهامي|ورايا ايه|ورايا إيه)"),
    "learn_voice":   (r"\b(?:learn|remember|save) my voice\b", r"^(?:احفظ|اتعلم|افتكر) صوتي"),
    "translate_off": (r"\bstop translat", r"\btranslation off\b", r"(?:وقف|اقفل|بطل) (?:ال)?ترجم"),
    "translate_on":  (r"^(?:start\s+)?translat(?:e|ing|ion)\b", r"^(?:ترجم|ابدأ الترجمة|شغل الترجمة)"),
}


# Commands that carry a name (or a task). Checked before COMMANDS, in this order.
# Voice commands only run most of these after the wake word (voice_command.WAKE_WORD_ONLY),
# so a conversation can't save or delete a face, a voice or a task.
_DEMONSTRATIVE_AR = r"(?:ده|دي|دا|هذا|هذه|الشخص ده|اللي قدامي)"
NAMED_COMMANDS = {
    "name_voice": (
        r"^(?:please\s+)?(?:remember|save)\s+(?:that\s+)?(?:this|that|the)\s+voice\s+(?:is|as)\s+(?P<name>.+)$",
        r"^(?:احفظ|إحفظ|افتكر)\s+(?:الصوت ده|الصوت دا|صوت ده)\s+(?:اسمه\s+|اسمها\s+)?(?P<name>.+)$",
    ),
    "forget_voice": (
        r"^(?:please\s+)?(?:forget|delete)\s+(?P<name>.+?)'?s voice$",
        r"^(?:انسى|انسي|امسح)\s+صوت\s+(?P<name>.+)$",
    ),
    "done_task": (
        r"^(?:i(?:'ve| have)?\s+)?(?:done|finished|completed)\s+(?:with\s+)?(?:the\s+)?(?:task\s+)?(?P<task>.+)$",
        r"^خلصت\s+(?P<task>.+)$",
    ),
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
# (max characters, max words) of the captured argument
_LIMITS = {"name": (40, 4), "task": (80, 12)}


def match_named_command(text):
    """(command, argument or None) for NAMED_COMMANDS, or (None, None).

    The argument is a person's name, or the task description for "done_task".
    """
    t = text.lower().strip().strip(".!?؟ ")
    for command, patterns in NAMED_COMMANDS.items():
        for p in patterns:
            m = re.search(p, t)
            if not m:
                continue
            groups = m.groupdict()
            if not groups:
                return command, None
            key, value = next(iter(groups.items()))
            value = _NAME_STOP.sub("", value).strip()
            max_chars, max_words = _LIMITS[key]
            if 0 < len(value) <= max_chars and len(value.split()) <= max_words:
                # keep the original capitalisation of the name
                i = text.lower().find(value)
                return command, (text[i:i + len(value)] if i >= 0 else value).strip()
    return None, None


match_face_command = match_named_command   # older name, kept for existing callers


def route_command(text):
    """Map a transcribed utterance to a command name, or 'ask' for a free question."""
    named, _arg = match_named_command(text)
    if named:
        return named
    reading = route_reading(text)
    if reading:
        return reading
    t = text.lower().strip().strip(".!?؟ ")
    for command, patterns in COMMANDS.items():
        if any(re.search(p, t) for p in patterns):
            return command
    return "ask"
