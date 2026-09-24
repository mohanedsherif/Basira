"""
speech/speakers.py — Who is talking: voiceprints for the wearer and people they know.

    "Basira, learn my voice"                  → enrol the wearer (say it 2-3 times)
    "Basira, remember this voice is Ahmed"    → enrol whoever spoke just before
    "Basira, who is talking?"                 → name the last speaker

Voiceprints come from the WeSpeaker ResNet34-LM model, the one Omi's diarizer
uses (backend/diarizer/embedding.py, via pyannote). Here it runs as ONNX through
sherpa-onnx, so the Pi needs no PyTorch:  pip install sherpa-onnx
Model: python scripts/download_models.py

select_speaker_match() is ADAPTED from Omi by Based Hardware (MIT) —
backend/utils/stt/speaker_match.py: same accept rule (nearest voiceprint below a
cosine-distance threshold AND clearly nearer than the runner-up) and the same
measured operating point. Storage and enrolment are original.

Voiceprints are stored locally in SQLite (Config.SPEAKERS_DB_PATH) and never
leave the device.
"""

import os
import sqlite3
import threading
import time
from collections import namedtuple

import numpy as np

from ..config import Config

WEARER = "__wearer__"   # stored name of the wearer's own voiceprint

SpeakerMatch = namedtuple("SpeakerMatch", "name distance")   # name None = unknown


def select_speaker_match(distances, threshold=None, margin=None):
    """Name of the enrolled speaker a clip belongs to, or None.

    `distances` maps name -> cosine distance. Accepts the nearest candidate when
    it is strictly below `threshold` and the runner-up is at least `margin`
    farther away. NaN distances (zero-norm embeddings) never match.
    """
    threshold = Config.SPEAKER_MATCH_THRESHOLD if threshold is None else threshold
    margin = Config.SPEAKER_MATCH_MARGIN if margin is None else margin
    best_name, best, runner_up = None, float("inf"), float("inf")
    for name, distance in distances.items():
        if distance != distance:   # NaN
            continue
        if distance < best:
            best_name, runner_up, best = name, best, distance
        elif distance < runner_up:
            runner_up = distance
    accepted = best_name is not None and best < threshold and (runner_up - best) >= margin
    return SpeakerMatch(best_name if accepted else None, best)


def _normalize(v):
    v = np.asarray(v, dtype=np.float32).reshape(-1)
    n = float(np.linalg.norm(v))
    return v / n if n > 0 else v


class SpeakerEngine:
    def __init__(self, model_path=None, db_path=None, embedder=None):
        self._lock = threading.Lock()
        self._embedder = embedder or _SherpaEmbedder(model_path or Config.SPEAKER_MODEL_PATH)
        self.db_path = db_path or Config.SPEAKERS_DB_PATH
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._db = sqlite3.connect(self.db_path, check_same_thread=False)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS voices ("
            " name    TEXT PRIMARY KEY,"
            " emb     BLOB NOT NULL,"
            " samples INTEGER NOT NULL,"
            " updated REAL NOT NULL)"
        )
        self._db.commit()
        self._voices = {}
        self._load()

    @staticmethod
    def available():
        import importlib.util
        return (importlib.util.find_spec("sherpa_onnx") is not None
                and os.path.exists(Config.SPEAKER_MODEL_PATH))

    # ── Voiceprints ───────────────────────────────────

    def embed(self, audio, sample_rate=16000):
        """Voiceprint of a float32 mono clip, or None if it is too short."""
        if len(audio) < Config.SPEAKER_MIN_SECONDS * sample_rate:
            return None
        return _normalize(self._embedder(audio, sample_rate))

    def identify(self, emb):
        """SpeakerMatch for a voiceprint; the wearer is returned as WEARER."""
        if emb is None:
            return SpeakerMatch(None, float("inf"))
        with self._lock:
            distances = {name: 1.0 - float(v @ emb) for name, v in self._voices.items()}
        return select_speaker_match(distances)

    def enroll(self, name, emb):
        """Add a clip to `name`'s voiceprint (running mean, renormalised as in Omi)."""
        if emb is None:
            return False
        with self._lock:
            row = self._db.execute("SELECT emb, samples FROM voices WHERE name = ?", (name,)).fetchone()
            if row:
                old, n = np.frombuffer(row[0], dtype=np.float32), row[1]
                emb, n = _normalize(old * n + emb), n + 1
            else:
                n = 1
            self._db.execute(
                "INSERT OR REPLACE INTO voices (name, emb, samples, updated) VALUES (?, ?, ?, ?)",
                (name, emb.astype(np.float32).tobytes(), n, time.time()))
            self._db.commit()
            self._voices[name] = emb
        return True

    def forget(self, name):
        with self._lock:
            keys = [k for k in self._voices if k.lower() == name.lower()]
            for k in keys:
                self._db.execute("DELETE FROM voices WHERE name = ?", (k,))
                del self._voices[k]
            self._db.commit()
        return bool(keys)

    def names(self):
        with self._lock:
            return sorted(k for k in self._voices if k != WEARER)

    def knows_wearer(self):
        with self._lock:
            return WEARER in self._voices

    def close(self):
        with self._lock:
            self._db.close()

    def _load(self):
        for name, blob, _n, _t in self._db.execute("SELECT name, emb, samples, updated FROM voices"):
            self._voices[name] = np.frombuffer(blob, dtype=np.float32).copy()


class _SherpaEmbedder:
    def __init__(self, model_path):
        import sherpa_onnx
        config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=model_path, num_threads=2, provider="cpu")
        self._extractor = sherpa_onnx.SpeakerEmbeddingExtractor(config)
        self._lock = threading.Lock()

    def __call__(self, audio, sample_rate):
        with self._lock:
            stream = self._extractor.create_stream()
            stream.accept_waveform(sample_rate=sample_rate, waveform=np.asarray(audio, dtype=np.float32))
            stream.input_finished()
            return np.array(self._extractor.compute(stream), dtype=np.float32)
