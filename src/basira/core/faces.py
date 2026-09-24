"""
core/faces.py — Offline face recognition: "who is this" can name people.

Uses OpenCV's built-in models (no extra pip package; runs well on the Pi 5):
  YuNet  face_detection_yunet_2023mar.onnx    — face detection + landmarks
  SFace  face_recognition_sface_2021dec.onnx  — 128-d face embeddings
from https://github.com/opencv/opencv_zoo (Apache-2.0 / MIT).

Embeddings are stored locally in SQLite (Config.FACES_DB_PATH) and never
leave the device. Enrolment: say "Basira, remember this is Ahmed", or
    python -m basira.faces add Ahmed photo.jpg
"""

import os
import sqlite3
import threading
import time
from collections import namedtuple

import cv2
import numpy as np

from ..config import Config

Face  = namedtuple("Face", "box row")                            # box = (x, y, w, h)
Match = namedtuple("Match", "name score box dir_en dir_ar")      # name None = unknown

ENROLL_OK, NO_FACE, TOO_SMALL, MANY_FACES = "ok", "no_face", "too_small", "many"


def direction(x_center, frame_w):
    """Same thirds as the object detector."""
    third = frame_w / 3
    if x_center < third:
        return "on your left", "على يسارك"
    if x_center > 2 * third:
        return "on your right", "على يمينك"
    return "ahead", "قدامك"


