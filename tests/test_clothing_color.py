"""Clothing colour of people (prototype): the colour logic on synthetic images, and how the
detector uses it. Synthetic images prove the rules behave as designed; they say nothing about
accuracy on the real IMX708 camera (docs/clothing_color.md, on-device procedure)."""

import time

import numpy as np
import pytest

from basira.config import Config
from basira.perception import clothing_color as cc
from basira.perception.clothing_color import (CLOTHING_COLORS, ClothingColorTracker, ClothingResult,
                                              RegionColor, classify_pixels, describe_clothing)
from basira.speech import phrases

from test_detector_logic import W, H, det, detector, process  # noqa: F401  (fixture)

# Typical garment colours (BGR) that each name must cover.
SWATCHES = {
    "red": (30, 30, 200), "orange": (0, 130, 245), "yellow": (40, 220, 230),
    "green": (50, 160, 40), "blue": (180, 80, 30), "purple": (140, 40, 120),
    "pink": (180, 105, 255), "brown": (30, 70, 120), "black": (25, 25, 25),
    "white": (235, 235, 235), "gray": (128, 128, 128),
}
SKIN = (140, 170, 220)
BOX = (270, 60, 370, 420)    # a standing adult, whole body in view, centre of a 640x480 frame


def noisy(shape, bgr, rng, spread=12):
    base = np.array(bgr, np.int16)
    return np.clip(base + rng.integers(-spread, spread + 1, shape + (3,)), 0, 255).astype(np.uint8)


def person_frame(upper, lower, box=BOX, background=(120, 125, 122), seed=0, legs=None):
    """Background texture, a skin head, a shirt with arms, hips and two legs with a gap."""
    rng = np.random.default_rng(seed)
    frame = noisy((H, W), background, rng, 25)
    x1, y1, x2, y2 = box
    w, h = x2 - x1, y2 - y1

    def fill(fx1, fy1, fx2, fy2, bgr):
        a, b = int(x1 + fx1 * w), int(x1 + fx2 * w)
        c, d = int(y1 + fy1 * h), int(y1 + fy2 * h)
        a, c, b, d = max(a, 0), max(c, 0), min(b, W), min(d, H)
        if b > a and d > c:
            frame[c:d, a:b] = noisy((d - c, b - a), bgr, rng)

    fill(0.35, 0.0, 0.65, 0.14, SKIN)            # head
    fill(0.40, 0.14, 0.60, 0.17, SKIN)           # neck
    fill(0.15, 0.17, 0.85, 0.54, upper)          # shirt and sleeves
    fill(0.20, 0.54, 0.80, 0.64, lower)          # hips
    fill(0.22, 0.64, 0.48, 1.00, legs or lower)  # legs, background between them
    fill(0.52, 0.64, 0.78, 1.00, legs or lower)
    return frame


# ── Pixel classes ────────────────────────────────────

@pytest.mark.parametrize("name", list(SWATCHES))
def test_every_supported_colour_is_recognised(name):
    import cv2
    pixel = np.array([[SWATCHES[name]]], np.uint8)
    hsv = cv2.cvtColor(pixel, cv2.COLOR_BGR2HSV).reshape(-1, 3)
    assert cc._NAMES[classify_pixels(hsv)[0]] == name


def test_exactly_the_eleven_required_colours():
    assert set(CLOTHING_COLORS) == {"red", "orange", "yellow", "green", "blue", "purple", "pink",
                                    "brown", "black", "white", "gray"}


# ── One person ────────────────────────────────────────

@pytest.mark.parametrize("name", list(SWATCHES))
def test_shirt_colour_of_a_standing_person(name):
    result = describe_clothing(person_frame(SWATCHES[name], SWATCHES["black"]), BOX)
    assert result.upper.color == name, result.upper.reason


def test_upper_and_lower_colours():
    result = describe_clothing(person_frame(SWATCHES["blue"], SWATCHES["black"]), BOX)
    assert (result.upper.color, result.lower.color) == ("blue", "black")


def test_black_shirt_in_a_bright_scene_is_black_not_too_dark():
    result = describe_clothing(person_frame(SWATCHES["black"], SWATCHES["blue"]), BOX)
    assert result.upper.color == "black"


