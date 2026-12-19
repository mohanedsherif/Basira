"""Face identity is attached to tracked people, not to directions (perception/face_identity.py).

Regression for the audit finding: identities were cached under "person_<direction>" for 3 s, so
two people on the same side could swap names and a stranger could inherit a recognised name.
The fake recogniser below names a person from the colour painted where their face is, so each
test knows exactly who is where."""

import time
from concurrent.futures import Future

import numpy as np
import pytest

from basira.config import Config
from basira.perception import detector as detector_module
from basira.perception.face_identity import (
    AMBIGUOUS, MATCH, NO_FACE, UNKNOWN, FaceIdentityAssociator, FaceObservation, plan_people,
)
from basira.perception.face_recognizer import FaceRecognizer

from test_detector_logic import FakeCamera, FakeModels, FakeVoice, H, W, det
from basira.perception.detector import DetectorThread

AHMED = ("Ahmed", "أحمد")
SARA = ("Sara", "سارة")
COLOURS = {50: AHMED, 150: SARA}      # face colour -> enrolled person; 250 = unknown stranger


def obs(name=None, status=None):
    if status is None:
        status = MATCH if name else UNKNOWN
    return FaceObservation(status, *(name or (None, None)), score=0.8 if name else 0.1)


# ── Pure association rules ───────────────────────────────────────────────

def make(**kw):
    a = FaceIdentityAssociator(confirm_required=2, confirm_window=3, result_max_age=1.5, **kw)
    a.observe(1, 0.0)
    return a


def test_one_recognition_is_not_enough():
    a = make()
    a.finish_job(a.begin_job(1, 0.0), obs(AHMED), 0.1)
    assert a.identity(1) == (None, None)
    a.finish_job(a.begin_job(1, 0.6), obs(AHMED), 0.7)
    assert a.identity(1) == AHMED


def test_unknown_face_stays_anonymous():
    a = make()
    for t in (0.0, 0.6, 1.2):
        a.finish_job(a.begin_job(1, t), obs(None), t + 0.1)
    assert a.identity(1) == (None, None)


def test_ambiguous_match_counts_as_nobody():
    a = make()
    a.finish_job(a.begin_job(1, 0.0), obs(AHMED), 0.1)
    a.finish_job(a.begin_job(1, 0.6), FaceObservation(AMBIGUOUS, score=0.5, second_score=0.48), 0.7)
    assert a.identity(1) == (None, None), "the latest check named nobody: no name"
    a.finish_job(a.begin_job(1, 1.2), obs(AHMED), 1.3)
    assert a.identity(1) == AHMED, "2 of the last 3 agree, the latest agrees, nobody else named"


def test_no_face_is_neutral():
    a = make()
    a.finish_job(a.begin_job(1, 0.0), obs(AHMED), 0.1)
    a.finish_job(a.begin_job(1, 0.6), obs(AHMED), 0.7)
    a.finish_job(a.begin_job(1, 1.2), FaceObservation(NO_FACE), 1.3)
    assert a.identity(1) == AHMED, "turning away does not remove a confirmed name"


def test_contradiction_removes_the_name_at_once():
    a = make()
    a.finish_job(a.begin_job(1, 0.0), obs(AHMED), 0.1)
    a.finish_job(a.begin_job(1, 0.6), obs(AHMED), 0.7)
    a.finish_job(a.begin_job(1, 2.7), obs(SARA), 2.8)
    assert a.identity(1) == (None, None)
    a.finish_job(a.begin_job(1, 5.0), obs(SARA), 5.1)
    assert a.identity(1) == (None, None), "Ahmed is still in the window: two names, no name"


def test_unknown_after_confirmation_removes_the_name():
    a = make()
    a.finish_job(a.begin_job(1, 0.0), obs(AHMED), 0.1)
    a.finish_job(a.begin_job(1, 0.6), obs(AHMED), 0.7)
    a.finish_job(a.begin_job(1, 2.7), obs(None), 2.8)
    assert a.identity(1) == (None, None)


def test_result_for_a_vanished_track_is_dropped():
    a = make()
    job = a.begin_job(1, 0.0)
    a.prune(set())
    assert a.finish_job(job, obs(AHMED), 0.1) == "stale_track_gone"
    a.observe(1, 0.2)                     # even if the same id came back
    assert a.identity(1) == (None, None)


