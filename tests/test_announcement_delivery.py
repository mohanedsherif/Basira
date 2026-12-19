"""An obstacle announcement counts as said only when it was heard to the end.

Through the real detector with a fake clock: what the voice engine reports about each sentence is
scripted, and the tests assert what the wearer would hear next. The last ones use the real voice
engine. A retry must be a new decision on a fresh frame, never a replay.
"""

import time

import pytest

from basira.config import Config
from basira.speech import voice as voice_module
from test_alert_policy import DANGER_PERSON, person, person_box, scale, secs, walk
from test_detection_sequences import FRAME, growing, run  # noqa: F401  (fixture)
from test_detector_logic import H, W, det
from test_depth_freshness import d as depth_detector, obstacle_said, result, run as run_depth  # noqa: F401
from test_voice_pipeline import ScriptedPlayer, engine, wait_for  # noqa: F401  (fixture)

AHEAD = "Someone is ahead of you"
LEFT = "Someone is to your left"
APPROACHING = "Caution! Person approaching ahead"
NOT_HEARD = {"interrupted": "interrupted", "expired": "expired", "superseded": "discarded",
             "queue_full": "discarded", "failed": "discarded", "muted": "discarded"}


def entry(run):
    return run.detector.recent_alerts[-1]


def delivery(run):
    return run.detector.diagnostics()["alert_policy"]["delivery"]


def finish(run, outcome, index=0):
    """The voice engine reports the outcome of a sentence that was still on its way."""
    _, on_done, _ = run.detector.voice.waiting.pop(index)
    run.detector.voice.starts.pop(index)
    on_done(outcome)


# ── The life of one announcement ─────────────────────────────

def test_queued_started_and_completed_are_told_apart(run):
    voice = run.detector.voice
    voice.outcome = None
    run([[person()]] * 3)
    assert (entry(run)["status"], entry(run)["outcome"]) == ("queued", None)
    voice.starts[0]()
    run([[person()]])
    assert entry(run)["status"] == "started"
    finish(run, "spoken")
    run([[person()]] * secs(30))
    assert (entry(run)["status"], entry(run)["outcome"], entry(run)["attempts"]) == ("completed", "spoken", 1)
    assert voice.texts() == [AHEAD], "heard once, and nothing changed since"
    assert delivery(run) == {"queued": 1, "started": 1, "completed": 1}


@pytest.mark.parametrize("outcome, status", NOT_HEARD.items())
def test_an_announcement_that_was_not_heard_is_said_again_once(run, outcome, status):
    voice = run.detector.voice
    voice.outcome = outcome
    run([[person()]])
    assert (entry(run)["status"], entry(run)["outcome"]) == (status, outcome)
    voice.outcome = "spoken"
    assert run([[person()]] * secs(0.9)) == [AHEAD], "not before the pause is over"
    assert run([[person()]] * secs(30)) == [AHEAD, AHEAD]
    assert len(run.detector.recent_alerts) == 1, "one alert, two attempts"
    assert (entry(run)["status"], entry(run)["attempts"]) == ("completed", 2)
    assert delivery(run)["retries"] == 1


def test_discarded_announcements_keep_their_reason(run):
    run.detector.voice.outcome = "queue_full"
    run([[person()]])
    assert run.detector.diagnostics()["alert_policy"]["discarded"] == {"queue_full": 1}


# ── Only while the object is present, the frame fresh, the alert relevant ──

def test_an_object_that_left_is_not_announced_again(run):
    run.detector.voice.outcome = "expired"
    run([[person()]])
    run.detector.voice.outcome = "spoken"
    assert run([[]] * secs(20)) == [AHEAD]


def test_old_frames_never_cause_a_retry(run):
    d = run.detector
    d.voice.outcome = "expired"
    run([[person()]])
    d.voice.outcome = "spoken"
    d._models.detections = [person()]
    for i in range(secs(5)):
        d._process_frame(d.streamer.frame, 100 + i, run.clock.now - Config.MAX_FRAME_AGE - 0.1)
        run.clock.now += FRAME
    assert d.voice.texts() == [AHEAD]
    assert run([[person()]]) == [AHEAD, AHEAD], "the first fresh frame may say it"