def test_dark_scene_claims_nothing():
    """In a dim room every garment drifts towards black: say nothing rather than "black"."""
    frame = (person_frame(SWATCHES["red"], SWATCHES["blue"]) * 0.25).astype(np.uint8)
    result = describe_clothing(frame, BOX)
    assert result.upper.color is None and result.lower.color is None
    assert "too dark" in result.upper.reason


def test_overexposed_shirt_claims_nothing():
    result = describe_clothing(person_frame((255, 255, 255), SWATCHES["black"]), BOX)
    assert result.upper.color is None and "overexposed" in result.upper.reason


def shirt_rows(box=BOX):
    x1, y1, x2, y2 = box
    return int(y1 + 0.17 * (y2 - y1)), int(y1 + 0.54 * (y2 - y1)), x1, x2


def test_striped_shirt_is_not_given_one_colour():
    frame = person_frame(SWATCHES["red"], SWATCHES["black"])
    top, bottom, x1, x2 = shirt_rows()
    for y in range(top, bottom, 8):                # 4-pixel white stripes every 8 rows
        frame[y:y + 4, x1:x2] = SWATCHES["white"]
    result = describe_clothing(frame, BOX)
    assert result.upper.color is None, "red and white stripes must not become red, white or pink"
    assert "mixed or patterned" in result.upper.reason


def test_bare_legs_are_not_called_orange_brown_or_pink():
    frame = person_frame(SWATCHES["blue"], SWATCHES["black"], legs=SKIN)
    frame_hips = person_frame(SWATCHES["blue"], SKIN, legs=SKIN)
    for f in (frame, frame_hips):
        result = describe_clothing(f, BOX)
        assert result.upper.color == "blue"
        assert result.lower.color in (None, "black"), result.lower.reason
    assert "skin" in describe_clothing(frame_hips, BOX).lower.reason


def test_far_away_person_is_not_judged():
    small = (300, 200, 330, 290)               # 90 px tall in a 480 px frame
    result = describe_clothing(person_frame(SWATCHES["blue"], SWATCHES["black"], small), small)
    assert result.upper.color is None and "too small" in result.upper.reason


def test_person_cut_off_at_the_side_is_not_judged():
    box = (0, 60, 90, 420)
    result = describe_clothing(person_frame(SWATCHES["blue"], SWATCHES["black"], box), box)
    assert result.upper.color is None and "side" in result.upper.reason


def test_head_cut_off_at_the_top_is_not_judged():
    box = (270, 0, 370, 420)
    result = describe_clothing(person_frame(SWATCHES["blue"], SWATCHES["black"], box), box)
    assert result.upper.color is None and "top" in result.upper.reason


def test_close_person_with_legs_out_of_view_gets_only_the_upper_colour():
    """Box runs off the bottom: the chest is placed from the box width, the legs are unknown."""
    box = (220, 40, 420, H)
    frame = person_frame(SWATCHES["green"], SWATCHES["black"], (220, 40, 420, 40 + 3 * 200))
    result = describe_clothing(frame, box)
    assert result.upper.color == "green", result.upper.reason
    assert result.lower.color is None


def test_overlapping_person_hides_the_region():
    """Another detection covering most of the shirt: whose shirt is it? Say nothing."""
    frame = person_frame(SWATCHES["blue"], SWATCHES["black"])
    other = (250, 100, 380, 300)
    result = describe_clothing(frame, BOX, [other])
    assert result.upper.color is None and "overlapped" in result.upper.reason


def test_pixels_of_a_partly_overlapping_person_are_not_counted():
    frame = person_frame(SWATCHES["blue"], SWATCHES["black"])
    x1, y1, x2, y2 = BOX
    frame[y1:y2, 345:x2] = SWATCHES["red"]      # someone in red at the right edge of the box
    result = describe_clothing(frame, BOX, [(345, 0, 460, 470)])
    assert result.upper.color == "blue"