class FaceEngine:
    def __init__(self, detect_model=None, recog_model=None, db_path=None):
        self._lock = threading.Lock()
        self._det = cv2.FaceDetectorYN.create(
            detect_model or Config.FACE_DETECT_MODEL, "", (320, 320), 0.8, 0.3, 50)
        self._rec = cv2.FaceRecognizerSF.create(recog_model or Config.FACE_RECOG_MODEL, "")
        path = db_path or Config.FACES_DB_PATH
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS faces ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " name TEXT NOT NULL, embedding BLOB NOT NULL, ts REAL NOT NULL)")
        # Small aligned face photo per sample, shown in the mobile app
        cols = {row[1] for row in self._db.execute("PRAGMA table_info(faces)")}
        if "thumb" not in cols:
            self._db.execute("ALTER TABLE faces ADD COLUMN thumb BLOB")
        self._db.commit()
        self._load()

    @staticmethod
    def available():
        return (hasattr(cv2, "FaceDetectorYN") and hasattr(cv2, "FaceRecognizerSF")
                and os.path.exists(Config.FACE_DETECT_MODEL)
                and os.path.exists(Config.FACE_RECOG_MODEL))

    # ── Known faces ──

    def _load(self):
        rows = self._db.execute("SELECT name, embedding FROM faces").fetchall()
        self._names = [r[0] for r in rows]
        self._embs  = (np.stack([np.frombuffer(r[1], np.float32) for r in rows])
                       if rows else np.zeros((0, 128), np.float32))

    def names(self):
        with self._lock:
            return sorted(set(self._names), key=str.lower)

    def people(self):
        """[(name, samples, last_added_ts)] sorted by name."""
        with self._lock:
            rows = self._db.execute(
                "SELECT name, COUNT(*), MAX(ts) FROM faces GROUP BY lower(name)").fetchall()
        return sorted(rows, key=lambda r: r[0].lower())

    def thumbnail(self, name):
        """JPEG bytes of the newest face photo of `name`, or None."""
        with self._lock:
            row = self._db.execute(
                "SELECT thumb FROM faces WHERE lower(name) = lower(?) AND thumb IS NOT NULL "
                "ORDER BY ts DESC LIMIT 1", (name.strip(),)).fetchone()
        return bytes(row[0]) if row else None

    def forget(self, name):
        """Delete every sample for `name` (case-insensitive). Returns rows removed."""
        with self._lock:
            n = self._db.execute("DELETE FROM faces WHERE lower(name) = lower(?)",
                                 (name.strip(),)).rowcount
            self._db.commit()
            self._load()
        return n

    def close(self):
        with self._lock:
            self._db.close()

    # ── Detection / embedding ──

    def detect(self, frame):
        h, w = frame.shape[:2]
        with self._lock:
            self._det.setInputSize((w, h))
            _, rows = self._det.detect(frame)
        if rows is None:
            return []
        faces = [Face(tuple(int(v) for v in r[:4]), r) for r in rows]
        return sorted(faces, key=lambda f: f.box[2] * f.box[3], reverse=True)

    def _embed(self, frame, face, crop_out=None):
        with self._lock:
            crop = self._rec.alignCrop(frame, face.row)
            feat = self._rec.feature(crop).flatten()
        if crop_out is not None:
            crop_out.append(crop)
        return (feat / (np.linalg.norm(feat) + 1e-9)).astype(np.float32)

    def _best(self, emb):
        with self._lock:
            if not len(self._names):
                return None, 0.0
            scores = self._embs @ emb
            i = int(np.argmax(scores))
            return self._names[i], float(scores[i])

    # ── Public ──

    def identify(self, frame):
        """All faces in the frame, largest first, each named or None."""
        w = frame.shape[1]
        out = []
        for face in self.detect(frame):
            x, _y, fw, _fh = face.box
            name, score = None, 0.0
            if fw >= Config.FACE_MIN_SIZE:
                name, score = self._best(self._embed(frame, face))
                if score < Config.FACE_MATCH_THRESHOLD:
                    name = None
            out.append(Match(name, score, face.box, *direction(x + fw / 2, w)))
        return out

    def enroll(self, frame, name):
        """Save the main face in view as `name`. Returns ENROLL_OK or a reason."""
        faces = self.detect(frame)
        if not faces:
            return NO_FACE
        main = faces[0]
        if len(faces) > 1:
            area = lambda f: f.box[2] * f.box[3]
            if area(main) < 1.5 * area(faces[1]):
                return MANY_FACES           # can't tell which person is meant
        if main.box[2] < Config.FACE_MIN_SIZE:
            return TOO_SMALL
        crops = []
        emb = self._embed(frame, main, crops)
        thumb = cv2.imencode(".jpg", crops[0], [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tobytes()
        with self._lock:
            self._db.execute("INSERT INTO faces (name, embedding, ts, thumb) VALUES (?, ?, ?, ?)",
                             (name.strip(), emb.tobytes(), time.time(), thumb))
            self._db.commit()
            self._load()
        return ENROLL_OK


class FaceWatcher:
    """
    Announces known people as they come into view ("Ahmed ahead"), at most once
    per Config.FACE_ANNOUNCE_COOLDOWN per person. Only runs face recognition
    when YOLO already sees a person, so it costs nothing in an empty room.
    """

    def __init__(self, engine, streamer, detector, voice, memory=None):
        self.engine   = engine
        self.streamer = streamer
        self.detector = detector
        self.voice    = voice
        self.memory   = memory
        self._last    = {}
        self._stop    = threading.Event()

    def start(self):
        threading.Thread(target=self._run, daemon=True, name="face-watch").start()

    def stop(self):
        self._stop.set()

    def _run(self):
        while not self._stop.wait(Config.FACE_WATCH_INTERVAL):
            try:
                self.check_once()
            except Exception as e:
                print(f"[Faces] Watch error: {e}")

    def check_once(self):
        if not any(b["label"] == "person" for b in self.detector.get_boxes()):
            return []
        frame = self.streamer.get_frame()
        if frame is None:
            return []
        now, said = time.time(), []
        for m in self.engine.identify(frame):
            if m.name and now - self._last.get(m.name.lower(), 0) >= Config.FACE_ANNOUNCE_COOLDOWN:
                self._last[m.name.lower()] = now
                self.voice.say(f"{m.name} {m.dir_en}", f"{m.name} {m.dir_ar}", "high")
                if self.memory:
                    self.memory.add("person", f"Saw {m.name} {m.dir_en}")
                said.append(m.name)
        return said
