"""
perception/tracking.py — Short-term identity for detections across frames.

Pure logic (no camera, no model), so behaviour is tested frame by frame. It fixes what the old
(label, direction) keys got wrong:

  * one object flickering between two classes (car / truck) was confirmed and announced twice;
  * an object drifting across a third boundary got a new key, so it was announced again;
  * nothing measured whether an object was getting closer.

What it deliberately does NOT do: a track is reported only on frames where the model actually
detected it. A missed detection is never filled in from history, so tracking cannot hide a miss
or keep announcing something that is gone.

Approach is measured from how fast a box grows. For an object at distance Z, its image area
A is proportional to 1/Z^2, so d(ln A)/dt = 2 / time-to-contact. This needs no calibration and no
metres, and it is relative motion: walking towards a still object also makes it "approach",
which is what matters to the user.
"""

import math
from collections import deque
from dataclasses import dataclass, field

from .alerts import PRIORITY_RANK

MATCH_IOU = 0.3          # same label: overlap needed to be the same object in the next frame
MATCH_IOU_OTHER = 0.5    # different label (a class flicker): needs a closer overlap
MAX_MISSED_SECONDS = 1.0 # a track not seen for this long is forgotten
VOTE_FRAMES = 6          # label votes kept per track
DIRECTION_MARGIN = 0.05  # share of the width a centre must pass a third boundary by to switch
APPROACH_WINDOW = 1.5    # seconds of box sizes used to measure approach
APPROACH_MIN_SPAN = 0.4  # seconds the samples must cover before approach is trusted
APPROACH_MIN_SAMPLES = 3
APPROACH_MIN_GROWTH = 1.3   # the box must have grown at least this much over the window


def iou(a, b):
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


DUPLICATE_IOU = 0.7      # two boxes of different classes overlapping this much: one object


def merge_cross_class_duplicates(detections, priority_of, iou_threshold=DUPLICATE_IOU):
    """Per-class NMS keeps one object reported as two classes (car + truck on the same box):
    2.2 such pairs per 100 COCO test images at the operating confidence (measured,
    benchmarks/results/accuracy_11n_vs_11s_x86). Class-agnostic NMS removes them but also
    removes real overlapping objects and lowered mAP50, so they are merged here instead,
    for announcements only. The more dangerous label wins, then the more confident one.

    `detections`: items with .label, .confidence, .bbox_xyxy. Returns the kept items, in order."""
    def rank(d):
        return (PRIORITY_RANK.get(priority_of(d.label), 3), -d.confidence)
    kept = []
    for d in sorted(detections, key=rank):
        if any(k.label != d.label and iou(k.bbox_xyxy, d.bbox_xyxy) >= iou_threshold for k in kept):
            continue
        kept.append(d)
    order = {id(d): i for i, d in enumerate(detections)}
    return sorted(kept, key=lambda d: order[id(d)])


def third(x_ratio, previous=None, margin=DIRECTION_MARGIN):
    """0 left, 1 ahead, 2 right, with hysteresis around the boundaries."""
    raw = 0 if x_ratio < 1 / 3 else (2 if x_ratio > 2 / 3 else 1)
    if previous is None or raw == previous:
        return raw
    # Only switch once the centre is clearly past the boundary it crossed.
    if raw == 1:
        boundary = 1 / 3 if previous == 0 else 2 / 3
        return raw if abs(x_ratio - boundary) >= margin else previous
    boundary = 1 / 3 if raw == 0 else 2 / 3
    return raw if abs(x_ratio - boundary) >= margin else previous


@dataclass
class Track:
    id: object       # int, or a prefixed string such as "H3"
    box: tuple
    label: str
    first_seen: float
    last_seen: float
    direction: int
    votes: deque = field(default_factory=lambda: deque(maxlen=VOTE_FRAMES))
    seen_frames: deque = field(default_factory=lambda: deque(maxlen=3))   # 1/0 per detector frame
    sizes: deque = field(default_factory=lambda: deque(maxlen=32))       # (time, area ratio, truncated)
    max_confidence: float = 0.0
    confidence: float = 0.0
    announced_at: float = None
    announced_direction: int = None
    announced_label: str = None
    approach_warned_at: float = None
    danger_warned_at: float = None

    def time_to_contact(self, now):
        """Seconds until contact if the box keeps growing as it has, or None when it is not
        measurably growing. Boxes cut off by the frame edge stop growing honestly, so samples
        that touch the top or bottom edge are left out."""
        samples = [(t, a) for t, a, cut in self.sizes if now - t <= APPROACH_WINDOW and not cut and a > 0]
        if len(samples) < APPROACH_MIN_SAMPLES or samples[-1][0] - samples[0][0] < APPROACH_MIN_SPAN:
            return None
        if samples[-1][1] / samples[0][1] < APPROACH_MIN_GROWTH:
            return None
        ts = [t for t, _ in samples]
        logs = [math.log(a) for _, a in samples]
        mt, ml = sum(ts) / len(ts), sum(logs) / len(logs)
        var = sum((t - mt) ** 2 for t in ts)
        if var <= 0:
            return None
        slope = sum((t - mt) * (lg - ml) for t, lg in zip(ts, logs)) / var
        return 2.0 / slope if slope > 0 else None


