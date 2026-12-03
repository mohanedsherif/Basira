"""
perception/hazard_specialist.py — Optional second detector for walking hazards COCO cannot name.

EXPERIMENTAL. Trained separately on ROD (scripts/models/train_hazard.py) for stairs, poles,
manholes, cones and other street furniture. It is a *separate* model on purpose: the COCO detector
is never retrained, so no class it already detects can be forgotten. The cost is a second
inference, which is why it runs on every HAZARD_EVERY-th detector frame and after the COCO alerts
of that frame have been spoken (it can never delay a COCO warning).

What it may say is decided by measurements, not by the model: HAZARD_REPORT (written by
scripts/models/evaluate_hazard.py from the held-out, leak-free test split) lists each class with
its precision and recall and a status. Only classes with status "experimental" (they passed the
gate) are spoken, always as "Possible <object>". Classes that failed, or a missing report, are
shown in the diagnostics view but never spoken.
"""

from __future__ import annotations

import json
import time
from dataclasses import replace
from pathlib import Path

import cv2

from ..inference.detection import box_iou, scale_box
from ..inference.model_manager import ModelManager

SPEAKABLE = "experimental"


def load_report(path):
    """{label: {...metrics, status}} plus the report's own fields, or None when absent/invalid."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("classes"), dict):
        return None
    return data


class HazardSpecialist:
    def __init__(self, path, input_size=416, every=2, confidence=0.0, report_path=None,
                 threads=0, device="cpu", models=None):
        self.path = str(path)
        self.every = max(1, int(every))
        self.report = load_report(report_path) if report_path else None
        chosen = (self.report or {}).get("confidence")
        self.confidence = confidence or (float(chosen) if chosen else 0.40)
        self._models = models or ModelManager(input_size=input_size, device=device, threads=threads,
                                              warmup_runs=1, max_consecutive_failures=5)
        self._frames = 0
        self.last_ms = None
        self.last_error = None
        self.loaded = False

    def load(self):
        self._models.load(self.path, "auto", None)
        self.loaded = True
        return self._models.info

    @property
    def names(self):
        return set(self._models.names.values()) if self.loaded else set()

    def status_of(self, label):
        entry = ((self.report or {}).get("classes") or {}).get(label)
        return (entry or {}).get("status", "unvalidated")

    def speakable(self, label):
        return self.status_of(label) == SPEAKABLE

    def due(self, force=False):
        """Count detector frames; True on every `every`-th one (or when forced)."""
        self._frames += 1
        return force or (self._frames - 1) % self.every == 0

    def detect(self, frame, supported=(), priority_rank=None):
        """Detections in frame pixels. A box that overlaps a COCO detection of the same or a more
        urgent priority (IoU >= 0.7) is dropped: the supported model already reports it."""
        h, w = frame.shape[:2]
        sz = self._models.input_size
        small = cv2.resize(frame, (sz, sz))
        t0 = time.perf_counter()
        try:
            result = self._models.predict(small, conf=self.confidence, max_det=20)
        except Exception as e:                        # the experimental model must never break the loop
            self.last_error = f"{type(e).__name__}: {e}"
            return []
        self.last_ms = (time.perf_counter() - t0) * 1000
        self.last_error = None
        rank = priority_rank or (lambda label: 3)
        out = []
        for d in result.detections:
            if d.confidence < self.confidence:
                continue
            d = replace(d, bbox_xyxy=scale_box(d.bbox_xyxy, (sz, sz), (w, h)))
            if any(box_iou(d.bbox_xyxy, s.bbox_xyxy) >= 0.7 and rank(s.label) <= rank(d.label) for s in supported):
                continue
            out.append(d)
        return out

    def describe(self):
        info = self._models.info if self.loaded else None
        classes = {}
        for label in sorted(self.names):
            entry = dict(((self.report or {}).get("classes") or {}).get(label) or {})
            entry["status"] = entry.get("status", "unvalidated")
            classes[label] = entry
        return {
            "enabled": True,
            "loaded": self.loaded,
            "model": info.model_name if info else Path(self.path).name,
            "format": info.format if info else None,
            "input_size": info.input_size if info else None,
            "every_n_frames": self.every,
            "confidence": self.confidence,
            "last_inference_ms": None if self.last_ms is None else round(self.last_ms, 1),
            "last_error": self.last_error,
            "report": None if self.report is None else {
                k: self.report.get(k) for k in ("measured_on", "dataset", "gate", "created")},
            "classes": classes,
        }