def test_result_older_than_the_limit_is_dropped():
    a = make()
    job = a.begin_job(1, 0.0)
    assert a.finish_job(job, obs(AHMED), 2.0) == "stale_age"


def test_result_from_before_an_overlap_is_dropped():
    a = make()
    job = a.begin_job(1, 0.0)
    a.invalidate(1, "overlap")
    assert a.finish_job(job, obs(AHMED), 0.1) == "stale_epoch"


def test_a_track_unseen_for_a_while_loses_its_name():
    """The IoU tracker keeps an id for 1 s; someone else may have been matched to it."""
    a = make(reassign_gap=0.5)
    a.finish_job(a.begin_job(1, 0.0), obs(AHMED), 0.1)
    a.observe(1, 0.4)
    a.finish_job(a.begin_job(1, 0.6), obs(AHMED), 0.7)
    a.observe(1, 0.8)
    assert a.identity(1) == AHMED
    a.observe(1, 1.6)
    assert a.identity(1) == (None, None)


def test_confirmed_tracks_are_rechecked_less_often():
    a = make(recheck_unconfirmed=0.5, recheck_confirmed=2.0)
    a.finish_job(a.begin_job(1, 0.0), obs(AHMED), 0.1)
    assert a.wants_check(1, 0.6)
    a.finish_job(a.begin_job(1, 0.6), obs(AHMED), 0.7)
    assert not a.wants_check(1, 1.5) and a.wants_check(1, 2.7)


def test_plan_people_side_by_side_and_crossing():
    left, right = (220, 50, 300, 400), (330, 50, 410, 400)
    crossing, clear = plan_people([(1, left), (2, right)], 0.2, 0.1)
    assert crossing == set() and clear == {1, 2}
    crossing, clear = plan_people([(1, left), (2, (240, 50, 320, 400))], 0.2, 0.1)
    assert crossing == {1, 2} and clear == set()


def test_face_crop_shared_with_someone_behind_is_not_sent():
    near, behind = (200, 50, 400, 470), (330, 40, 380, 200)    # small person behind the shoulder
    crossing, clear = plan_people([(1, near), (2, behind)], 0.2, 0.1)
    assert 1 not in clear, "the crop could contain the other person's face"


# ── Detector integration ─────────────────────────────────────────────────

class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class SyncPool:
    def submit(self, fn):
        f = Future()
        f.set_result(fn())
        return f

    def shutdown(self, wait=False):
        pass


class HeldPool(SyncPool):
    """Keeps jobs until release(): a result that arrives late."""
    def __init__(self):
        self.jobs = []

    def submit(self, fn):
        f = Future()
        self.jobs.append((fn, f))
        return f

    def release(self):
        jobs, self.jobs = self.jobs, []
        for fn, f in jobs:
            f.set_result(fn())


class FakeRecognizer:
    upper_person_region = staticmethod(FaceRecognizer.upper_person_region)

    def __init__(self):
        self.calls = 0

    def identify(self, roi):
        self.calls += 1
        value = int(np.median(roi[..., 0]))
        if value == 0:
            return FaceObservation(NO_FACE), None
        name = COLOURS.get(value)
        return obs(name), None


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(detector_module.time, "monotonic", c)
    return c


@pytest.fixture
def faces(monkeypatch, clock):
    monkeypatch.setattr(Config, "CONFIDENCE", 0.4)
    monkeypatch.setattr(Config, "FACE_RECOGNITION", True)
    d = DetectorThread(FakeCamera(), FakeVoice())
    d._models = FakeModels()
    d._calibration = None
    d._running = True
    d._active_objects, d._spoken_objects = d._select_active_objects()
    d._face_recognizer = FakeRecognizer()
    d._emotion_pool = SyncPool()
    return d


def show(d, clock, people, dt=0.1):
    """people: [(colour, (x1, y1, x2, y2))]. Paints each person's colour and runs one frame."""
    frame = np.zeros((H, W, 3), np.uint8)
    for colour, (x1, y1, x2, y2) in people:
        frame[int(y1):int(y2), int(x1):int(x2)] = colour
    d.streamer.frame = frame
    d._models.detections = [det("person", *box) for _, box in people]
    clock.t += dt
    d._process_frame(frame, 1, clock())
    return d.get_boxes()


