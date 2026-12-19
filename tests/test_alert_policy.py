"""Event-based alerts (perception/alert_policy.py) through the real detector, fake clock.

Test ids follow audit_reports/BASIRA_TEST_RESULTS.md (A01..A17 of the acceptance plan). Each test
scripts what the model reports per detector frame and asserts what the user would HEAR (texts
and priorities), not only internal state. Thresholds are the provisional Config values; these
tests pin the behaviour down, recorded Pi sequences must still confirm the values.
"""

import pytest

from basira.config import Config
from basira.perception.alert_policy import AlertParams, AlertPolicy, MAX_STATES
from basira.perception.tracking import Track
from test_detection_sequences import FRAME, box_at, growing, run  # noqa: F401  (fixture)
from test_detector_logic import H, W, det

DANGER_PERSON = "Danger! Person is very close, stop immediately"
DANGER_CAR = "Danger! Car is very close, stop immediately"


def secs(seconds):
    return int(round(seconds / FRAME))


def person_box(cx, share, cy=H / 2):
    """A person-shaped box (taller than wide) centred at cx covering `share` of the frame."""
    h = min(H - 2, (share * W * H * 2.2) ** 0.5)
    w = share * W * H / h
    return box_at(cx, cy, w, h)


def person(cx=W / 2, share=0.05, conf=0.85):
    return det("person", *person_box(cx, share), conf=conf)


def walk(x0, x1, share=0.05, step=30):
    """One person moving sideways at a walking pace (one tracker identity throughout)."""
    n = max(1, int(abs(x1 - x0) / step))
    return [[person(cx=x0 + (x1 - x0) * i / n, share=share)] for i in range(n + 1)]


def scale(s0, s1, frames, cx=W / 2):
    """One person stepping closer or back: the share changes gradually (one identity)."""
    return [[person(cx=cx, share=s0 * (s1 / s0) ** (i / (frames - 1)))] for i in range(frames)]


def priorities(run):
    return [p for _, _, p in run.detector.voice.said]


# ── A01 / A02: one alert for one unchanged scene ─────────────

def test_A01_new_person_is_announced_once(run):
    said = run([[person()]] * 5)
    assert said == ["Someone is ahead of you"]


@pytest.mark.parametrize("seconds", [60, 120])
def test_A02_still_far_person_is_not_repeated_by_a_timer(run, seconds):
    said = run([[person()]] * secs(seconds))
    assert said == ["Someone is ahead of you"]


def test_A02_still_close_person_is_warned_once_in_60_s(run):
    """The user's report: standing still in front of the camera gave "Person very close"
    every 8 s. Past every cooldown, it must be said once."""
    said = run([[person(share=0.45)]] * secs(60))
    assert said == [DANGER_PERSON]
    assert priorities(run) == ["danger"]


def test_close_alert_replaces_the_descriptive_phrase(run):
    said = run([[person(share=0.45)]] * 10)
    assert "Someone is ahead of you" not in said


# ── A03 / A04: jitter and hysteresis ──────────────────────────

def test_A03_box_jitter_gives_no_chatter(run):
    jitter = [1.0, 1.03, 0.97, 1.05, 0.96, 1.02, 0.98, 1.04, 0.95]
    frames = [[person(cx=W / 2 + 6 * (j - 1) * 100, share=0.08 * j)] for j in jitter] * 40
    said = run(frames)
    assert said == ["Someone is ahead of you"]


def test_A04_share_hovering_at_the_threshold_is_one_alert(run):
    # 30 % is the threshold for people; 27..33 % straddles it and the 24 % exit line holds.
    shares = [0.31, 0.27, 0.33, 0.28, 0.30, 0.26, 0.32]
    said = run([[person(share=s)] for s in shares] * 30)
    assert said.count(DANGER_PERSON) == 1


def test_A04_one_low_frame_does_not_reset_the_close_state(run):
    frames = [[person(share=0.40)]] * 10 + [[person(share=0.10)]] + [[person(share=0.40)]] * 10
    assert run(frames).count(DANGER_PERSON) == 1


def test_leaving_close_range_then_coming_back_is_a_new_alert(run):
    frames = ([[person(share=0.40)]] * 10 + scale(0.40, 0.10, secs(1.5)) + [[person(share=0.10)]] * secs(2)
              + scale(0.10, 0.40, secs(1.5)) + [[person(share=0.40)]] * 10)
    said = run(frames)
    assert said.count(DANGER_PERSON) == 2
    assert len({a["track_id"] for a in run.detector.recent_alerts}) == 1, "one identity throughout"


# ── A05 / A06: sustained side change ─────────────────────────

@pytest.mark.parametrize("cx, expected", [(70, "Someone is to your left"),
                                          (W - 70, "Someone is to your right")])
