"""
assistant/commands.py — Map a spoken / typed utterance to an assistant command.

    route_command("read this")                  -> "read"
    match_named_command("remember this is Ali") -> ("remember", "Ali")

Anything that matches no pattern is a free question ("ask").
"""

import re

# Voice command patterns (matched on lower-case text). Anything else is a question.
# English patterns are whole-word so "bread" or "what did I read?" don't trigger a read.
COMMANDS = {
    "who_speaking": (r"\bwho(?:'s| is) (?:talking|speaking)\b", r"(مين (?:اللي )?بيتكلم)"),
    "identify": (r"\bwho('?s| is) (this|that|it|here|there|in front)\b",
                 r"(مين (ده|دي|دا|قدامي)|من هذا|من هذه)"),
    "describe": (r"^describe\b", r"\bwhat'?s in front\b", r"\bwhat is in front\b",
                 r"(وصف|اوصف|أوصف|[اإ]يه قدامي)"),
    "read":     (r"^read\b", r"\bread (this|that|it|the|what)\b", r"^(اقرأ|اقرا|إقرأ|إقرا)"),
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
    t = text.lower().strip().strip(".!?؟ ")
    for command, patterns in COMMANDS.items():
        if any(re.search(p, t) for p in patterns):
            return command
    return "ask"