def name_at(boxes, box):
    """Name on the reported box nearest to `box` (boxes are rescaled from the model input)."""
    nearest = min(boxes, key=lambda b: sum(abs(p - q) for p, q in zip(b["coords"], box)))
    assert sum(abs(p - q) for p, q in zip(nearest["coords"], box)) < 12
    return nearest["name_en"]


def test_two_people_on_the_same_side_keep_their_own_names(faces, clock):
    a, b = (220, 50, 300, 400), (330, 50, 410, 400)     # both in the "ahead" third
    for _ in range(8):
        boxes = show(faces, clock, [(50, a), (150, b)], dt=0.3)
    assert name_at(boxes, a) == "Ahmed" and name_at(boxes, b) == "Sara"
    said = faces.voice.texts()
    assert "Ahmed is in front of you" in said and "Sara is in front of you" in said
    assert said.count("Ahmed is in front of you") == 1, "a name is announced once per track"


def test_crossing_people_never_get_each_others_names(faces, clock):
    a, b = [220, 50, 300, 400], [380, 50, 460, 400]
    for _ in range(8):
        show(faces, clock, [(50, a), (150, b)], dt=0.3)
    # Walk through each other: A to the right, B to the left.
    for step in range(16):
        a = [a[0] + 10, a[1], a[2] + 10, a[3]]
        b = [b[0] - 10, b[1], b[2] - 10, b[3]]
        boxes = show(faces, clock, [(50, a), (150, b)], dt=0.3)
        assert name_at(boxes, a) in (None, "Ahmed"), f"step {step}: A was given someone else's name"
        assert name_at(boxes, b) in (None, "Sara"), f"step {step}: B was given someone else's name"
    for _ in range(8):
        boxes = show(faces, clock, [(50, a), (150, b)], dt=0.3)
    assert name_at(boxes, a) == "Ahmed" and name_at(boxes, b) == "Sara", "re-confirmed after crossing"
    assert faces._faces.counters["invalidated_overlap"] > 0


def test_crossing_with_identical_tracker_swap_is_still_safe(faces, clock):
    """Even if the tracker hands A's id to B, the overlap reset means B is not called Ahmed."""
    a, b = (220, 50, 300, 400), (380, 50, 460, 400)
    for _ in range(8):
        show(faces, clock, [(50, a), (150, b)], dt=0.3)
    boxes = show(faces, clock, [(150, (225, 50, 305, 400)), (50, (235, 50, 315, 400))], dt=0.1)
    assert all(bx["name_en"] is None for bx in boxes)


def test_stranger_in_the_place_of_a_recognised_person_is_not_named(faces, clock):
    spot = (280, 50, 360, 400)
    for _ in range(8):
        show(faces, clock, [(50, spot)], dt=0.3)
    assert name_at(show(faces, clock, [(50, spot)]), spot) == "Ahmed"
    show(faces, clock, [], dt=0.7)                      # Ahmed leaves; the id is still kept
    boxes = show(faces, clock, [(250, spot)], dt=0.1)   # a stranger steps into the same box
    assert name_at(boxes, spot) is None
    for _ in range(8):
        boxes = show(faces, clock, [(250, spot)], dt=0.3)
    assert name_at(boxes, spot) is None
    assert sum("Ahmed" in t for t in faces.voice.texts()) == 1, "only the real Ahmed was named"


def test_unknown_person_stays_anonymous(faces, clock):
    spot = (280, 50, 360, 400)
    for _ in range(10):
        boxes = show(faces, clock, [(250, spot)], dt=0.3)
    assert name_at(boxes, spot) is None
    assert faces.voice.texts() == ["Someone is ahead of you"]


def test_late_result_after_the_person_left_is_dropped(faces, clock):
    faces._emotion_pool = HeldPool()
    spot = (280, 50, 360, 400)
    show(faces, clock, [(50, spot)], dt=0.6)
    assert faces._emotion_pool.jobs, "a recognition job was sent"
    for _ in range(3):
        show(faces, clock, [], dt=0.6)                  # the track expires (1 s unseen)
    faces._emotion_pool.release()
    assert faces._faces.counters["stale_track_gone"] == 1
    boxes = show(faces, clock, [(250, spot)], dt=0.1)   # a new person, new track
    assert name_at(boxes, spot) is None