def test_A05_A06_settling_on_a_new_side_is_one_update(run, cx, expected):
    frames = [[person()]] * secs(5) + walk(W / 2, cx) + [[person(cx=cx)]] * secs(10)
    said = run(frames)
    assert said == ["Someone is ahead of you", expected]
    assert len({a["track_id"] for a in run.detector.recent_alerts}) == 1


def test_brief_drift_to_the_side_is_not_news(run):
    # About 0.4 s past the left boundary, then back: shorter than the 0.6 s dwell.
    frames = [[person()]] * secs(5) + walk(W / 2, 150) + walk(150, W / 2) + [[person()]] * secs(5)
    assert run(frames) == ["Someone is ahead of you"]


def test_moving_into_the_path_is_said_at_once(run):
    frames = [[person(cx=70)]] * secs(1) + walk(70, W / 2)
    assert run(frames) == ["Someone is to your left", "Someone is ahead of you"]


def test_direction_boundary_jitter_for_60_s_is_one_alert(run):
    xs = [W / 3 - 10, W / 3 + 12, W / 3 - 8, W / 3 + 9]
    said = run([[person(cx=x)] for x in xs] * (secs(60) // 4))
    assert len(said) == 1


# ── A07 / A15: approach and escalation still get through ─────

def test_A07_fast_approach_is_warned_then_close_range(run):
    said = run(growing("person", 12, 0.03, 0.45) + [[person(share=0.45)]] * 20)
    assert said.count("Caution! Person approaching ahead") == 1
    assert said.count(DANGER_PERSON) == 1
    assert said.index("Caution! Person approaching ahead") < said.index(DANGER_PERSON)


def test_A15_close_person_growing_markedly_is_warned_again(run):
    """Walking towards someone already close grows their box: that is new danger, spoken
    again, while an unchanged close box is not."""
    frames = [[person(share=0.32)]] * secs(5) + [[person(share=0.55)]] * secs(5)
    said = run(frames)
    assert said == [DANGER_PERSON, DANGER_PERSON]
    assert "grew" in run.detector.recent_alerts[-1]["reason"]


def test_A15_optional_reminder_repeats_an_unchanged_close_object(run, monkeypatch):
    monkeypatch.setattr(Config, "DANGER_REMINDER_SECONDS", 20.0)
    run.detector._policy = run.detector._new_policy()
    said = run([[person(share=0.45)]] * secs(45))
    assert said.count(DANGER_PERSON) == 3     # t = 0, 20, 40


def test_repeated_approach_needs_a_new_episode(run):
    approach = growing("car", 10, 0.03, 0.25)
    still = [[det("car", *box_at(W / 2, H / 2, 280, 210))]] * secs(3)
    said = run(approach + still + still)
    assert said.count("Caution! Car approaching ahead") == 1


# ── A08 / A14: independent objects of the same class ─────────

def test_A08_second_person_on_the_same_side_is_announced(run):
    """The old (label, direction) key hid a second person ahead behind the first."""
    first, second = person(cx=W / 2 - 60), person(cx=W / 2 + 60, share=0.02)
    said = run([[first]] * secs(3) + [[first, second]] * secs(3))
    assert said == ["Someone is ahead of you", "Someone is ahead of you"]


def test_A14_new_close_hazard_gets_through_while_a_person_stays_close(run):
    still = det("person", 0, 0, 300, 470, conf=0.85)
    car = det("car", 330, 0, 640, 470, conf=0.9)
    said = run([[still]] * secs(10) + [[still, car]] * 5)
    assert said == [DANGER_PERSON, DANGER_CAR]
    assert priorities(run) == ["danger", "danger"]


def test_A14_second_close_person_is_warned_too(run):
    a = det("person", 0, 0, 300, 470, conf=0.85)
    b = det("person", 340, 0, 640, 470, conf=0.85)
    said = run([[a]] * secs(5) + [[a, b]] * secs(3))
    assert said.count(DANGER_PERSON) == 2


# ── A09 / A10 / A11: missed frames, absence, track re-creation ──

def test_A09_short_miss_is_not_a_new_person(run):
    frames = [[person()]] * 10 + [[]] * 3 + [[person()]] * 10
    assert run(frames) == ["Someone is ahead of you"]


def test_A11_track_recreated_after_a_longer_miss_is_not_announced_again(run):
    # 1.6 s without detections: the tracker forgets after 1 s and makes a new id.
    frames = [[person(share=0.45)]] * 10 + [[]] * secs(1.6) + [[person(share=0.45)]] * 10
    said = run(frames)
    ids = {a["track_id"] for a in run.detector.recent_alerts}
    assert said == [DANGER_PERSON]
    assert len(ids) == 1
    assert run.detector._policy.events["reassociated"] == 1


def test_A10_person_gone_long_enough_is_announced_on_return(run):
    frames = [[person()]] * 10 + [[]] * secs(5) + [[person()]] * 10
    assert run(frames) == ["Someone is ahead of you", "Someone is ahead of you"]


def test_reassociation_never_takes_state_from_a_person_still_in_view(run):
    a = det("person", 100, 100, 220, 400, conf=0.85)
    b = det("person", 160, 100, 280, 400, conf=0.85)   # overlaps a, but a second person
    said = run([[a]] * secs(2) + [[a, b]] * secs(2))
    assert said == ["Someone is to your left", "Someone is ahead of you"]


# ── A12: head movement ───────────────────────────────────────

def test_A12_head_pan_gives_at_most_one_update_per_person(run):
    """A slow pan shifts both boxes across the view. Not separated from real movement (a
    documented limitation), but bounded: never a danger or approach alert, and at most one
    side update per person."""
    frames = []
    for step in range(secs(4)):
        shift = min(step * 12, 300)
        frames.append([det("person", 140 + shift - 50, 150, 140 + shift + 50, 400),
                       det("person", 330 + shift - 50, 150, 330 + shift + 50, 400)])
    frames += [frames[-1]] * secs(6)
    said = run(frames)
    assert "danger" not in priorities(run)
    assert not any(t.startswith("Caution") for t in said)
    assert len(said) <= 4


# ── A13: class flicker ───────────────────────────────────────

def test_A13_person_dog_flicker_does_not_ping_pong(run):
    box = person_box(W / 2, 0.06)
    flicker = [det("person", *box, conf=0.62), det("dog", *box, conf=0.60)]
    said = run([[flicker[i % 2]] for i in range(secs(30))])
    assert len(said) <= 2, said


def test_A13_class_that_settles_is_announced_once(run):
    box = person_box(W / 2, 0.06)
    said = run([[det("dog", *box, conf=0.6)]] * 4 + [[det("person", *box, conf=0.8)]] * secs(10))
    assert said[-1] == "Someone is ahead of you"
    assert said.count("Someone is ahead of you") == 1


# ── Stale frames, rollback switch, bounded memory ────────────

def test_stale_frames_still_never_speak(run, monkeypatch):
    monkeypatch.setattr(Config, "MAX_FRAME_AGE", 0.5)
    d = run.detector
    d._models.detections = [person(share=0.45)]
    d._process_frame(d.streamer.frame, 1, run.clock.now - 5.0)
    assert d.voice.said == []


def test_legacy_timer_rules_are_kept_behind_the_switch(run, monkeypatch):
    monkeypatch.setattr(Config, "EVENT_ALERTS", False)
    said = run([[person(share=0.45)]] * secs(20))
    assert said.count(DANGER_PERSON) == 3     # the old 8 s repetition, for rollback only


def test_diagnostics_show_policy_counters(run):
    run([[person(share=0.45)]] * 20)
    policy = run.detector.diagnostics()["alert_policy"]
    assert policy["mode"] == "event"
    assert policy["events"]["close_new"] == 1
    assert policy["suppressed"]["close: unchanged, already said"] > 0


def _track(i, box=(0, 0, 10, 10), label="person"):
    return Track(i, box, label, 0.0, 0.0, 1)


def test_policy_memory_is_bounded_and_expires():
    policy = AlertPolicy(AlertParams(reassoc_seconds=3.0))
    policy.begin_frame(0.0)
    for i in range(200):
        policy.observe(_track(i, (i * 20, 0, i * 20 + 10, 10)), 0.0)
    policy.begin_frame(0.1)
    assert policy.size <= MAX_STATES
    policy.begin_frame(10.0)
    assert policy.size == 0


def test_policy_close_hysteresis_unit():
    policy = AlertPolicy(AlertParams(exit_factor=0.8, exit_seconds=1.0))
    s = policy.observe(_track(1), 0.0)
    assert policy.close_update(s, 0.35, 0.30, 0.0) == "new"
    policy.begin("close", s, _track(1), 0.0, "new", ratio=0.35)
    assert policy.close_update(s, 0.20, 0.30, 0.1) is None       # below exit, timer starts
    assert policy.close_update(s, 0.26, 0.30, 0.6) is None       # back above exit: timer reset
    assert policy.close_update(s, 0.20, 0.30, 0.7) is None
    assert s.close and s.close_announced
    assert policy.close_update(s, 0.20, 0.30, 1.8) is None       # 1.1 s below: episode over
    assert not s.close
    assert policy.close_update(s, 0.35, 0.30, 2.0) == "new"
