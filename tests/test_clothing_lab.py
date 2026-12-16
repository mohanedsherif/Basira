"""The phase-1 "lab" clothing method: what each of its three changes is for, on synthetic images.
These prove the mechanisms behave as designed, not accuracy on the Pi camera (see
benchmarks/results/clothing_color and BASIRA_FEATURE_TEST_RESULTS.md)."""

import numpy as np
import pytest

from basira.perception import clothing_color as cc
from basira.perception.clothing_color import describe_clothing, illuminant_gains

from test_clothing_color import BOX, SWATCHES, person_frame


def cast(frame, r, g, b):
    return np.clip(frame.astype(np.float32) * np.array([b, g, r], np.float32), 0, 255).astype(np.uint8)


@pytest.mark.parametrize("name", list(SWATCHES))
def test_every_colour_under_neutral_light(name):
    frame = person_frame(SWATCHES[name], SWATCHES["black"])
    assert describe_clothing(frame, BOX, method="lab").upper.color == name


def test_white_shirt_under_warm_indoor_light_stays_white():
    frame = cast(person_frame(SWATCHES["white"], SWATCHES["blue"]), 1.25, 1.0, 0.68)
    assert describe_clothing(frame, BOX, method="hsv").upper.color != "white"   # the defect
    assert describe_clothing(frame, BOX, method="lab").upper.color == "white"


def test_gains_are_neutral_without_a_cast_and_clamped_with_one():
    frame = person_frame(SWATCHES["gray"], SWATCHES["black"])
    assert np.allclose(illuminant_gains(frame), 1.0, atol=0.08)
    strong = cast(frame, 3.0, 1.0, 0.3)
    gains = illuminant_gains(strong)
    assert gains.min() >= cc.WB_GAIN_LIMITS[0] and gains.max() <= cc.WB_GAIN_LIMITS[1]


def test_no_correction_when_one_colour_fills_the_view():
    """A red wall is not a red light: gray-world would tint every garment."""
    frame = person_frame(SWATCHES["white"], SWATCHES["black"], background=(40, 40, 175))
    assert np.allclose(illuminant_gains(frame), 1.0)
    assert describe_clothing(frame, BOX, method="lab").upper.color == "white"


def test_dark_navy_is_blue_not_black():
    navy = (70, 25, 20)                                             # BGR
    frame = person_frame(navy, SWATCHES["gray"], background=(170, 170, 170))
    assert describe_clothing(frame, BOX, method="lab").upper.color == "blue"


def test_background_seen_through_the_box_is_removed():
    """A narrow torso (person turned sideways): the wall fills the edges of the sampled band."""
    rng = np.random.default_rng(3)
    wall = (60, 150, 60)                                            # green wall, BGR
    frame = np.clip(np.array(wall, np.int16) + rng.integers(-8, 9, (480, 640, 3)), 0, 255).astype(np.uint8)
    x1, y1, x2, y2 = BOX
    w, h = x2 - x1, y2 - y1
    frame[y1:int(y1 + 0.14 * h), int(x1 + 0.35 * w):int(x1 + 0.65 * w)] = (140, 170, 220)
    torso = (int(x1 + 0.36 * w), int(y1 + 0.17 * h), int(x1 + 0.64 * w), int(y1 + 0.52 * h))
    frame[torso[1]:torso[3], torso[0]:torso[2]] = (30, 30, 200)    # red shirt, only 28 % of the width
    frame[int(y1 + 0.52 * h):y2, int(x1 + 0.25 * w):int(x1 + 0.75 * w)] = (40, 40, 40)
    lab = describe_clothing(frame, BOX, method="lab").upper
    assert lab.color == "red", lab.reason


def test_striped_shirt_claims_nothing():
    frame = person_frame(SWATCHES["red"], SWATCHES["black"])
    x1, y1, x2, y2 = BOX
    for y in range(int(y1 + 0.17 * (y2 - y1)), int(y1 + 0.54 * (y2 - y1))):
        if (y // 5) % 2:
            frame[y, x1:x2] = SWATCHES["white"]
    assert describe_clothing(frame, BOX, method="lab").upper.color is None


def test_dim_scene_needs_a_clearer_majority():
    frame = (person_frame(SWATCHES["blue"], SWATCHES["black"]).astype(np.float32) * 0.55).astype(np.uint8)
    r = describe_clothing(frame, BOX, method="lab")
    assert r.upper.color in ("blue", None)


def test_hsv_method_is_unchanged_by_default():
    frame = person_frame(SWATCHES["green"], SWATCHES["blue"])
    assert describe_clothing(frame, BOX).upper.color == "green"
    assert describe_clothing.__kwdefaults__["method"] == "hsv"
