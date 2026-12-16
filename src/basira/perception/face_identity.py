"""
perception/face_identity.py — attach face-recognition results to tracked people, safely.

Replaces the earlier cache keyed by "person_<direction>", which handed a name to whoever stood
in the same third of the view within 3 s: two people on the same side could swap names, and a
stranger stepping into the place of a recognised person inherited the name.

Rules (pure logic, no model, no camera, tested frame by frame in tests/test_face_identity.py):

  * Identity belongs to a person TRACK (ObjectTracker id), never to a direction.
  * A recognition job carries a token (track id, track epoch, submit time). Its result is used
    only if that track still exists, its epoch is unchanged and the result is not too old.
    Anything else is a stale result and is dropped, never stored under another key.
  * The epoch changes whenever the track may now be a different person: the person overlapped
    another person (the IoU tracker can swap ids while two boxes overlap), or the track was
    unseen for a while and came back (the tracker may have re-matched someone else).
  * A name is CONFIRMED only when `confirm_required` of the last `confirm_window` recognitions
    of this track name the same enrolled person and none names anyone else. Before that the
    person is anonymous.
  * A result that contradicts the confirmed name (a different enrolled person, or a face that
    matches nobody) removes the name at once. Wrongly naming someone is worse than not naming.
  * "No face found" (turned away, too small) is neutral: it neither confirms nor removes.

Evaluation: `on_event`, when set, receives one dict per identity event (track_new, observation,
confirmed, cleared), for the hardware evaluation log (BASIRA_FACE_EVAL_LOG; off by default).
Events are delivered after the lock is released, so a slow writer cannot stall the detector's
locked section.
"""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Optional

# Recognition outcomes (FaceRecognizer.identify)
MATCH = "match"           # one enrolled person, above threshold, clear margin to the next
UNKNOWN = "unknown"       # a usable face that matches nobody enrolled
AMBIGUOUS = "ambiguous"   # two enrolled people both close: treated like UNKNOWN (never guess)
NO_FACE = "no_face"       # no face, or a face too small to recognise: no evidence either way
NEUTRAL = (NO_FACE,)


@dataclass(frozen=True)
class FaceObservation:
    status: str
    name_en: Optional[str] = None
    name_ar: Optional[str] = None
    score: Optional[float] = None
    second_score: Optional[float] = None
    face_px: Optional[int] = None     # shorter side of the detected face box, pixels

    @property
    def vote(self):
        """The person this observation names, None for "nobody", or NEUTRAL for no evidence."""
        if self.status == MATCH:
            return (self.name_en, self.name_ar)
        if self.status in NEUTRAL:
            return NEUTRAL
        return None


@dataclass(frozen=True)
class FaceJob:
    track_id: object
    epoch: int
    submitted: float      # monotonic


@dataclass
class _TrackFaces:
    last_seen: float
    epoch: int = 0
    votes: deque = field(default_factory=deque)
    confirmed: Optional[tuple] = None          # (name_en, name_ar)
    last_request: float = float("-inf")
    announced_name: Optional[str] = None       # the confirmed name already spoken for this track
    emotion: Optional[tuple] = None            # (en, ar, monotonic time)


class FaceEvalLog:
    """Appends identity events as JSON lines (with wall-clock time) for the hardware evaluation.
    Thread-safe; each line is flushed so a power cut loses at most the line being written."""

    def __init__(self, directory, clock=time.time):
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / f"faces-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
        self._clock = clock
        self._lock = threading.Lock()
        print(f"[Faces] Evaluation log: {self.path}")

    def __call__(self, event):
        line = json.dumps({"wall": round(self._clock(), 3), **event}, ensure_ascii=False, default=str)
        with self._lock, open(self.path, "a", encoding="utf-8") as f:
            f.write(line + "\n")