def test_slow_result_is_dropped_by_age(faces, clock):
    faces._emotion_pool = HeldPool()
    spot = (280, 50, 360, 400)
    show(faces, clock, [(50, spot)], dt=0.6)
    clock.t += 5.0                                      # the worker took 5 s
    faces._emotion_pool.release()
    assert faces._faces.counters["stale_age"] == 1


def test_face_work_is_off_with_the_feature_off(faces, clock, monkeypatch):
    monkeypatch.setattr(Config, "FACE_RECOGNITION", False)
    show(faces, clock, [(50, (280, 50, 360, 400))], dt=0.6)
    assert faces._face_recognizer.calls == 0


def test_offline_recognition_needs_no_network(monkeypatch):
    """The recogniser only reads local ONNX files and the local database."""
    import socket

    def no_network(*a, **k):
        raise AssertionError("face recognition tried to use the network")
    monkeypatch.setattr(socket, "socket", no_network)
    r = FaceRecognizer()
    r.identify(np.zeros((120, 120, 3), np.uint8))


def _stub_recognizer(people, probe):
    """A FaceRecognizer with the models replaced: one 80 px face, a fixed probe embedding."""
    r = FaceRecognizer()
    r._loaded = True
    r.find_largest_face = lambda image: np.array([10, 10, 80, 80], np.float32)
    r.aligned_face = lambda image, face: np.zeros((112, 112, 3), np.uint8)

    class _Sf:
        def feature(self, aligned):
            return probe.reshape(1, -1)
    r._recognizer = _Sf()
    r._people = [(en, ar, r._normalise(v.reshape(1, -1))) for en, ar, v in people]
    return r


def _unit(*hot):
    v = np.zeros(128, np.float32)
    for i, w in hot:
        v[i] = w
    return v


def test_two_enrollments_of_the_same_person_are_not_ambiguous():
    probe = _unit((0, 1.0), (1, 0.1))
    r = _stub_recognizer([("Ahmed", "أحمد", _unit((0, 1.0))), ("Ahmed", "أحمد", _unit((0, 1.0), (1, 0.05))),
                          ("Sara", "سارة", _unit((2, 1.0)))], probe)
    observation, _ = r.identify(np.zeros((120, 120, 3), np.uint8))
    assert observation.status == MATCH and observation.name_en == "Ahmed"
    assert observation.second_score is not None and observation.second_score < 0.1   # Sara, not Ahmed again


def test_two_different_people_both_close_are_ambiguous():
    probe = _unit((0, 1.0), (1, 1.0))
    r = _stub_recognizer([("Ahmed", "أحمد", _unit((0, 1.0), (1, 0.95))),
                          ("Omar", "عمر", _unit((0, 0.95), (1, 1.0)))], probe)
    observation, _ = r.identify(np.zeros((120, 120, 3), np.uint8))
    assert observation.status == AMBIGUOUS and observation.name_en is None


def test_face_below_threshold_is_unknown_and_small_face_is_no_face(monkeypatch):
    r = _stub_recognizer([("Ahmed", "أحمد", _unit((0, 1.0)))], _unit((5, 1.0)))
    assert r.identify(np.zeros((120, 120, 3), np.uint8))[0].status == UNKNOWN
    r.find_largest_face = lambda image: np.array([10, 10, 20, 20], np.float32)
    assert r.identify(np.zeros((120, 120, 3), np.uint8))[0].status == NO_FACE


def test_reassign_gap_comes_from_the_configuration(monkeypatch):
    monkeypatch.setattr(Config, "FACE_REASSIGN_GAP", 0.8)
    a = FaceIdentityAssociator(reassign_gap=Config.FACE_REASSIGN_GAP)
    a.observe(1, 0.0)
    a.finish_job(a.begin_job(1, 0.0), FaceObservation(MATCH, "A", "a"), 0.1)
    a.finish_job(a.begin_job(1, 0.6), FaceObservation(MATCH, "A", "a"), 0.7)
    a.observe(1, 0.7)                      # 0.7 s gap: tolerated with 0.8
    assert a.identity(1) == ("A", "a")
    a.observe(1, 1.6)                      # 0.9 s gap: reset
    assert a.identity(1) == (None, None)


