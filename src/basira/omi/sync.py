"""
omi/sync.py — Optional: push Basira's local memory log to the wearer's Omi account.

Basira stays local-first; this only runs with Config.OMI_SYNC_ENABLED and the
env vars OMI_APP_ID / OMI_APP_SECRET / OMI_UID (an Omi app with the "external
integration" capability, installed by the wearer). Only text leaves the device,
never images or audio.

Each batch of new memories is sent as one Omi conversation via the Import API
(POST /v2/integrations/{app_id}/user/conversations, see Omi
backend/routers/integration.py). Omi then summarises it and extracts memories,
so the wearer (or a caregiver) sees their day in the Omi app.
"""

import os
import threading
from datetime import datetime, timezone

import requests

from ..assistant.memory import Memory
from ..config import Config

MIN_BATCH = 3   # don't create a conversation for one stray scene note


class OmiSync:
    def __init__(self, memory, session=None):
        self.memory  = memory
        self.app_id  = os.environ.get("OMI_APP_ID", "")
        self.secret  = os.environ.get("OMI_APP_SECRET", "")
        self.uid     = os.environ.get("OMI_UID", "")
        self.http    = session or requests.Session()
        self._stop   = threading.Event()
        self._backoff = Config.OMI_SYNC_INTERVAL

    @staticmethod
    def missing_requirements():
        return [v for v in ("OMI_APP_ID", "OMI_APP_SECRET", "OMI_UID") if not os.environ.get(v)]

    def start(self):
        threading.Thread(target=self._run, daemon=True, name="omi-sync").start()
        print(f"[OmiSync] Started — every {Config.OMI_SYNC_INTERVAL}s")

    def stop(self):
        self._stop.set()

    def _run(self):
        while not self._stop.wait(self._backoff):
            try:
                self.sync_once()
                self._backoff = Config.OMI_SYNC_INTERVAL
            except requests.RequestException as e:
                self._backoff = min(self._backoff * 2, 3600)
                print(f"[OmiSync] Failed ({e}) — retry in {self._backoff}s")

    def sync_once(self, force=False):
        """Push unsynced rows as one conversation. Returns the number of rows sent."""
        rows = self.memory.unsynced(Config.OMI_SYNC_KINDS)
        if not rows or (len(rows) < MIN_BATCH and not force):
            return 0
        text = Memory.format([r[1:] for r in rows])
        body = {
            "text":             "Basira smart glasses log (what the wearer saw, read and asked):\n" + text,
            "text_source":      "other_text",
            "text_source_spec": "basira",
            "started_at":       _iso(rows[0][1]),
            "finished_at":      _iso(rows[-1][1]),
            "language":         "en",
        }
        r = self.http.post(
            f"{Config.OMI_API_URL}/v2/integrations/{self.app_id}/user/conversations",
            params={"uid": self.uid}, json=body,
            headers={"Authorization": f"Bearer {self.secret}"}, timeout=20)
        r.raise_for_status()
        self.memory.mark_synced([r_[0] for r_ in rows])
        print(f"[OmiSync] Sent {len(rows)} memories to Omi")
        return len(rows)


def _iso(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