def test_the_retry_describes_the_object_as_it_is_now(run):
    run.detector.voice.outcome = "expired"
    run([[person(cx=70)]])
    run.detector.voice.outcome = "spoken"
    said = run(walk(70, W / 2) + [[person()]] * secs(20))
    assert said == [LEFT, AHEAD], "the old position is never repeated"


def test_a_change_that_was_not_heard_is_dropped_when_it_is_undone(run):
    """Heard "left"; "ahead" was lost, and the person is back on the left: nothing new to say."""
    run([[person(cx=70)]] * secs(1))
    run.detector.voice.outcome = "expired"
    said = run(walk(70, 270))
    assert said == [LEFT, AHEAD]
    run.detector.voice.outcome = "spoken"
    assert run(walk(270, 70) + [[person(cx=70)]] * secs(10)) == [LEFT, AHEAD]


# ── No excessive repetition ──────────────────────────────────

def test_attempts_slow_down_when_nothing_gets_through(run):
    run.detector.voice.outcome = "queue_full"
    said = run([[person()]] * secs(60))
    assert 12 <= len(said) <= 18, "1, 2, then every 4 seconds"
    assert len(run.detector.recent_alerts) == 1 and entry(run)["attempts"] == len(said)


def test_a_sentence_cut_off_again_and_again_is_given_up(run):
    run.detector.voice.outcome = "interrupted"
    assert run([[person()]] * secs(60)) == [AHEAD] * 3
    assert run.detector._policy.events["gave_up_interrupted"] == 1


def test_nothing_is_queued_twice_while_the_first_is_on_its_way(run):
    run.detector.voice.outcome = None
    assert run([[person(share=0.45)]] * secs(10)) == [DANGER_PERSON]


def refuse_duplicates(voice, monkeypatch):
    """Like the real engine: a sentence that is already waiting is refused from inside say()."""
    say = voice.say

    def wrapped(en, ar=None, priority="medium", on_done=None, valid=None, on_start=None, preempt=False):
        if any(en == text for text, _, _ in voice.waiting):
            voice.said.append((en, ar, priority))
            return on_done("duplicate")
        return say(en, ar, priority, on_done, valid, on_start)
    monkeypatch.setattr(voice, "say", wrapped)


def test_one_sentence_serves_two_objects(run, monkeypatch):
    """Two people ahead at once: the second sentence is the first one's twin in the queue."""
    voice, pair = run.detector.voice, [person(cx=W / 2 - 60), person(cx=W / 2 + 60, share=0.02)]
    refuse_duplicates(voice, monkeypatch)
    voice.outcome = None
    run([pair])
    run([pair] * 3)
    assert [a["status"] for a in run.detector.recent_alerts] == ["queued", "queued"]
    finish(run, "spoken")
    assert run([pair] * secs(20)) == [AHEAD, AHEAD]
    assert [a["status"] for a in run.detector.recent_alerts] == ["completed", "completed"]


def test_when_the_shared_sentence_is_lost_the_remaining_object_still_gets_it(run, monkeypatch):
    voice = run.detector.voice
    refuse_duplicates(voice, monkeypatch)
    first, second = person(cx=W / 2 - 60), person(cx=W / 2 + 60, share=0.02)
    voice.outcome = None
    run([[first, second]])
    run([[second]])                       # the first one walks off
    finish(run, "expired")
    voice.outcome = "spoken"
    assert run([[second]] * secs(20)) == [AHEAD, AHEAD, AHEAD]
    assert run.detector.recent_alerts[-1]["attempts"] == 2


def test_details_follow_only_an_object_that_was_heard(run, monkeypatch):
    from basira.perception import detector as detector_module
    monkeypatch.setattr(Config, "COLOR_DETECTION", True)
    monkeypatch.setattr(Config, "COLOR_DESCRIBE_OBJECTS", {"car"})
    monkeypatch.setattr(detector_module, "get_dominant_color", lambda *a: ("red", "أحمر"))
    car = det("car", 280, 150, 360, 230)
    run.detector.voice.outcome = "superseded"
    assert run([[car]] * 3) == ["Warning, car, ahead"]
    run.detector.voice.outcome = "spoken"
    assert run([[car]] * secs(10)) == ["Warning, car, ahead", "Warning, car, ahead", "It's red"]


# ── Danger warnings ──────────────────────────────────────────

