"""utils/threads.py — Best-effort thread priorities (Linux applies nice per thread)."""

import os
import sys
import threading


def lower_thread_priority(nice=10, thread_id=None):
    """Make the calling thread (or `thread_id`) yield the CPU to detection and speech. A thread id
    is a valid PRIO_PROCESS target on Linux. Use it only from threads that do background work:
    an unprivileged thread cannot raise its priority again. Returns True when it was applied."""
    if not sys.platform.startswith("linux"):
        return False
    try:
        target = threading.get_native_id() if thread_id is None else thread_id
        os.setpriority(os.PRIO_PROCESS, target, nice)
        return True
    except (AttributeError, OSError):
        return False