# ── Phase 3: evaluation log (off by default) ─────────────────────────────

def test_identity_events_are_reported_for_the_evaluation_log(tmp_path):
    from basira.perception.face_identity import FaceEvalLog
    import json
    assoc = FaceIdentityAssociator(confirm_required=2, confirm_window=3)
    log = FaceEvalLog(tmp_path, clock=lambda: 1000.0)
    assoc.on_event = log
    assoc.observe(7, 0.0)
    mona = FaceObservation(MATCH, "Mona", "منى", score=0.62, second_score=0.2, face_px=80)
    for t in (0.1, 0.2):
        assoc.finish_job(assoc.begin_job(7, t), mona, t + 0.05)
    assoc.finish_job(assoc.begin_job(7, 0.3), FaceObservation(UNKNOWN, score=0.1), 0.35)
    log.flush()
    events = [json.loads(l) for l in log.path.read_text(encoding="utf-8").splitlines()]
    kinds = [e["event"] for e in events]
    assert kinds == ["track_new", "observation", "observation", "confirmed", "observation", "cleared"]
    assert events[3]["name"] == "Mona" and events[5]["reason"] == "contradicted"
    assert all(e["wall"] == 1000.0 for e in events)


def test_a_failing_evaluation_log_never_breaks_recognition():
    assoc = FaceIdentityAssociator()
    assoc.on_event = lambda event: 1 / 0
    assoc.observe(1, 0.0)
    assert assoc.finish_job(assoc.begin_job(1, 0.1), FaceObservation(MATCH, "A", "ا"), 0.15) == "accepted"


def test_the_evaluation_log_is_off_by_default():
    from basira.config import Config
    assert Config.FACE_EVAL_LOG is False


# ── A name is announced only when it was heard ───────────────────────────
# Reported from the Pi: faces were confirmed and the name was never heard, because it counted as
# announced the moment it was queued, whatever the voice engine did with it.

SPOT = (280, 50, 360, 400)


def names_said(d):
    return [t for t in d.voice.texts() if "Ahmed" in t]


def confirm_ahmed(d, clock, outcome="spoken"):
    d.voice.outcome = outcome
    while not names_said(d):
        show(d, clock, [(50, SPOT)], dt=0.3)
        assert clock.t < 1020, "the name was never queued"


@pytest.mark.parametrize("outcome", ["expired", "interrupted", "superseded", "queue_full", "failed", "muted"])
def test_a_name_that_was_not_heard_is_said_again(faces, clock, outcome):
    confirm_ahmed(faces, clock, outcome)
    assert faces._faces.counters["names_not_heard"] == 1
    assert "Ahmed is in front of you" not in [a["text"] for a in faces.recent_alerts], "not logged as said"
    faces.voice.outcome = "spoken"
    for _ in range(10):
        show(faces, clock, [(50, SPOT)], dt=0.3)
    assert len(names_said(faces)) == 2 and faces._faces.counters["names_heard"] == 1
    assert "Ahmed is in front of you" in [a["text"] for a in faces.recent_alerts]


def test_a_name_that_was_heard_is_not_repeated(faces, clock):
    confirm_ahmed(faces, clock)
    for _ in range(20):
        show(faces, clock, [(50, SPOT)], dt=0.3)
    assert names_said(faces) == ["Ahmed is in front of you"]


def test_only_one_attempt_is_under_way_and_retries_slow_down(faces, clock):
    confirm_ahmed(faces, clock, outcome=None)           # queued, outcome not known yet
    for _ in range(20):
        show(faces, clock, [(50, SPOT)], dt=0.3)
    assert len(names_said(faces)) == 1
    faces.voice.outcome = "expired"
    faces.voice.waiting.pop()[1]("expired")
    start, times = clock.t, []
    while clock.t < start + 20:
        before = len(names_said(faces))
        show(faces, clock, [(50, SPOT)], dt=0.1)
        if len(names_said(faces)) > before:
            times.append(clock.t)
    gaps = [round(b - a, 1) for a, b in zip([start] + times, times)]
    assert gaps[0] >= 1.0 and gaps == sorted(gaps) and 4.0 <= gaps[-1] <= 4.3