class FaceIdentityAssociator:
    def __init__(self, confirm_required=2, confirm_window=3, result_max_age=1.5,
                 recheck_unconfirmed=0.5, recheck_confirmed=2.0, reassign_gap=0.5):
        if not 1 <= confirm_required <= confirm_window:
            raise ValueError("need 1 <= confirm_required <= confirm_window")
        self.confirm_required = confirm_required
        self.confirm_window = confirm_window
        self.result_max_age = result_max_age
        self.recheck_unconfirmed = recheck_unconfirmed
        self.recheck_confirmed = recheck_confirmed
        self.reassign_gap = reassign_gap
        self._tracks: dict = {}
        self._lock = threading.Lock()   # results arrive on the face worker thread
        self.counters = {"accepted": 0, "stale_track_gone": 0, "stale_epoch": 0, "stale_age": 0,
                         "invalidated_overlap": 0, "invalidated_gap": 0, "contradicted": 0}
        self.on_event = None

    def _emit(self, events):
        callback = self.on_event
        if callback is None:
            return
        for event in events:
            try:
                callback(event)
            except Exception:              # an evaluation log must never break recognition
                pass

    # ── Called from the detector thread, once per frame ──
    def observe(self, track_id, now):
        """The tracker reported this person in the current frame."""
        events = []
        with self._lock:
            state = self._tracks.get(track_id)
            if state is None:
                self._tracks[track_id] = _TrackFaces(last_seen=now, votes=deque(maxlen=self.confirm_window))
                events.append({"event": "track_new", "track": track_id, "t": now})
            else:
                if now - state.last_seen > self.reassign_gap:
                    # Unseen for a while: the tracker may have matched someone else to this id.
                    if state.confirmed:
                        events.append({"event": "cleared", "track": track_id, "t": now, "reason": "gap",
                                       "name": state.confirmed[0]})
                    self._reset(state)
                    self.counters["invalidated_gap"] += 1
                state.last_seen = now
        self._emit(events)

    def prune(self, live_ids):
        """Forget tracks the tracker has dropped. A result for them is stale from now on."""
        with self._lock:
            for track_id in [k for k in self._tracks if k not in live_ids]:
                del self._tracks[track_id]

    def invalidate(self, track_id, reason="overlap"):
        """The track may now be another person: drop its name, votes and pending results."""
        events = []
        with self._lock:
            state = self._tracks.get(track_id)
            if state is not None:
                if state.confirmed:
                    events.append({"event": "cleared", "track": track_id, "reason": reason,
                                   "name": state.confirmed[0]})
                self._reset(state)
                self.counters[f"invalidated_{reason}"] = self.counters.get(f"invalidated_{reason}", 0) + 1
        self._emit(events)

    def wants_check(self, track_id, now):
        with self._lock:
            state = self._tracks.get(track_id)
            if state is None:
                return False
            gap = self.recheck_confirmed if state.confirmed else self.recheck_unconfirmed
            return now - state.last_request >= gap

    def begin_job(self, track_id, now):
        with self._lock:
            state = self._tracks.get(track_id)
            if state is None:
                return None
            state.last_request = now
            return FaceJob(track_id, state.epoch, now)

    # ── Called from the face worker thread ──
    def finish_job(self, job, observation, now, emotion=None):
        """Apply a recognition result. Returns why it was used or dropped (for counters/tests)."""
        events = []
        try:
            return self._finish_job(job, observation, now, emotion, events)
        finally:
            self._emit(events)

    def _finish_job(self, job, observation, now, emotion, events):
        with self._lock:
            state = self._tracks.get(job.track_id)
            if state is None:
                outcome = "stale_track_gone"
            elif state.epoch != job.epoch:
                outcome = "stale_epoch"
            elif now - job.submitted > self.result_max_age:
                outcome = "stale_age"
            else:
                outcome = "accepted"
            self.counters[outcome] += 1
            if outcome != "accepted":
                return outcome
            events.append({"event": "observation", "track": job.track_id, "t": now, "status": observation.status,
                           "name": observation.name_en, "score": observation.score,
                           "second_score": observation.second_score, "face_px": observation.face_px,
                           "latency_s": round(now - job.submitted, 3)})
            if emotion is not None and emotion[0]:
                state.emotion = (emotion[0], emotion[1], now)
            vote = observation.vote
            if vote is NEUTRAL:
                return outcome
            state.votes.append(vote)
            before = state.confirmed
            if state.confirmed is not None and vote != state.confirmed:
                state.confirmed = None
                state.announced_name = None
                self.counters["contradicted"] += 1
                events.append({"event": "cleared", "track": job.track_id, "t": now, "reason": "contradicted",
                               "name": before[0]})
            state.confirmed = self._decide(state)
            if state.confirmed is not None and state.confirmed != before:
                events.append({"event": "confirmed", "track": job.track_id, "t": now, "name": state.confirmed[0]})
            return outcome

    def _decide(self, state):
        votes = list(state.votes)
        if not votes or votes[-1] is None:
            return None                       # the latest usable face matched nobody
        names = {v for v in votes if v is not None}
        if len(names) != 1:
            return None                       # two different people named recently: no name
        name = votes[-1]
        if sum(1 for v in votes if v == name) < self.confirm_required:
            return None
        return name

    def _reset(self, state):
        state.epoch += 1
        state.votes.clear()
        state.confirmed = None
        state.announced_name = None
        state.emotion = None
        state.last_request = float("-inf")

    # ── Read side ──
    def identity(self, track_id):
        """(name_en, name_ar) once confirmed for this track, else (None, None)."""
        with self._lock:
            state = self._tracks.get(track_id)
            if state is None or state.confirmed is None:
                return None, None
            return state.confirmed

    def emotion(self, track_id, now, ttl):
        with self._lock:
            state = self._tracks.get(track_id)
            if state is None or state.emotion is None or now - state.emotion[2] > ttl:
                return None, None
            return state.emotion[0], state.emotion[1]

    def needs_announcement(self, track_id):
        """The confirmed name of this track has not been spoken for it yet."""
        with self._lock:
            state = self._tracks.get(track_id)
            return (state is not None and state.confirmed is not None
                    and state.announced_name != state.confirmed[0])

    def mark_announced(self, track_id, name_en):
        with self._lock:
            state = self._tracks.get(track_id)
            if state is not None:
                state.announced_name = name_en

    def snapshot(self):
        with self._lock:
            return {"tracks": len(self._tracks),
                    "named": sum(1 for s in self._tracks.values() if s.confirmed),
                    **dict(self.counters)}