class ObjectTracker:
    """`priority_of(label)` gives the label's alert priority, used for a safety-biased vote: a
    more dangerous label seen reliably wins over a calmer majority."""

    def __init__(self, priority_of, confirm_window=3, confirm_required=2, instant_confidence=0.70,
                 id_prefix=""):
        """`id_prefix` names the source in track ids ("H" -> "H1", "H2" for the hazard
        specialist), so ids from two trackers never collide in the diagnostics view."""
        self.priority_of = priority_of
        self.id_prefix = id_prefix
        self.confirm_required = confirm_required
        self.instant_confidence = instant_confidence
        self.confirm_window = confirm_window
        self._tracks = []
        self._next_id = 1

    @property
    def tracks(self):
        return list(self._tracks)

    def update(self, detections, frame_w, frame_h, now):
        """`detections`: list of (label, confidence, (x1, y1, x2, y2)) in frame pixels.
        Returns one Track per detection, in the same order. Every existing track records
        whether it was seen in this frame."""
        self._tracks = [t for t in self._tracks if now - t.last_seen <= MAX_MISSED_SECONDS]
        pairs = []
        for di, (label, _, box) in enumerate(detections):
            for ti, track in enumerate(self._tracks):
                overlap = iou(box, track.box)
                same = label == track.label or any(label == l for l, _ in track.votes)
                if overlap >= (MATCH_IOU if same else MATCH_IOU_OTHER):
                    pairs.append((overlap + (0.5 if same else 0.0), di, ti))
        pairs.sort(reverse=True)
        det_track, used = {}, set()
        for _, di, ti in pairs:
            if di in det_track or ti in used:
                continue
            det_track[di] = ti
            used.add(ti)

        out = []
        for di, (label, confidence, box) in enumerate(detections):
            x_ratio = (box[0] + box[2]) / 2 / frame_w
            if di in det_track:
                track = self._tracks[det_track[di]]
                track.box, track.last_seen = box, now
                track.direction = third(x_ratio, track.direction)
            else:
                track_id = f"{self.id_prefix}{self._next_id}" if self.id_prefix else self._next_id
                track = Track(track_id, box, label, now, now, third(x_ratio))
                self._next_id += 1
                self._tracks.append(track)
            track.votes.append((label, confidence))
            track.confidence = confidence
            track.max_confidence = max(track.max_confidence, confidence)
            track.label = self._vote(track)
            area = (box[2] - box[0]) * (box[3] - box[1]) / (frame_w * frame_h)
            cut = box[1] <= 0.01 * frame_h or box[3] >= 0.99 * frame_h
            track.sizes.append((now, area, cut))
            out.append(track)
        seen = {id(t) for t in out}
        for track in self._tracks:
            track.seen_frames.append(1 if id(track) in seen else 0)
        return out

    def confirmed(self, track):
        """Seen in `confirm_required` of the last `confirm_window` detector frames, or once
        with a confident score. The same rule as TemporalConfirmer, applied per object."""
        recent = list(track.seen_frames)[-self.confirm_window:]
        return track.confidence >= self.instant_confidence or sum(recent) >= self.confirm_required

    def _vote(self, track):
        scores = {}
        for label, confidence in track.votes:
            scores[label] = scores.get(label, 0.0) + confidence
        best = max(scores, key=lambda l: (scores[l], l == track.label))
        if scores.get(track.label, 0.0) >= scores[best]:
            best = track.label                         # ties keep the current label: no flicker
        # Safety bias: a more dangerous label seen confidently, or in 2 of the last 3
        # observations, is never outvoted by a calmer one.
        recent = list(track.votes)[-3:]
        for label in scores:
            if PRIORITY_RANK.get(self.priority_of(label), 3) < PRIORITY_RANK.get(self.priority_of(best), 3):
                strong = any(l == label and c >= self.instant_confidence for l, c in recent)
                repeated = sum(1 for l, _ in recent if l == label) >= 2
                if strong or repeated:
                    best = label
        return best