def test_a_lost_danger_warning_is_repeated_at_danger_priority_without_slowing_down(run):
    voice = run.detector.voice
    voice.outcome = "expired"
    run([[person(share=0.45)]] * secs(8))
    assert 7 <= len(voice.said) <= 9 and {p for _, _, p in voice.said} == {"danger"}
    before = len(voice.said)
    voice.outcome = "spoken"
    run([[person(share=0.45)]] * secs(30))
    assert len(voice.said) == before + 1, "heard once, then silent"


def test_a_lost_danger_warning_is_not_repeated_once_the_person_stepped_back(run):
    run.detector.voice.outcome = "expired"
    run([[person(share=0.45)]])
    run.detector.voice.outcome = "spoken"
    said = run(scale(0.45, 0.10, 6) + [[person(share=0.10)]] * secs(10))
    assert said == [DANGER_PERSON, AHEAD], "the person was never heard of, so the description is due"


def test_a_lost_escalation_is_repeated(run):
    run([[person(share=0.32)]] * secs(3))
    run.detector.voice.outcome = "expired"
    run([[person(share=0.55)]] * 4)
    run.detector.voice.outcome = "spoken"
    assert run([[person(share=0.55)]] * secs(20)) == [DANGER_PERSON] * 3


def test_a_lost_approach_warning_is_repeated_only_while_still_approaching(run):
    run.detector.voice.outcome = "expired"
    frames = growing("person", 20, 0.03, 0.28)
    while APPROACHING not in run([frames.pop(0)]):
        pass
    run.detector.voice.outcome = "spoken"
    said = run(frames)
    assert said.count(APPROACHING) == 2 and said[-1] == APPROACHING


def test_a_lost_approach_warning_is_dropped_when_the_approach_ended(run):
    run.detector.voice.outcome = "expired"
    frames = growing("person", 12, 0.03, 0.25)
    last = None
    while APPROACHING not in run.detector.voice.texts():
        last = frames.pop(0)
        run([last])
    run.detector.voice.outcome = "spoken"
    said = run([last] * secs(10))
    assert said.count(APPROACHING) == 1
    assert said[-1] == AHEAD, "still there, so it is described"


# ── Asked right before playback: is it still true? ───────────

def queued(run, frames):
    run.detector.voice.outcome = None
    run(frames)
    return run.detector.voice.waiting[-1][2]


def test_a_queued_description_is_dropped_when_it_is_no_longer_true(run):
    valid = queued(run, [[person(cx=70)]])
    assert valid()
    run(walk(70, W / 2))
    assert not valid(), "the person is ahead now"


def test_a_queued_description_is_dropped_when_detection_stalls(run):
    valid = queued(run, [[person()]])
    run.clock.now += Config.MAX_FRAME_AGE + 0.1
    assert not valid()


def test_presence_is_judged_by_when_the_frame_was_captured(run):
    valid = queued(run, [[person()]])
    d = run.detector
    run.clock.now += 5
    d._process_frame(d.streamer.frame, 50, run.clock.now - 3)
    assert not valid(), "a frame processed now but captured 3 s ago proves nothing"


def test_a_dropped_description_is_replaced_at_once(run):
    queued(run, [[person()]])
    finish(run, "invalid")
    run.detector.voice.outcome = "spoken"
    assert run([[person()]] * 2) == [AHEAD, AHEAD]


def test_a_first_danger_warning_survives_a_lost_detection(run):
    """Something that fills the view is easily lost by the detector: no reason to stay silent."""
    valid = queued(run, [[person(share=0.45)]])
    run([[]] * secs(2))
    assert valid()


def test_a_danger_warning_is_dropped_when_the_object_is_seen_to_be_away(run):
    valid = queued(run, [[person(share=0.45)]])
    run(scale(0.45, 0.10, 6) + [[person(share=0.10)]] * secs(1.5))
    assert not valid()


def test_a_repeated_danger_warning_needs_a_fresh_sighting(run):
    run.detector.voice.outcome = "expired"
    run([[person(share=0.45)]])
    valid = queued(run, [[person(share=0.45)]] * secs(1.3))
    assert valid()
    run.clock.now += Config.MAX_FRAME_AGE + 0.1
    assert not valid()


