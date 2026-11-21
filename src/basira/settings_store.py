"""
settings_store.py — User settings changed at runtime (app, keyboard), kept across restarts.

Only three settings are stored: language, detection threshold and voice rate. Mute is never
stored: Basira always starts with its voice on. Every value is validated again when it is
read back, so a hand-edited or old file cannot restore an unsafe threshold.

The file lives in the runtime data directory (~/basira/data on the Pi, never replaced by a
deployment). Saved values override the profile and .env. Delete the file to go back to them.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .config import Config

LANGUAGES = ("both", "en", "ar")
# Runtime limits for the detection threshold. The default (config.py) is 0.40.
CONFIDENCE_MIN, CONFIDENCE_MAX = 0.30, 0.60
VOICE_RATE_RE = re.compile(r"[+-]\d{1,2}%")
STORED = ("language", "confidence", "voice_rate")


def clamp_confidence(value):
    return min(CONFIDENCE_MAX, max(CONFIDENCE_MIN, round(float(value), 2)))


def _validated(data):
    """The usable subset of a settings dict. Unknown keys and invalid values are dropped."""
    values = {}
    if not isinstance(data, dict):
        return values
    if data.get("language") in LANGUAGES:
        values["language"] = data["language"]
    confidence = data.get("confidence")
    if isinstance(confidence, (int, float)) and not isinstance(confidence, bool):
        values["confidence"] = clamp_confidence(confidence)
    rate = data.get("voice_rate")
    if isinstance(rate, str) and VOICE_RATE_RE.fullmatch(rate):
        values["voice_rate"] = rate
    return values


def restore(path=None):
    """Apply saved settings to Config. Returns what was applied ({} if nothing usable)."""
    path = Path(path or Config.SETTINGS_FILE)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        print(f"[Settings] Ignoring unreadable {path}: {e}")
        return {}
    values = _validated(data)
    if "language" in values:
        Config.LANGUAGE = values["language"]
    if "confidence" in values:
        Config.CONFIDENCE = values["confidence"]
    if "voice_rate" in values:
        Config.VOICE_RATE = values["voice_rate"]
    return values


def save(path=None):
    """Write the current settings atomically (mode 600). Returns False if it could not."""
    path = Path(path or Config.SETTINGS_FILE)
    payload = {"language": Config.LANGUAGE, "confidence": Config.CONFIDENCE,
               "voice_rate": Config.VOICE_RATE}
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
        os.replace(tmp, path)
        return True
    except OSError as e:
        print(f"[Settings] Could not save {path}: {e}")
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False
