"""
AI assistant inspired by Omi / omiGlass: describe, read, identify, ask, recap.

  assistant  Assistant — the worker that runs every request off the video thread
  commands   utterance → command routing (English + Arabic)
  llm        local vision LLM client (Ollama)
  prompts    the prompts sent to the LLM
  memory     SQLite log of what the glasses saw, heard and answered
"""

from .assistant import Assistant
from .commands import match_face_command, route_command
from .memory import Memory

__all__ = ["Assistant", "Memory", "match_face_command", "route_command"]