def test_an_approach_warning_gives_way_to_the_danger_warning(run):
    frames, voice = growing("person", 12, 0.03, 0.45) + [[person(share=0.45)]] * 5, run.detector.voice
    voice.outcome = None
    run(frames)
    valid = {text: check for text, _, check in voice.waiting}
    assert valid[DANGER_PERSON]() and not valid[APPROACHING]()


# ── Late news, names, the depth obstacle, the old rules ──────

def test_news_about_a_replaced_sentence_changes_nothing(run):
    run.detector.voice.outcome = None
    run([[person(cx=70)]] * 3 + walk(70, W / 2))
    assert run.detector.voice.texts() == [LEFT, AHEAD]
    finish(run, "spoken", 1)
    finish(run, "expired", 0)
    run.detector.voice.outcome = "spoken"
    assert run([[person()]] * secs(20)) == [LEFT, AHEAD]


def test_a_name_that_was_heard_replaces_the_lost_description(run, monkeypatch):
    monkeypatch.setattr(Config, "FACE_RECOGNITION", True)
    monkeypatch.setattr(run.detector, "_submit_face", lambda *a: None)
    run.detector.voice.outcome = "expired"
    run([[person()]])
    run.detector.voice.outcome = "spoken"
    faces = run.detector._faces
    track = run.detector.get_boxes()[0]["track_id"]
    faces._tracks[track].confirmed = ("Ahmed", "أحمد")
    assert run([[person()]] * secs(20)) == [AHEAD, "Ahmed is in front of you"]


def test_a_lost_depth_obstacle_is_said_again_by_the_next_map_only(depth_detector, monkeypatch):
    d = depth_detector
    monkeypatch.setattr(Config, "ALERT_RETRY_SECONDS", 0.2)
    d.voice.outcome = "expired"
    d._depth_result = result(time.monotonic(), frame_id=1)
    run_depth(d)
    d.voice.outcome = "spoken"
    time.sleep(0.25)
    run_depth(d)
    assert len(obstacle_said(d)) == 1, "the same map is never used twice"
    d._depth_result = result(time.monotonic(), frame_id=2)
    run_depth(d)
    assert len(obstacle_said(d)) == 2
    d._depth_result = result(time.monotonic(), frame_id=3)
    run_depth(d)
    assert len(obstacle_said(d)) == 2, "heard: the normal pause applies"


def test_the_old_timer_rules_do_not_retry(run, monkeypatch):
    monkeypatch.setattr(Config, "EVENT_ALERTS", False)
    run.detector.voice.outcome = "expired"
    assert run([[person()]] * secs(5)) == [AHEAD]
    assert entry(run)["status"] == "expired", "but the list says what happened"


# ── With the real voice engine ───────────────────────────────

def test_start_is_reported_once_and_before_the_end(engine, monkeypatch):
    monkeypatch.setattr(Config, "LANGUAGE", "both")
    engine._player = ScriptedPlayer(duration=0.05)
    engine.start()
    events = []
    engine.say("one", "واحد", "medium", on_done=events.append, on_start=lambda: events.append("started"))
    assert wait_for(lambda: "spoken" in events)
    assert events == ["started", "spoken"]


def test_a_sentence_that_is_never_played_is_never_started(engine, monkeypatch):
    monkeypatch.setattr(Config, "SPEECH_TTL", 0.0)
    events = []
    engine.say("one", None, "medium", on_done=events.append, on_start=lambda: events.append("started"))
    time.sleep(0.02)
    engine.start()
    assert wait_for(lambda: events == ["expired"])


def test_a_clock_correction_does_not_revive_an_old_warning(engine, monkeypatch):
    """The Pi has no battery clock: the time can jump back when it reaches the network."""
    monkeypatch.setattr(Config, "SPEECH_TTL", 0.05)
    outcomes = []
    engine.say("Chair, ahead", None, "medium", on_done=outcomes.append)
    engine._queue.queue[0][2].queued_at += 3600
    time.sleep(0.1)
    engine.start()
    assert wait_for(lambda: outcomes == ["expired"])


