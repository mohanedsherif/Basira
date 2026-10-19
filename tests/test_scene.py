"""
Scene wording (vision/scene.py) and the detector's "S" scene summary: object names
never mixed with alert text, counting with English plurals and Arabic dual/plural,
hazards as separate deduplicated announcements, and no "the way is clear" claims.
"""

from collections import namedtuple

import pytest

from basira.config import Config
from basira.vision import scene as S

Match = namedtuple("Match", "name score box dir_en dir_ar")


def box(label, direction="ahead", dist=None, coords=(0, 0, 10, 10)):
    return {"label": label, "direction": direction, "dist": dist, "coords": coords,
            "priority": Config.OBJECTS.get(label, ("low",))[0]}


# ── Summary ───────────────────────────────────────────

def test_expected_summary_in_both_languages():
    boxes = [box("car"), box("dog"), box("car"), box("stairs"), box("dog")]
    assert S.scene_summary(boxes) == ("I can see two cars, two dogs, and stairs ahead.",
                                      "قدامك عربيتين، وكلبين، وسلالم.")


def test_regression_alert_prefixes_never_enter_the_object_list():
    """Was: "I can see: 2 Warning, car, Dog nearby" from Config.OBJECTS alert texts."""
    boxes = [box(lb) for lb in Config.OBJECTS for _ in range(2)]
    en, ar = S.scene_summary(boxes)
    for word in ("Warning", "nearby", "careful", "Danger", "on ground"):
        assert word.lower() not in en.lower()
    for word in ("تحذير", "انتبه", "قريب", "خطر"):
        assert word not in ar


@pytest.mark.parametrize("label,n,en,ar", [
    ("car", 1, "a car", "عربية"), ("car", 2, "two cars", "عربيتين"), ("car", 3, "three cars", "تلات عربيات"),
    ("car", 12, "12 cars", "12 عربية"), ("person", 1, "a person", "شخص"), ("person", 2, "two people", "شخصين"),
    ("person", 5, "five people", "خمس أشخاص"), ("umbrella", 1, "an umbrella", "شمسية"),
    ("bus", 2, "two buses", "أتوبيسين"), ("stairs", 1, "stairs", "سلالم"), ("stairs", 3, "stairs", "سلالم"),
])
def test_counting_and_plurals(label, n, en, ar):
    assert S.count_en(label, n) == en
    assert S.count_ar(label, n) == ar


def test_every_configured_object_has_a_noun():
    assert set(Config.OBJECTS) <= set(S.NOUNS)


def test_counts_are_correct_and_ordered_by_urgency():
    boxes = [box("chair")] * 3 + [box("person")] + [box("car")]
    en, _ar = S.scene_summary(boxes)
    assert en == "I can see a car, a person, and three chairs ahead."


def test_joins_for_one_and_two_items():
    assert S.scene_summary([box("chair")]) == ("I can see a chair ahead.", "قدامك كرسي.")
    assert S.scene_summary([box("chair"), box("cup")]) == ("I can see a chair and a cup ahead.",
                                                            "قدامك كرسي وكوباية.")


def test_long_lists_are_capped():
    labels = ["car", "person", "chair", "cup", "book", "bottle", "clock"]
    en, ar = S.scene_summary([box(lb) for lb in labels])
    assert en.endswith("and other things ahead.") and "clock" not in en
    assert ar.endswith("وحاجات تانية.")


def test_nothing_recognised_never_says_the_way_is_clear():
    en, ar = S.scene_summary([])
    assert "doesn't mean the way is clear" in en and "kerbs or steps down" in en
    assert "لا يوجد عوائق" not in ar and "مش معناه إن الطريق فاضي" in ar


# ── Hazards ───────────────────────────────────────────

def test_hazards_are_separate_and_deduplicated_nearest_first():
    boxes = [box("car", "on your left", 6.0), box("car", "ahead", 3.0), box("chair"), box("stairs", "on your right")]
    assert S.scene_hazards(boxes) == [
        ("Careful: car ahead, about 3 meters.", "خلي بالك: عربية قدامك، حوالي 3 متر."),
        ("Careful: stairs on your right.", "خلي بالك: سلالم على يمينك."),
    ]


