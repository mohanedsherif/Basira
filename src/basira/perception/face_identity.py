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
  * A name counts as ANNOUNCED only when its audio was played to the end. begin_announcement()
    hands out a token; finish_announcement() is told by the voice engine what became of it. A name
    that was dropped, expired, interrupted or could not be played is due again after a short
    pause, but only while the same track still carries the same confirmed name.

Evaluation: `on_event`, when set, receives one dict per identity event (track_new, observation,
confirmed, cleared, announcement), for the hardware evaluation log (BASIRA_FACE_EVAL_LOG; off by
default). Events are delivered after the lock is released, and the log writes them on its own
thread: observe() runs on the detector thread, and one SD-card write can take seconds.
"""

from __future__ import annotations

import itertools
import json
import queue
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


@dataclass(frozen=True)
class NameToken:
    """One attempt to say the confirmed name of one track."""
    seq: int
    track_id: object
    epoch: int
    name_en: str
    name_ar: str
    begun: float          # monotonic


@dataclass
class _TrackFaces:
    last_seen: float
    epoch: int = 0
    votes: deque = field(default_factory=deque)
    confirmed: Optional[tuple] = None          # (name_en, name_ar)
    last_request: float = float("-inf")
    announced_name: Optional[str] = None       # the confirmed name already HEARD for this track
    announce_failures: int = 0                 # attempts in a row that were not heard
    announce_retry_at: float = float("-inf")
    emotion: Optional[tuple] = None            # (en, ar, monotonic time)


class FaceEvalLog:
    """Appends identity events as JSON lines (with wall-clock time) for the hardware evaluation.

    Calling it only stamps and queues the event: the file is written by one background thread, so a
    slow SD card cannot hold up the detector or the face worker. The queue is bounded; events that
    do not fit are counted in `dropped`."""

    def __init__(self, directory, clock=time.time, max_waiting=2000):
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / f"faces-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
        self._clock = clock
        self._waiting = queue.Queue(maxsize=max_waiting)
        self.dropped = 0
        threading.Thread(target=self._write_loop, daemon=True, name="face-eval-log").start()
        print(f"[Faces] Evaluation log: {self.path}")

    def __call__(self, event):
        try:
            self._waiting.put_nowait({"wall": round(self._clock(), 3), **event})
        except queue.Full:
            self.dropped += 1

    def flush(self):
        """Wait until every event queued so far has been written."""
        self._waiting.join()

    def _write_loop(self):
        while True:
            events = [self._waiting.get()]
            while len(events) < 200:
                try:
                    events.append(self._waiting.get_nowait())
                except queue.Empty:
                    break
            try:
                self._append(events)
            except Exception as e:             # a full or failing card: keep recognising
                self.dropped += len(events)
                print(f"[Faces] Evaluation log not written: {type(e).__name__}: {e}")
            finally:
                for _ in events:
                    self._waiting.task_done()

    def _append(self, events):
        with open(self.path, "a", encoding="utf-8") as f:
            f.writelines(json.dumps(e, ensure_ascii=False, default=str) + "\n" for e in events)


class FaceIdentityAssociator:
    ANNOUNCE_RETRY_MAX = 4.0     # s: the pause between attempts doubles up to this
    ANNOUNCE_LOST = 20.0         # s: an attempt whose outcome never came no longer blocks the next

    def __init__(self, confirm_required=2, confirm_window=3, result_max_age=1.5,
                 recheck_unconfirmed=0.5, recheck_confirmed=2.0, reassign_gap=0.5,
                 announce_cooldown=30.0, announce_retry=1.0):
        if not 1 <= confirm_required <= confirm_window:
            raise ValueError("need 1 <= confirm_required <= confirm_window")
        self.confirm_required = confirm_required
        self.confirm_window = confirm_window
        self.result_max_age = result_max_age
        self.recheck_unconfirmed = recheck_unconfirmed
        self.recheck_confirmed = recheck_confirmed
        self.reassign_gap = reassign_gap
        self.announce_cooldown = announce_cooldown
        self.announce_retry = announce_retry
        self._announce_seq = itertools.count(1)
        self._name_heard_at: dict = {}      # name -> monotonic time it was last heard (any track)
        self._name_in_flight: dict = {}     # name -> NameToken being spoken
        self._tracks: dict = {}
        self._lock = threading.Lock()   # results arrive on the face worker thread
        self.counters = {"accepted": 0, "stale_track_gone": 0, "stale_epoch": 0, "stale_age": 0,
                         "invalidated_overlap": 0, "invalidated_gap": 0, "contradicted": 0,
                         "names_heard": 0, "names_not_heard": 0}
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
                self._forget_announcement(state)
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
        self._forget_announcement(state)
        state.emotion = None
        state.last_request = float("-inf")

    @staticmethod
    def _forget_announcement(state):
        state.announced_name = None
        state.announce_failures = 0
        state.announce_retry_at = float("-inf")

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

    # ── Saying the name ──
    def begin_announcement(self, track_id, now, position_news=False):
        """A NameToken when this track's confirmed name should be said now, else None.

        None when the person is anonymous, the name was already heard for this track, was heard for
        any track within `announce_cooldown` (the same person, re-tracked), is being said right now,
        or an attempt failed a moment ago. `position_news`: the alert policy wants this person's
        position said anyway, with the name in the sentence; only the token is needed."""
        with self._lock:
            state = self._tracks.get(track_id)
            if state is None or state.confirmed is None:
                return None
            name_en, name_ar = state.confirmed
            if not position_news:
                if state.announced_name == name_en:
                    return None
                if now - self._name_heard_at.get(name_en, float("-inf")) < self.announce_cooldown:
                    state.announced_name = name_en
                    return None
                flying = self._name_in_flight.get(name_en)
                if flying is not None and now - flying.begun < self.ANNOUNCE_LOST:
                    return None
                if now < state.announce_retry_at:
                    return None
            token = NameToken(next(self._announce_seq), track_id, state.epoch, name_en, name_ar, now)
            self._name_in_flight[name_en] = token
            return token

    @staticmethod
    def _still_names(state, token):
        return (state is not None and state.epoch == token.epoch and state.confirmed is not None
                and state.confirmed[0] == token.name_en)

    def announcement_valid(self, token, now):
        """The track still exists, was seen a moment ago and still carries this confirmed name."""
        with self._lock:
            state = self._tracks.get(token.track_id)
            return self._still_names(state, token) and now - state.last_seen <= self.reassign_gap

    def finish_announcement(self, token, heard, now, outcome=None):
        """What became of the sentence (called from the voice thread). Heard: the name is announced.
        Not heard: it is due again after a pause, if this track still carries it by then."""
        with self._lock:
            if self._name_in_flight.get(token.name_en) is token:
                del self._name_in_flight[token.name_en]
            self.counters["names_heard" if heard else "names_not_heard"] += 1
            if heard:
                self._name_heard_at[token.name_en] = now
            state = self._tracks.get(token.track_id)
            if self._still_names(state, token):
                if heard:
                    state.announced_name, state.announce_failures = token.name_en, 0
                else:
                    pause = min(self.ANNOUNCE_RETRY_MAX, self.announce_retry * 2 ** min(state.announce_failures, 8))
                    state.announce_failures += 1
                    state.announce_retry_at = now + pause
        self._emit([{"event": "announcement", "track": token.track_id, "t": now, "name": token.name_en,
                     "heard": bool(heard), "outcome": outcome, "latency_s": round(now - token.begun, 3)}])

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
