"""
perception/alerts.py — Which detections are worth saying, and in what order.

Pure logic with no camera or model, so its behaviour can be tested frame by frame.
"""

from collections import deque

PRIORITY_RANK = {"danger": 0, "high": 1, "medium": 2, "low": 3}


class TemporalConfirmer:
    """A detection must appear in `required` of the last `window` frames before it may be
    spoken, which removes most single-frame false positives. A detection at or above
    `instant_confidence` is spoken at once: delaying a confident warning costs more than
    the occasional false one."""

    def __init__(self, window=3, required=2, instant_confidence=0.70):
        self.required = required
        self.instant_confidence = instant_confidence
        self._history = deque(maxlen=window)

    def update(self, detections):
        """`detections` maps key -> confidence for one frame. Returns the confirmed keys."""
        self._history.append(set(detections))
        return {
            key for key, confidence in detections.items()
            if confidence >= self.instant_confidence
            or sum(key in frame for frame in self._history) >= self.required
        }


def rank_key(priority, x_center_ratio, area_ratio):
    """Sort key, most urgent first: hazard class, then how central the object is in the
    walking path, then how much of the view it fills. These are all things the camera
    actually measures, unlike a guessed distance."""
    centrality = abs(x_center_ratio - 0.5)
    return (PRIORITY_RANK.get(priority, 3), round(centrality, 1), -area_ratio)