def test_hazards_skip_labels_the_live_danger_alert_just_said():
    assert S.scene_hazards([box("car", dist=1.0)], skip={"car"}) == []


def test_non_hazards_give_no_alert():
    assert S.scene_hazards([box("chair"), box("cup"), box("person")]) == []


# ── Offline describe ──────────────────────────────────

def test_offline_description_has_directions_and_hazards():
    boxes = [box("person", "ahead", 2.0), box("person", "ahead", 2.5), box("car", "on your left", 5.0)]
    en, ar = S.describe_offline(boxes)
    assert en == ("I can see a car on your left and two people ahead. "
                  "Careful: car on your left, about 5 meters.")
    assert ar == "شايف عربية على يسارك وشخصين قدامك. خلي بالك: عربية على يسارك، حوالي 5 متر."


def test_offline_description_adds_unnamed_depth_obstacles():
    en, ar = S.describe_offline([box("cup", "on your right")], obstacles=(5.0, 1.2, 9.0))
    assert "Something is close ahead, about 1 meter." in en
    assert "في حاجة قريبة قدامك، حوالي 1 متر." in ar
    en, _ = S.describe_offline([], obstacles=(5.0, 1.2, 9.0))           # nothing named: still warns
    assert en.startswith("Something is close ahead") and "doesn't mean the way is clear" in en


def test_depth_obstacle_already_named_by_yolo_is_not_repeated():
    en, _ = S.describe_offline([box("person", "ahead", 1.5)], obstacles=(5.0, 1.4, 9.0))
    assert "Something" not in en


# ── Faces ─────────────────────────────────────────────

def test_unknown_faces_counted_with_positions():
    one = [Match(None, 0.1, (0, 0, 1, 1), "on your left", "على يسارك")]
    assert S.unknown_faces_text(one) == ("One person I don't recognise, on your left.",
                                         "في شخص مش عارفه على يسارك.")
    two = one + [Match(None, 0.1, (0, 0, 1, 1), "ahead", "قدامك")]
    assert S.unknown_faces_text(two) == ("Two people I don't recognise: one on your left and one ahead.",
                                         "شخصين مش عارفهم: واحد على يسارك وواحد قدامك.")


def test_people_without_faces():
    assert S.people_without_faces([box("chair")]) is None
    assert S.people_without_faces([box("person"), box("person")])[0] == \
        "I can see two people, but I can't see their faces clearly."


# ── Detector "S" summary through the real DetectorThread ──

class SpyVoice:
    def __init__(self):
        self.calls = []

    def say(self, en, ar=None, priority="medium"):
        self.calls.append(("say", en, ar, priority))

    def say_text(self, en, ar=None, priority="high"):
        self.calls.append(("say_text", en, ar, priority))


@pytest.fixture
def detector():
    from basira.vision.detector import DetectorThread
    d = DetectorThread(streamer=None, voice=SpyVoice())
    yield d
    d.stop()


def test_detector_summary_speaks_hazard_then_list(detector):
    boxes = [box("car", "ahead", 4.0), box("car", "on your left", 8.0), box("dog"), box("dog"), box("stairs")]
    detector._speak_scene_summary(boxes, now=100)
    assert detector.voice.calls == [
        ("say_text", "Careful: car ahead, about 4 meters.", "خلي بالك: عربية قدامك، حوالي 4 متر.", "high"),
        ("say_text", "Careful: stairs ahead.", "خلي بالك: سلالم قدامك.", "high"),
        ("say_text", "I can see two cars, two dogs, and stairs ahead.", "قدامك عربيتين، وكلبين، وسلالم.", "high"),
    ]


def test_detector_summary_does_not_repeat_a_danger_alert_just_spoken(detector):
    detector._check_danger_zone("car", 0, 0, 640, 480, 640, 480, "danger")   # fills the frame
    assert detector.voice.calls[0][0] == "say" and detector.voice.calls[0][3] == "danger"
    detector.voice.calls.clear()
    detector._speak_scene_summary([box("car", "ahead", 1.0)])
    assert [c[1] for c in detector.voice.calls] == ["I can see a car ahead."]


def test_detector_summary_when_nothing_is_recognised(detector):
    detector._speak_scene_summary([])
    (_kind, en, ar, _p), = detector.voice.calls
    assert (en, ar) == S.NOTHING_RECOGNISED