def test_a_danger_warning_cuts_in_and_the_lost_sentence_follows(engine, monkeypatch):
    from basira.perception.detector import DetectorThread
    from test_detector_logic import FakeCamera, FakeModels
    monkeypatch.setattr(Config, "CONFIDENCE", 0.4)
    monkeypatch.setattr(Config, "ALERT_RETRY_SECONDS", 0.3)
    engine._player = ScriptedPlayer(duration=0.4)
    engine.start()
    d = DetectorThread(FakeCamera(), engine)
    d._models, d._calibration, d._running = FakeModels(), None, True
    d._active_objects, d._spoken_objects = d._select_active_objects()
    chair = det("chair", 540, 100, 630, 200)
    close_car = det("car", *person_box(W / 4, 0.40, H / 2))
    slowest, frame = 0.0, 0

    def show(*dets, until):
        nonlocal slowest, frame
        deadline = time.monotonic() + 6
        while not until() and time.monotonic() < deadline:
            frame += 1
            d._models.detections = list(dets)
            t = time.monotonic()
            d._process_frame(d.streamer.frame, frame, t)
            slowest = max(slowest, time.monotonic() - t)
            time.sleep(0.02)
        assert until(), [dict(a) for a in d.recent_alerts]

    def status(label):
        return [a["status"] for a in d.recent_alerts if a["label"] == label]
    show(chair, until=lambda: status("chair") == ["started"])
    show(chair, close_car, until=lambda: status("chair") == ["interrupted"])
    show(chair, close_car, until=lambda: status("car") == ["completed"])
    show(chair, close_car, until=lambda: status("chair") == ["completed"])
    said = list(engine.spoken_log)
    assert said == ["Chair, on your right", "Danger! Car is very close, stop immediately", "Chair, on your right"]
    assert slowest < 0.3, "the detector never waited for a sentence (0.4 s each)"


class Street:
    """The real detector and voice engine on a real clock, with sentences of `length` seconds."""

    def __init__(self, engine, length):
        from basira.perception.detector import DetectorThread
        from test_detector_logic import FakeCamera, FakeModels
        engine._player = ScriptedPlayer(duration=length)
        engine.start()
        self.engine, self.frame, self.deepest, self.slowest = engine, 0, 0, 0.0
        self.d = DetectorThread(FakeCamera(), engine)
        self.d._models, self.d._calibration, self.d._running = FakeModels(), None, True
        self.d._active_objects, self.d._spoken_objects = self.d._select_active_objects()

    def show(self, dets, seconds, until=lambda: False):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline and not until():
            self.frame += 1
            self.d._models.detections = list(dets)
            t = time.monotonic()
            self.d._process_frame(self.d.streamer.frame, self.frame, t)
            self.slowest = max(self.slowest, time.monotonic() - t)
            self.deepest = max(self.deepest, len(self.engine._in_queue))
            time.sleep(0.02)

    def heard(self):
        return list(self.engine.spoken_log)


@pytest.fixture
def street(engine, monkeypatch):
    monkeypatch.setattr(Config, "CONFIDENCE", 0.4)
    monkeypatch.setattr(Config, "ALERT_RETRY_SECONDS", 0.2)
    return lambda length: Street(engine, length)


def longest_queue(labels):
    """Sentences at danger priority (vehicles, even far away) skip the queue limit, as before: at most
    one per sentence. Then the limit for the rest, one in hand, and the single repeated one."""
    return sum(Config.OBJECTS[label][0] == "danger" for label in set(labels)) + voice_module.MAX_QUEUE_SIZE + 2


CROWD = [(label, 10 + 78 * i, y) for y in (40, 260)
         for i, label in enumerate(("car", "truck", "bus", "bicycle", "motorcycle", "dog", "chair", "bench"))]


def test_a_crowded_scene_is_said_once_and_the_queue_stays_short(street, monkeypatch):
    """16 objects at once and room for two waiting sentences: the rest must not pile up."""
    monkeypatch.setattr(Config, "SPEECH_TTL", 0.4)
    s = street(0.08)
    crowd = [det(label, x, y, x + 60, y + 90) for label, x, y in CROWD]
    labels = {label for label, _, _ in CROWD if label in s.d._spoken_objects}
    assert len(labels) >= 6
    calm = [det(label, x, y, x + 60, y + 90) for label, x, y in CROWD if Config.OBJECTS[label][0] != "danger"]
    s.show(calm, 1.0)
    assert s.deepest <= voice_module.MAX_QUEUE_SIZE + 1
    s.show(crowd, 15, until=lambda: all(a["status"] == "completed" for a in s.d.recent_alerts)
           and len(s.d.recent_alerts) >= len(labels))
    assert {a["label"] for a in s.d.recent_alerts if a["status"] == "completed"} == labels
    before = s.heard()
    s.show(crowd, 1.5)
    assert s.heard() == before, "nothing changed: silence"
    assert max(before.count(t) for t in before) <= 2, "at most one per object"
    assert len(s.d._in_flight) == 0 and len(s.d._outcomes) == 0