def test_no_retry_after_the_person_left_or_is_someone_else(faces, clock):
    confirm_ahmed(faces, clock, outcome=None)
    _, done, valid = faces.voice.waiting.pop()
    assert valid()
    show(faces, clock, [], dt=0.7)                      # gone
    assert not valid(), "the voice engine drops the sentence before playing it"
    done("invalid")
    for _ in range(12):
        show(faces, clock, [(250, SPOT)], dt=0.3)       # a stranger stands there now
    assert len(names_said(faces)) == 1


def test_overlapping_people_cancel_a_waiting_name(faces, clock):
    """Both identities are dropped when two people cross; a name still waiting must not be spoken."""
    confirm_ahmed(faces, clock, outcome=None)
    _, done, valid = faces.voice.waiting.pop()
    faces.voice.outcome = "spoken"
    show(faces, clock, [(50, SPOT), (150, (300, 50, 380, 400))], dt=0.1)
    assert not valid()
    done("spoken")                                      # too late to stop: it changes nothing else
    boxes = show(faces, clock, [(50, SPOT), (150, (300, 50, 380, 400))], dt=0.1)
    assert all(b["name_en"] is None for b in boxes)


def test_a_retracked_person_is_still_named(faces, clock):
    """A short loss of the box gives a new track that inherits the alert policy's "already
    announced"; the name must not be lost with it."""
    for _ in range(2):
        show(faces, clock, [(0, SPOT)], dt=0.3)         # no face visible: announced as someone
    assert faces.voice.texts() == ["Someone is ahead of you"]
    show(faces, clock, [], dt=1.1)
    for _ in range(6):
        show(faces, clock, [(50, SPOT)], dt=0.3)
    assert names_said(faces) == ["Ahmed is in front of you"]


def test_a_name_never_has_the_priority_of_a_warning(faces, clock):
    confirm_ahmed(faces, clock)
    assert [p for en, _, p in faces.voice.said if "Ahmed" in en] == ["medium"]


def test_one_person_heard_on_one_track_is_not_named_again_on_the_next():
    a = make()
    for track in (1, 2):
        a.observe(track, 0.0)
        for t in (0.0, 0.4):
            a.observe(track, t)
            a.finish_job(a.begin_job(track, t), obs(AHMED), t + 0.1)
    first = a.begin_announcement(1, 1.0)
    assert first and a.begin_announcement(2, 1.0) is None, "the same name is being said"
    a.finish_announcement(first, True, 1.5)
    assert a.begin_announcement(2, 2.0) is None
    assert a.begin_announcement(2, 40.0) is None, "heard for this track too"


def test_an_attempt_whose_outcome_is_lost_does_not_silence_the_name_for_ever():
    a = make()
    for t in (0.0, 0.6):
        a.finish_job(a.begin_job(1, t), obs(AHMED), t + 0.1)
    assert a.begin_announcement(1, 1.0)
    assert a.begin_announcement(1, 5.0) is None
    assert a.begin_announcement(1, 1.0 + a.ANNOUNCE_LOST + 0.1)


def test_an_unconfirmed_or_unknown_face_is_never_announced():
    a = make()
    assert a.begin_announcement(1, 0.0) is None
    a.finish_job(a.begin_job(1, 0.0), obs(AHMED), 0.1)
    assert a.begin_announcement(1, 0.2) is None, "one recognition is not a confirmation"
    b = make()
    for t in (0.0, 0.6, 1.2):
        b.finish_job(b.begin_job(1, t), obs(None), t + 0.1)
    assert b.begin_announcement(1, 2.0) is None


def test_the_evaluation_log_never_writes_on_the_callers_thread(tmp_path, monkeypatch):
    import threading
    from basira.perception.face_identity import FaceEvalLog
    release, writers = threading.Event(), []

    def slow_card(self, events):
        writers.append(threading.current_thread().name)
        release.wait(5)
    monkeypatch.setattr(FaceEvalLog, "_append", slow_card)
    log = FaceEvalLog(tmp_path, max_waiting=5)
    started = time.perf_counter()
    for i in range(50):
        log({"event": "x", "i": i})
    assert time.perf_counter() - started < 0.5 and log.dropped >= 40
    release.set()
    log.flush()
    assert set(writers) == {"face-eval-log"}
