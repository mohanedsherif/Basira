"""Local face recognition with OpenCV's YuNet detector and SFace embeddings."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
from typing import Optional

import cv2
import numpy as np

from ..config import Config
from .face_identity import AMBIGUOUS, MATCH, NO_FACE, UNKNOWN, FaceObservation


@dataclass(frozen=True)
class FaceMatch:
    name_en: str
    name_ar: str
    score: float


class FaceRecognizer:
    """Loads local ONNX models and enrolled embeddings. No image leaves the device."""

    def __init__(self, detector_path=None, recognizer_path=None, database_dir=None):
        self.detector_path = str(detector_path or Config.FACE_DETECTOR_MODEL_PATH)
        self.recognizer_path = str(recognizer_path or Config.FACE_RECOGNIZER_MODEL_PATH)
        self.database_dir = Path(database_dir or Config.FACE_DATABASE_DIR)
        self._detector = None
        self._recognizer = None
        self._loaded = False
        self._unavailable_reason: Optional[str] = None
        self._people: list[tuple[str, str, np.ndarray]] = []

    @property
    def available(self):
        self._ensure_loaded()
        return self._loaded

    @property
    def unavailable_reason(self):
        self._ensure_loaded()
        return self._unavailable_reason

    def _ensure_loaded(self):
        if self._loaded or self._unavailable_reason:
            return
        missing = [p for p in (self.detector_path, self.recognizer_path) if not Path(p).is_file()]
        if missing:
            self._unavailable_reason = "Missing model file(s): " + ", ".join(missing)
            return
        try:
            self._detector = cv2.FaceDetectorYN.create(self.detector_path, "", (320, 320))
            self._recognizer = cv2.FaceRecognizerSF.create(self.recognizer_path, "")
            self.reload_database()
            self._loaded = True
        except (cv2.error, AttributeError) as exc:
            self._unavailable_reason = f"OpenCV YuNet/SFace unavailable: {exc}"

    def enrolled_names(self):
        """[(name_en, name_ar)] of everyone enrolled, once each."""
        self._ensure_loaded()
        return sorted({(name_en, name_ar) for name_en, name_ar, _ in self._people})

    def reload_database(self):
        # Built aside and swapped in one assignment: recognition runs on the face worker thread
        # while the API thread reloads, and must never see an empty or half-built list (BUG-023).
        people = []
        if not self.database_dir.exists():
            self._people = people
            return
        for entry in sorted(self.database_dir.glob("*.npz")):
            try:
                with np.load(entry, allow_pickle=False) as data:
                    embedding = np.asarray(data["embedding"], dtype=np.float32).reshape(1, -1)
                    name_en = str(data["name_en"].item())
                    name_ar = str(data["name_ar"].item())
                if embedding.shape[1] == 128 and name_en:
                    people.append((name_en, name_ar, self._normalise(embedding)))
            except (OSError, KeyError, ValueError):
                print(f"[Face] Ignoring invalid enrollment: {entry}")
        self._people = people

    @staticmethod
    def _normalise(embedding):
        norm = np.linalg.norm(embedding)
        return embedding / norm if norm else embedding

    def find_largest_face(self, image):
        """Return YuNet's largest face row, or None. Image must be BGR."""
        self._ensure_loaded()
        if not self._loaded or image is None or image.size == 0:
            return None
        height, width = image.shape[:2]
        if min(height, width) < Config.FACE_MIN_SIZE:
            return None
        try:
            self._detector.setInputSize((width, height))
            _, faces = self._detector.detect(image)
        except cv2.error:
            return None
        if faces is None or len(faces) == 0:
            return None
        return max(faces, key=lambda face: float(face[2] * face[3]))

    def aligned_face(self, image, face):
        self._ensure_loaded()
        if not self._loaded or face is None:
            return None
        try:
            return self._recognizer.alignCrop(image, face)
        except cv2.error:
            return None

    def embedding(self, image, face=None):
        self._ensure_loaded()
        if not self._loaded:
            return None
        if face is None:
            face = self.find_largest_face(image)
        aligned = self.aligned_face(image, face)
        if aligned is None:
            return None
        try:
            return self._normalise(self._recognizer.feature(aligned).astype(np.float32))
        except cv2.error:
            return None

    def recognise(self, image):
        """Return a strict SFace cosine match and the aligned crop, if a face is found.
        Kept for callers that only need the best match; see identify() for the full outcome."""
        observation, aligned = self.identify(image)
        if observation.status != MATCH:
            return None, aligned
        return FaceMatch(observation.name_en, observation.name_ar, observation.score), aligned

    def identify(self, image):
        """(FaceObservation, aligned 112 x 112 crop or None).

        MATCH only when the best enrolled score passes FACE_MATCH_THRESHOLD *and* leads the
        next enrolled person by FACE_MATCH_MARGIN: two look-alikes both above threshold are
        AMBIGUOUS, never "the nearest one". A face smaller than FACE_MIN_FACE_PX is NO_FACE
        (too little detail to recognise; no evidence either way)."""
        self._ensure_loaded()
        if not self._loaded:
            return FaceObservation(NO_FACE), None
        face = self.find_largest_face(image)
        if face is None:
            return FaceObservation(NO_FACE), None
        face_px = int(min(face[2], face[3]))
        if face_px < Config.FACE_MIN_FACE_PX:
            return FaceObservation(NO_FACE, face_px=face_px), None
        aligned = self.aligned_face(image, face)
        if aligned is None:
            return FaceObservation(NO_FACE, face_px=face_px), None
        try:
            probe = self._normalise(self._recognizer.feature(aligned).astype(np.float32))
        except cv2.error:
            return FaceObservation(NO_FACE, face_px=face_px), aligned
        people = self._people                     # one snapshot: a reload swaps the list whole
        scores = sorted(((float(np.dot(probe.ravel(), stored.ravel())), name_en, name_ar)
                         for name_en, name_ar, stored in people), reverse=True)
        if not scores or scores[0][0] < Config.FACE_MATCH_THRESHOLD:
            best = scores[0][0] if scores else None
            return FaceObservation(UNKNOWN, score=best, face_px=face_px), aligned
        best, name_en, name_ar = scores[0]
        # The margin is to the next DIFFERENT person: a second enrollment file of the same
        # person must not make every match of theirs ambiguous.
        second = next((s for s, other, _ in scores[1:] if other != name_en), None)
        if second is not None and best - second < Config.FACE_MATCH_MARGIN:
            return FaceObservation(AMBIGUOUS, score=best, second_score=second, face_px=face_px), aligned
        return FaceObservation(MATCH, name_en, name_ar, best, second, face_px), aligned

    def save_enrollment(self, name_en, name_ar, embeddings):
        vectors = [self._normalise(np.asarray(v, dtype=np.float32).reshape(1, -1)) for v in embeddings]
        if not vectors:
            raise ValueError("No face embeddings were captured.")
        if any(v.shape[1] != 128 for v in vectors):
            raise ValueError("Expected 128-value SFace embeddings.")
        average = self._normalise(np.mean(np.vstack(vectors), axis=0, keepdims=True))
        self.database_dir.mkdir(parents=True, exist_ok=True)
        stem = re.sub(r"[^A-Za-z0-9_-]+", "_", name_en).strip("_") or "person"
        path = self.database_dir / f"{stem}.npz"
        if path.exists() and self._stored_name(path) != name_en:
            # A different person whose name reduces to the same file must not replace it.
            stem = f"{stem}_{hashlib.sha1(name_en.encode('utf-8')).hexdigest()[:8]}"
            path = self.database_dir / f"{stem}.npz"
        np.savez_compressed(path, name_en=name_en, name_ar=name_ar, embedding=average)
        self.reload_database()
        return path

    @staticmethod
    def _stored_name(path):
        try:
            with np.load(path, allow_pickle=False) as data:
                return str(data["name_en"].item())
        except (OSError, KeyError, ValueError):
            return None

    @staticmethod
    def upper_person_region(frame, x1, y1, x2, y2):
        """Crop the upper 65% of a person detection, where a face should appear."""
        h, w = frame.shape[:2]
        x1, x2 = max(0, x1), min(w, x2)
        y1, y2 = max(0, y1), min(h, y2)
        y2 = min(y2, y1 + int((y2 - y1) * 0.65))
        crop = frame[y1:y2, x1:x2]
        return crop if crop.size else None
