"""
Hands-free voice commands for Basira.

VAD and the Deepgram option are adapted from Omi by Based Hardware (MIT) — see
the header of each file and THIRD_PARTY_NOTICES.md for exactly what was reused.
"""

from .module import VoiceCommandModule, parse_utterance

__all__ = ["VoiceCommandModule", "parse_utterance"]
