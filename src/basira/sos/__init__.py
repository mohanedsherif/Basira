"""
SOS: ask a caregiver for help through a Telegram bot.

  service   SosService — the single entry point for every trigger (cooldown, lifecycle)
  store     SQLite event history, persistent cooldown, idempotency keys
  telegram  Telegram Bot API delivery (sendPhoto / sendMessage) with honest outcomes
  capture   a current photo from the shared frame source
  triggers  "Basira, help" / "يا بصيرة، إلحقني" matching and the long-press detector
  messages  spoken phrases and caregiver messages (English + Arabic)

python -m basira.sos  — check the setup, show history, or send a labelled test message.
SOS needs internet access to Telegram. It does not contact emergency services.
"""

from .service import SOURCES, SosResult, SosService
from .triggers import LongPressDetector, match_sos_phrase

__all__ = ["SOURCES", "LongPressDetector", "SosResult", "SosService", "make_sos_service", "match_sos_phrase"]


def make_sos_service(frame_source=None, voice=None):
    """The app's SosService built from Config and the environment (never raises for bad setup)."""
    from .capture import FramePhotoCapture
    capture = FramePhotoCapture(frame_source) if frame_source is not None else None
    return SosService(capture=capture, voice=voice)
