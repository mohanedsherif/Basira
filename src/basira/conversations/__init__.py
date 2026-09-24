"""
Conversations around the wearer, adapted from Omi (see THIRD_PARTY_NOTICES.md).

  recorder     speech → conversations → title, overview, action items, facts
  store        SQLite store for conversations, action items and facts
  translation  live translation of speech in other languages
  prompts      the LLM prompts, condensed from Omi's for a small local model
"""

from .recorder import ConversationRecorder
from .store import ConversationStore
from .translation import LiveTranslator

__all__ = ["ConversationRecorder", "ConversationStore", "LiveTranslator"]