def test_lower_colour_alone_is_never_reported():
    """Checked shirt, plain trousers: no colour at all, not just "black below"."""
    frame = person_frame(SWATCHES["red"], SWATCHES["black"])
    top, bottom, x1, x2 = shirt_rows()
    checks = (np.indices((bottom - top, x2 - x1)) // 4).sum(axis=0) % 2 == 1
    frame[top:bottom, x1:x2][checks] = SWATCHES["green"]
    result = describe_clothing(frame, BOX)
    assert result.upper.color is None and result.lower.color is None


def test_empty_frame_region_is_safe():
    frame = np.zeros((H, W, 3), np.uint8)
    result = describe_clothing(frame, (300, 100, 300, 100))
    assert result.upper.color is None


# ── Temporal confirmation ─────────────────────────────

def sample(upper, lower=None):
    return ClothingResult(RegionColor(upper), RegionColor(lower))


def test_colour_needs_three_of_four_agreeing_samples():
    t = ClothingColorTracker(window=4, required=3, interval=0)
    for i, colour in enumerate(["blue", "blue"]):
        t.add(sample(colour, "black"), i)
    assert t.stable() == (None, None)
    t.add(sample("blue", "black"), 2)
    assert t.stable() == ("blue", "black")


def test_flickering_colour_is_never_confirmed():
    t = ClothingColorTracker(window=4, required=3, interval=0)
    for i, colour in enumerate(["blue", "purple", "blue", "purple", "blue", "purple"]):
        t.add(sample(colour), i)
    assert t.stable() == (None, None)


def test_uncertain_samples_do_not_count_as_a_colour():
    t = ClothingColorTracker(window=4, required=3, interval=0)
    for i in range(4):
        t.add(sample(None), i)
    assert t.stable() == (None, None)


def test_lower_colour_without_a_stable_upper_is_dropped():
    t = ClothingColorTracker(window=4, required=3, interval=0)
    for i in range(4):
        t.add(sample(None, "black"), i)
    assert t.stable() == (None, None)


def test_sampling_interval():
    t = ClothingColorTracker(interval=0.3)
    assert t.due(0.0)
    t.add(sample("blue"), 0.0)
    assert not t.due(0.2) and t.due(0.31)


# ── Wording ───────────────────────────────────────────

def test_clothing_phrase_wording():
    ahead, left = phrases.DIRECTIONS[1], phrases.DIRECTIONS[0]
    assert phrases.clothing_phrase(ahead, "blue", "black")[0] == \
        "Person ahead, wearing blue on top and black below"
    assert phrases.clothing_phrase(left, "red")[0] == "Person on your left, wearing red on top"
    en, ar = phrases.clothing_phrase(ahead, "white", "gray")
    assert "أبيض" in ar and "رمادي" in ar


def test_every_colour_has_an_arabic_name():
    for name in SWATCHES:
        assert CLOTHING_COLORS[name]
        phrases.clothing_phrase(phrases.DIRECTIONS[2], name, name)


# ── Configuration ─────────────────────────────────────

def test_flag_defaults_to_off(monkeypatch):
    import os
    import subprocess
    import sys
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    env = {k: v for k, v in os.environ.items() if not k.startswith("BASIRA_")}
    env.update(PYTHONPATH=str(root / "src"), BASIRA_ENV_FILE="none", BASIRA_PROFILE="dev")
    out = subprocess.run([sys.executable, "-c",
                          "from basira.config import Config; print(Config.CLOTHING_COLOR_ENABLED)"],
                         env=env, capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == "False", out.stderr


def test_invalid_share_is_reported(monkeypatch):
    monkeypatch.setattr(Config, "CLOTHING_MIN_SHARE", 0.3)
    assert any("CLOTHING_MIN_SHARE" in p for p in Config.validate())


# ── Detector integration ─────────────────────────────

CLOTHING_TEXT = "Person ahead, wearing blue on top and black below"


@pytest.fixture
def clothing_on(monkeypatch, detector):  # noqa: F811
    monkeypatch.setattr(Config, "CLOTHING_COLOR_ENABLED", True)
    monkeypatch.setattr(Config, "CLOTHING_SAMPLE_SECONDS", 0.0)
    detector.streamer.frame = person_frame(SWATCHES["blue"], SWATCHES["black"])
    return detector


def person():
    return det("person", *BOX)


def test_flag_off_changes_nothing(detector, monkeypatch):  # noqa: F811
    """Regression: with the flag off the clothing code never runs and speech is as before."""
    monkeypatch.setattr(Config, "CLOTHING_COLOR_ENABLED", False)
    monkeypatch.setattr("basira.perception.detector.describe_clothing",
                        lambda *a, **k: pytest.fail("clothing analysed with the flag off"))
    detector.streamer.frame = person_frame(SWATCHES["blue"], SWATCHES["black"])
    process(detector, person(), frames=6)
    assert detector.voice.texts() == ["Someone is ahead of you"]
    assert detector.get_boxes()[0]["clothing"] is None


def test_clothing_is_said_once_after_the_person(clothing_on):
    process(clothing_on, person(), frames=3)
    assert clothing_on.voice.texts() == ["Someone is ahead of you", CLOTHING_TEXT]
    assert clothing_on.voice.said[1][2] == "low"
    assert clothing_on.get_boxes()[0]["clothing"] == {"upper": "blue", "lower": "black"}
    alert = clothing_on.recent_alerts[-1]
    assert alert["text"] == CLOTHING_TEXT and "PROTOTYPE" in alert["reason"]


def test_stationary_person_is_not_described_again(clothing_on):
    process(clothing_on, person(), frames=30)
    assert clothing_on.voice.texts().count(CLOTHING_TEXT) == 1


def test_retracked_person_is_not_described_again(clothing_on):
    process(clothing_on, person(), frames=3)
    clothing_on._tracker._tracks.clear()           # track lost, same person picked up again
    clothing_on._clothing.clear()
    process(clothing_on, person(), frames=5)
    assert clothing_on.voice.texts().count(CLOTHING_TEXT) == 1


def test_no_clothing_before_three_agreeing_samples(clothing_on):
    process(clothing_on, person(), frames=2)
    assert CLOTHING_TEXT not in clothing_on.voice.texts()


def test_no_clothing_from_a_stale_frame(clothing_on, monkeypatch):
    monkeypatch.setattr(Config, "MAX_FRAME_AGE", 0.5)
    clothing_on._models.detections = [person()]
    for _ in range(5):
        clothing_on._process_frame(clothing_on.streamer.frame, 1, time.monotonic() - 5.0)
    assert clothing_on.voice.said == []


def test_no_clothing_right_after_a_danger_warning(clothing_on, monkeypatch):
    clothing_on._last_danger = time.time()
    process(clothing_on, person(), frames=5)
    assert CLOTHING_TEXT not in clothing_on.voice.texts()
    monkeypatch.setattr(Config, "CLOTHING_QUIET_AFTER_DANGER", 0.0)
    process(clothing_on, person(), frames=1)
    assert clothing_on.voice.texts().count(CLOTHING_TEXT) == 1, "said later, once it is quiet"


def test_danger_in_the_same_frame_comes_first_and_silences_clothing(clothing_on, monkeypatch):
    monkeypatch.setattr(Config, "DANGER_MIN_GAP", 0.0, raising=False)
    box = (440, 60, 540, 420)
    clothing_on.streamer.frame = person_frame(SWATCHES["blue"], SWATCHES["black"], box)
    process(clothing_on, det("car", 0, 0, 320, 470), det("person", *box), frames=6)
    said = clothing_on.voice.said
    assert said[0][2] == "danger"
    assert not any(t.startswith("Person on your right, wearing") for t, _, _ in said)


def test_dark_frame_gives_no_clothing(clothing_on):
    clothing_on.streamer.frame = (clothing_on.streamer.frame * 0.2).astype(np.uint8)
    process(clothing_on, person(), frames=6)
    assert clothing_on.voice.texts() == ["Someone is ahead of you"]


def test_whole_box_colour_is_not_said_for_people_when_clothing_is_on(clothing_on, monkeypatch):
    monkeypatch.setattr(Config, "COLOR_DETECTION", True)
    process(clothing_on, person(), frames=3)
    assert not any(t.startswith("It's ") for t in clothing_on.voice.texts())


def test_scene_summary_mentions_clothing(clothing_on):
    process(clothing_on, person(), frames=3)
    clothing_on.request_scene_summary()
    process(clothing_on, person())
    summary = clothing_on.voice.said[-1]
    assert summary[0] == f"I can detect a person. {CLOTHING_TEXT}."
    assert "أزرق" in summary[1]


def test_scene_summary_without_the_flag_has_no_clothing(detector, monkeypatch):  # noqa: F811
    monkeypatch.setattr(Config, "CLOTHING_COLOR_ENABLED", False)
    detector.streamer.frame = person_frame(SWATCHES["blue"], SWATCHES["black"])
    process(detector, person(), frames=3)
    detector.request_scene_summary()
    process(detector, person())
    assert detector.voice.said[-1][0] == "I can detect a person."
