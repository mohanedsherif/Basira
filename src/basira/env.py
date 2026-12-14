"""
Loads the deployment profile and the local .env file into os.environ.

Precedence, highest first:
    real environment  >  .env  >  config/profiles/<profile>.env  >  defaults in config.py

Profiles (BASIRA_PROFILE):
    dev         Mode A: Windows/Linux development, webcam or ESP32 stream, optional CUDA
    simulation  Mode B: recorded images/video, no hardware, no real alerts
    pi          Mode C: Raspberry Pi production, CSI camera, headless, NCNN, offline TTS
    basira-core Raspberry Pi, essential features only (extends pi)
    basira-full Raspberry Pi, core plus OCR and faces (extends pi)

A profile file may name a base profile with BASIRA_PROFILE_EXTENDS=<name>; the base is loaded
first and the profile's own values win.
"""

import os
from pathlib import Path

PROFILES = ("dev", "simulation", "pi", "basira-core", "basira-full")
EXTENDS_KEY = "BASIRA_PROFILE_EXTENDS"


def profile_path(project_root, profile):
    return Path(project_root) / "config" / "profiles" / f"{profile}.env"


def profile_values(project_root, profile, _chain=()):
    """Values of a profile file merged over its base profiles. Unknown profiles give {}."""
    values = parse_env_file(profile_path(project_root, profile))
    base = values.pop(EXTENDS_KEY, "").strip().lower()
    if base:
        if base in _chain or base == profile:
            raise ValueError(f"profile inheritance loop: {' -> '.join((*_chain, profile, base))}")
        values = {**profile_values(project_root, base, (*_chain, profile)), **values}
    return values


def parse_env_file(path):
    """KEY=VALUE lines; '#' comments, optional 'export ' prefix and quotes. Never evaluates anything."""
    values = {}
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return values
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip().removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            values[key] = value
    return values


def _running_on_pi():
    try:
        return "raspberry pi" in Path("/proc/device-tree/model").read_text(errors="ignore").lower()
    except OSError:
        return False


def load_environment(project_root):
    """Fill os.environ without overriding it. Returns the active profile name."""
    root = Path(project_root)
    env_file = os.environ.get("BASIRA_ENV_FILE", str(root / ".env"))
    dotenv = {} if env_file.lower() == "none" else parse_env_file(env_file)

    profile = os.environ.get("BASIRA_PROFILE") or dotenv.get("BASIRA_PROFILE")
    if not profile:
        profile = "pi" if _running_on_pi() else "dev"
    profile = profile.strip().lower()

    merged = {**profile_values(root, profile), **dotenv}
    for key, value in merged.items():
        os.environ.setdefault(key, value)
    os.environ["BASIRA_PROFILE"] = profile
    return profile