def test_many_danger_warnings_are_bounded_and_each_is_heard_once(street, monkeypatch):
    """Danger warnings skip the queue limit, so only one per sentence may be waiting."""
    monkeypatch.setattr(Config, "DANGER_TTL", 0.5)
    s = street(0.2)
    kinds = ("car", "truck", "bus", "motorcycle", "dog")
    close = [det(label, i, i, 440 + i * 40, 440 + i * 8) for i, label in enumerate(kinds)]
    for one in range(len(close) - 1):      # different shapes, so they are not one object seen as several
        close[one + 1] = det(kinds[one + 1], 120 * (one % 2), 0, 120 * (one % 2) + 330 + 50 * one, 479)
    s.show(close, 12, until=lambda: s.d.recent_alerts
           and all(a["status"] == "completed" for a in s.d.recent_alerts if a["priority"] == "danger"))
    warned = [t for t in s.heard() if t.startswith("Danger!")]
    assert len(warned) >= 2 and len(warned) == len(set(warned)), warned
    assert s.deepest <= len(kinds) + voice_module.MAX_QUEUE_SIZE
    s.show(close, 1.0)
    assert [t for t in s.heard() if t.startswith("Danger!")] == warned


def test_a_dead_speaker_does_not_build_up_a_backlog(street):
    s = street(0.0)
    s.engine._player.result = "failed"
    crowd = [det(label, x, y, x + 60, y + 90) for label, x, y in CROWD]
    s.show(crowd, 3.0)
    assert s.deepest <= longest_queue(label for label, _, _ in CROWD) * 2, "two sides at most"
    assert s.slowest < 0.3
    assert len(s.d.recent_alerts) <= len(crowd), "one entry per object, however many attempts"
    assert len(s.d._in_flight) <= s.deepest + 1


def test_mute_keeps_danger_and_unmute_describes_only_what_is_still_there(street):
    s = street(0.03)
    s.engine.mute()
    chair, car = det("chair", 540, 100, 630, 200), det("bed", 280, 150, 360, 230)
    s.show([chair, car], 0.8)
    close = det("person", *person_box(W / 4, 0.40, H / 2))
    s.show([chair, close], 0.6)            # the bed has gone
    assert [t for t in s.heard() if "muted" not in t] == ["Danger! Person is very close, stop immediately"]
    assert {a["outcome"] for a in s.d.recent_alerts if a["label"] in ("chair", "bed")} == {"muted"}
    s.engine.unmute()
    s.show([chair, close], 5.0, until=lambda: "Chair, on your right" in s.heard())
    s.show([chair, close], 1.0)
    after = s.heard()[s.heard().index("Voice on") + 1:]
    assert after == ["Chair, on your right"], "once, and nothing about the bed"


def test_only_one_repeated_description_is_on_its_way_at_a_time(run):
    voice = run.detector.voice
    chairs = [det(label, x, 100, x + 80, 200) for label, x in (("chair", 20), ("bed", 280), ("couch", 540))]
    voice.outcome = "queue_full"
    run([chairs])
    voice.outcome, before = None, len(voice.said)
    run([chairs] * secs(3))
    assert len(voice.said) == before + 1, "the others wait for this one"
    finish(run, "spoken")
    run([chairs] * 2)
    assert len(voice.said) == before + 2
    run([chairs] * secs(20))
    assert len(voice.said) == before + 3, "no outcome for 15 s: it no longer holds the last one back"