def overlap_iou(a, b):
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def face_region(box, share=0.65):
    """The upper part of a person box, where the face is searched (FaceRecognizer.upper_person_region)."""
    x1, y1, x2, y2 = box
    return (x1, y1, x2, y1 + (y2 - y1) * share)


def region_covered_share(region, other):
    """Share of `region`'s area that `other` covers."""
    ix = max(0.0, min(region[2], other[2]) - max(region[0], other[0]))
    iy = max(0.0, min(region[3], other[3]) - max(region[1], other[1]))
    area = (region[2] - region[0]) * (region[3] - region[1])
    return ix * iy / area if area > 0 else 1.0


def plan_people(people, crossing_iou, crop_max_shared):
    """`people`: [(track_id, box)] of this frame. Returns (ids whose identity must be dropped
    because they overlap another person, ids whose face crop is not shared with anyone else
    and may therefore be sent to recognition)."""
    crossing, clear = set(), set()
    for i, (tid, box) in enumerate(people):
        others = [b for j, (_, b) in enumerate(people) if j != i]
        if any(overlap_iou(box, b) >= crossing_iou for b in others):
            crossing.add(tid)
        region = face_region(box)
        if all(region_covered_share(region, b) <= crop_max_shared for b in others):
            clear.add(tid)
    return crossing, clear - crossing