def test_stop_immediately_does_not_wait_behind_descriptions_of_vehicles(run):
    """"Warning, car, ahead" has danger priority too, and the voice plays equals in order."""
    voice = run.detector.voice
    voice.outcome = None
    far = [det("car", 20, 100, 100, 180), det("truck", 540, 100, 620, 180)]
    close = person(cx=W / 2, share=0.45)
    run([far])
    run([far + [close]])
    valid = {text: check for text, _, check in voice.waiting}
    assert valid[DANGER_PERSON]()
    assert not valid["Warning, car, on your left"]() and not valid["Warning, truck, on your right"]()
    danger = [text for text, _, _ in voice.waiting].index(DANGER_PERSON)
    voice.starts[danger]()
    run([far + [close]])
    assert valid["Warning, car, on your left"](), "once it is audible, they may follow"


def test_the_pause_of_a_photo_capture_loses_and_repeats_nothing(run):
    """Cloud OCR stops live frames for about 2 s: long enough for the tracker to forget everyone."""
    heard, lost = person(cx=70), det("car", 280, 150, 360, 230)
    run([[heard]] * secs(1))
    valid = queued(run, [[heard, lost]])
    run.clock.now += 2.0
    assert not valid(), "nothing has been seen since the capture began"
    finish(run, "invalid")
    run.detector.voice.outcome = "spoken"
    said = run([[heard, lost]] * secs(20))
    assert said == [LEFT, "Warning, car, ahead", "Warning, car, ahead"], "the car again, the person not"


def test_every_outcome_has_one_status():
    v = voice_module
    assert {o: v.delivery_status(o) for o in (v.SPOKEN, v.INTERRUPTED, v.EXPIRED, v.SUPERSEDED, v.QUEUE_FULL,
                                              v.DUPLICATE, v.MUTED, v.INVALID, v.FAILED)} == {
        "spoken": "completed", "interrupted": "interrupted", "expired": "expired", "superseded": "discarded",
        "queue_full": "discarded", "duplicate": "discarded", "muted": "discarded", "invalid": "discarded",
        "failed": "discarded"}


# ── Final validation: the missed name and the bound on urgent delay ───────────
# (audit_reports/RELEASE_CANDIDATE_INTEGRATION.md, "Final validation")

def _record_starts(engine):
    starts, real = [], engine._play_item
    def spy(item):
        starts.append((time.monotonic(), item.text))
        real(item)
    engine._play_item = spy
    return starts


def test_a_name_queued_behind_a_long_danger_warning_expires_rather_than_playing_late(engine, monkeypatch):
    """What happened to the one name per run that was not heard: "Danger! ... stop immediately" (2.8 s
    on Piper) played first, the name outlived SPEECH_TTL and was dropped as stale. The face associator
    then says it again (test_face_identity: test_a_name_that_was_not_heard_is_said_again[expired])."""
    monkeypatch.setattr(Config, "SPEECH_TTL", 0.3)
    engine._player = ScriptedPlayer(duration=0.6)
    engine.start()
    outcomes = {}
    engine.say("Danger! Car is very close, stop immediately", None, "danger",
               on_done=lambda o: outcomes.setdefault("danger", o))
    assert wait_for(lambda: engine._playing_priority == 0)
    engine.say("Ahmed is on your left", None, "medium", on_done=lambda o: outcomes.setdefault("name", o))
    assert wait_for(lambda: len(outcomes) == 2)
    assert outcomes == {"danger": "spoken", "name": "expired"}
    assert list(engine.spoken_log) == ["Danger! Car is very close, stop immediately"]


def test_stop_immediately_cuts_off_a_playing_vehicle_description(street):
    """Vehicle descriptions have danger priority too; Piper says the longest in 3.9 s ("Warning,
    motorcycle, on your left, 4.5 meters"). A close-range warning cuts it off instead of waiting, and
    nothing queued behind it plays first."""
    length = 3.0
    s = street(length)
    starts = _record_starts(s.engine)
    far = [det("car", 20, 100, 100, 180), det("truck", 540, 100, 620, 180), det("bus", 280, 60, 360, 120)]
    s.show(far, 5, until=lambda: len(starts) >= 1)
    first = starts[0][1]
    time.sleep(0.2)                                # well into the description
    close_car = det("car", *person_box(W / 2, 0.45))
    shown = time.monotonic()
    s.show(far + [close_car], 5, until=lambda: any(t.startswith("Danger!") for _, t in starts))
    danger_at = next(t for t, text in starts if text.startswith("Danger!"))
    assert [text for _, text in starts][1].startswith("Danger!"), f"nothing may play before it: {starts}"
    assert danger_at - shown < 0.4, f"waited {danger_at - shown:.2f} s"
    assert s.engine._player.interrupted, "the description was cut off"
    entries = {a["text"]: a["status"] for a in s.d.recent_alerts}
    assert entries.get(first) in ("interrupted", "queued", "started", "completed"), entries
    assert s.slowest < 0.3


@pytest.mark.parametrize("playing, kwargs", [
    ("Danger! Person is very close, stop immediately", {"priority": "danger", "preempt": True}),
    ("Emergency alert saved, still trying to send", {"priority": "danger"}),
    ("A long line of text read from a sign", {"reading": True}),
])
def test_a_stop_warning_never_cuts_off_another_stop_warning_an_sos_message_or_a_reading(engine, playing, kwargs):
    from basira.speech import phrases as P
    if playing.startswith("Emergency"):
        playing = P.SOS_STILL_TRYING[0]
    engine._player = ScriptedPlayer(duration=0.5)
    engine.start()
    outcomes = {}
    if kwargs.get("reading"):
        engine.read_aloud(playing)
    else:
        engine.say(playing, None, kwargs["priority"], on_done=lambda o: outcomes.setdefault("first", o),
                   preempt=kwargs.get("preempt", False))
    assert wait_for(lambda: engine._playing_item is not None)
    engine.say("Danger! Car is very close, stop immediately", None, "danger",
               on_done=lambda o: outcomes.setdefault("stop", o), preempt=True)
    assert wait_for(lambda: "stop" in outcomes)
    if kwargs.get("reading"):
        # A reading is lower priority: any danger alert already cut it off before this change.
        assert engine._player.interrupted
    else:
        assert not engine._player.interrupted and outcomes["first"] == "spoken"
    assert outcomes["stop"] == "spoken"


def test_without_the_flag_an_equal_danger_sentence_is_still_not_cut_off(engine):
    engine._player = ScriptedPlayer(duration=0.4)
    engine.start()
    outcomes = {}
    engine.say("Warning, car, ahead", None, "danger", on_done=lambda o: outcomes.setdefault("car", o))
    assert wait_for(lambda: engine._playing_item is not None)
    engine.say("Warning, truck, on your right", None, "danger", on_done=lambda o: outcomes.setdefault("truck", o))
    assert wait_for(lambda: len(outcomes) == 2)
    assert outcomes == {"car": "spoken", "truck": "spoken"} and not engine._player.interrupted


def test_only_a_danger_sentence_can_carry_the_cut_in_flag(engine):
    engine._player = ScriptedPlayer(duration=0.4)
    engine.start()
    outcomes = {}
    engine.say("Warning, car, ahead", None, "danger", on_done=lambda o: outcomes.setdefault("car", o))
    assert wait_for(lambda: engine._playing_item is not None)
    engine.say("Chair, ahead", None, "medium", on_done=lambda o: outcomes.setdefault("chair", o), preempt=True)
    assert wait_for(lambda: "car" in outcomes)
    assert outcomes["car"] == "spoken" and not engine._player.interrupted


def test_an_urgent_warning_never_plays_later_than_its_expiry_and_is_said_again_when_still_true(street, monkeypatch):
    """The hard bound: a danger sentence older than DANGER_TTL is dropped, never played late; the
    close-range rule then says it again on a fresh sighting (no stale replay)."""
    monkeypatch.setattr(Config, "DANGER_TTL", 0.5)
    s = street(1.2)                               # every sentence outlasts the expiry
    starts = _record_starts(s.engine)
    queued = {}
    real_enqueue = s.engine._enqueue
    def enqueue(item):
        queued.setdefault(item.text, []).append(time.monotonic())
        return real_enqueue(item)
    s.engine._enqueue = enqueue
    far = [det("car", 20, 100, 100, 180), det("truck", 540, 100, 620, 180)]
    s.show(far, 5, until=lambda: len(starts) >= 1)
    s.show(far + [det("car", *person_box(W / 2, 0.45))], 8,
           until=lambda: any(t.startswith("Danger!") for _, t in starts))
    for at, text in starts:
        assert any(0 <= at - q <= 0.5 + 0.1 for q in queued.get(text, [])), f"{text!r} played stale"
    assert any(t.startswith("Danger!") for _, t in starts)
