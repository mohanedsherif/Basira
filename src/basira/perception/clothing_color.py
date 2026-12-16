"""
perception/clothing_color.py — Clothing colours of a detected person (PROTOTYPE, off by default).

Status: an unvalidated prototype. It is switched on only with BASIRA_CLOTHING_COLOR_ENABLED=true
and has NOT been checked against real Raspberry Pi camera frames yet (docs/clothing_color.md).

No pose or segmentation model is installed, so the clothing regions come from the person's
YOLO box alone:

* upper body: a band below the head, the central half of the box width (arms and background
  at the sides are left out). With the whole body visible the band is 20-45 % of the box
  height; with the legs cut off by the frame it is placed from the box WIDTH (head height is
  about half a shoulder width), because the box height no longer says where the chest is.
* lower body: upper thighs/hips, only when the box shows the whole standing body (not cut at
  the bottom, tall and narrow). Otherwise it is not guessed.

Every step prefers saying nothing to saying a wrong colour: the frame must be lit well enough,
the box must be large and not cut off at the side or (for the upper body) the top, pixels
covered by another detection are removed, a patterned or mixed region has no colour, an
orange/brown/pink lower region that is mostly skin-toned is dropped (bare legs), and the
detector speaks a colour only after it came out the same in several samples
(ClothingColorTracker).

Pure NumPy/OpenCV, a few hundred pixels per region: well under a millisecond per person.

Two methods (BASIRA_CLOTHING_METHOD), compared on the same images by
scripts/evaluation/evaluate_clothing_color.py:

* "hsv" (the first prototype): fixed HSV hue bands, no lighting correction.
* "lab" (phase 1): (1) the frame's colour cast is estimated (shades-of-gray, p = 6, on a small
  copy, clipped and near-black pixels left out) and removed with clamped per-channel gains, so a
  white shirt under warm indoor light is not "orange"; (2) pixels are classified in CIELAB by the
  nearest of several reference shades per colour, with lightness weighted down so a shadow
  changes the colour less than in HSV, and a pixel far from every reference counts as no
  colour; (3) pixels that match the background just beside the person (seen through the box
  when the person is turned or has their arms out) are removed before counting.
"""

from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass, field

import cv2
import numpy as np

# Names in the order they are reported; Arabic as a predicate ("لونها أزرق"), masculine form.
CLOTHING_COLORS = {
    "red": "أحمر", "orange": "برتقالي", "yellow": "أصفر", "green": "أخضر", "blue": "أزرق",
    "purple": "بنفسجي", "pink": "وردي", "brown": "بني", "black": "أسود", "white": "أبيض",
    "gray": "رمادي",
}
_NAMES = tuple(CLOTHING_COLORS)
_INDEX = {name: i for i, name in enumerate(_NAMES)}

# Region geometry (fractions). Provisional: tune with recorded Pi frames.
UPPER_FULL_BODY = (0.20, 0.45)     # of box height, when the whole body is in view
UPPER_FROM_WIDTH = (0.70, 1.50)    # of box width below the box top, when the legs are cut off
UPPER_X = (0.25, 0.75)             # of box width
LOWER_Y = (0.58, 0.75)             # of box height: hips and upper thighs
LOWER_X = (0.30, 0.70)
FULL_BODY_ASPECT = 1.8             # height / width of a box that shows a standing person
EDGE_MARGIN = 0.02                 # a box this close to a frame edge is cut off there
SAMPLE_SIDE = 32                   # regions are sampled (nearest pixel, no averaging) to this
MIN_REGION_PIXELS = 120            # usable pixels left after masking
MIN_VISIBLE_SHARE = 0.6            # of a region that must be free of other detections

# Pixel classification thresholds (OpenCV HSV: H 0-179, S and V 0-255).
BLACK_V = 50                       # darker than this is black whatever the hue
ACHROMATIC_S = 45                  # less saturated than this has no hue ...
ACHROMATIC_CHROMA = 25             # ... nor does a dark pixel with little colour (S*V/255)
ACHROMATIC_BLACK_V = 65
WHITE_V = 170
OVEREXPOSED_V = 250

# Skin in YCrCb (a common skin-detection range). Used only as a guard against reporting bare
# skin as orange/brown/pink clothing.
SKIN_CR = (133, 173)
SKIN_CB = (77, 127)
SKIN_TONED = frozenset(("orange", "brown", "pink"))


@dataclass
class RegionColor:
    color: str | None              # None = no colour is claimed
    share: float = 0.0             # share of the usable pixels with that colour
    reason: str = ""               # why nothing was claimed, or how strong the claim is
    histogram: dict = field(default_factory=dict)


@dataclass
class ClothingResult:
    upper: RegionColor
    lower: RegionColor
    scene_brightness: float = 0.0


def classify_pixels(hsv):
    """HSV pixels (N, 3) uint8 -> colour index per pixel (N,)."""
    h = hsv[:, 0].astype(np.int32)
    s = hsv[:, 1].astype(np.int32)
    v = hsv[:, 2].astype(np.int32)
    chroma = s * v // 255
    out = np.full(len(hsv), _INDEX["gray"], np.int8)

    achromatic = (s < ACHROMATIC_S) | (chroma < ACHROMATIC_CHROMA)
    out[achromatic & (v >= WHITE_V)] = _INDEX["white"]
    out[achromatic & (v < ACHROMATIC_BLACK_V)] = _INDEX["black"]

    c = ~achromatic
    red = c & ((h < 8) | (h >= 170))
    orange = c & (h >= 8) & (h < 22)
    yellow = c & (h >= 22) & (h < 34)
    out[red] = _INDEX["red"]
    out[red & (v >= 170) & (s < 120)] = _INDEX["pink"]           # light red
    out[orange] = _INDEX["orange"]
    out[orange & (v < 150)] = _INDEX["brown"]                    # dark orange
    out[yellow] = _INDEX["yellow"]
    out[yellow & (v < 120)] = _INDEX["brown"]                    # dark yellow / khaki
    out[c & (h >= 34) & (h < 86)] = _INDEX["green"]
    out[c & (h >= 86) & (h < 130)] = _INDEX["blue"]
    out[c & (h >= 130) & (h < 150)] = _INDEX["purple"]
    magenta = c & (h >= 150) & (h < 170)
    out[magenta] = _INDEX["pink"]
    out[magenta & (v < 110)] = _INDEX["purple"]

    out[v < BLACK_V] = _INDEX["black"]
    return out


# ── "lab" method ─────────────────────────────────────────────────────────

# Reference shades, sRGB. Several per colour: dark, mid and light garments. Kept separate from
# the evaluation colours (scripts/evaluation/evaluate_clothing_color.py uses other shades).
_REFERENCE_RGB = {
    "red": [(200, 30, 30), (150, 20, 25), (225, 55, 50), (115, 18, 22)],
    "orange": [(240, 130, 30), (250, 155, 70), (215, 105, 25)],
    "yellow": [(240, 220, 40), (250, 235, 100), (215, 185, 35), (190, 165, 30)],
    "green": [(40, 150, 60), (30, 100, 40), (110, 185, 85), (60, 120, 70), (25, 70, 40)],
    "blue": [(30, 80, 200), (25, 45, 125), (70, 130, 220), (25, 30, 80), (75, 125, 175), (110, 160, 210)],
    "purple": [(120, 50, 160), (75, 30, 105), (155, 100, 195)],
    "pink": [(240, 150, 180), (245, 105, 175), (230, 120, 150), (250, 195, 205)],
    "brown": [(120, 70, 30), (90, 55, 30), (150, 105, 65), (70, 45, 25), (175, 140, 100)],
}
LAB_ACHROMATIC_C = 11.0          # chroma (a*, b* units) below this: black, gray or white ...
LAB_ACHROMATIC_REL = 0.17        # ... or below this share of L* (a slightly tinted white stays white)
LAB_BLACK_L = 27.0               # L* (0-100) of an achromatic pixel below this: black
LAB_WHITE_L = 72.0               # ... at or above this: white
LAB_DARK_L = 9.0                 # darker than this is black whatever its chroma
LAB_LIGHTNESS_WEIGHT = 0.35      # weight of L* in the distance to a reference (shadows)
LAB_MAX_DISTANCE = 32.0          # farther than this from every reference: no colour
BACKGROUND_DELTA_E = 12.0        # a region pixel this close to the background beside the box goes
WB_GAIN_LIMITS = (0.75, 1.35)    # colour-cast correction never more than this per channel
WB_DOMINANT_HUE_SHARE = 0.30     # one VIVID hue covering this much of the frame: no correction
WB_VIVID_CHROMA = 38.0           # painted walls/foliage are vivid; a light's residual cast is milder
DIM_SCENE_BRIGHTNESS = 85.0      # scene median V below this ...
DIM_MIN_SHARE = 0.70             # ... needs this share for any colour (colours drift in the dark)
UNKNOWN_INDEX = -1


def _to_lab(bgr_pixels):
    """(N, 3) uint8 BGR -> (N, 3) float L* 0-100, a*, b*."""
    lab = cv2.cvtColor(np.asarray(bgr_pixels, np.uint8).reshape(-1, 1, 3), cv2.COLOR_BGR2LAB)
    lab = lab.reshape(-1, 3).astype(np.float32)
    return np.stack([lab[:, 0] * 100 / 255, lab[:, 1] - 128, lab[:, 2] - 128], axis=1)


def _reference_table():
    names, labs = [], []
    for name, shades in _REFERENCE_RGB.items():
        for r, g, b in shades:
            names.append(_INDEX[name])
            labs.append(_to_lab([(b, g, r)])[0])
    return np.array(names, np.int8), np.array(labs, np.float32)


_REF_NAMES, _REF_LAB = _reference_table()


def illuminant_gains(frame):
    """Per-channel (B, G, R) gains that remove the frame's colour cast (shades-of-gray, p = 6).
    Clipped and near-black pixels are left out; gains are clamped so a scene dominated by one
    colour (a red wall) cannot be pushed far off."""
    small = cv2.resize(frame, (80, 60), interpolation=cv2.INTER_AREA).reshape(-1, 3)
    # Gray-world assumes the scene averages to gray. A wall or hedge of one saturated colour
    # filling the view breaks that: "correcting" it would tint every garment. Then: no correction.
    lab = _to_lab(small)
    chroma = np.hypot(lab[:, 1], lab[:, 2])
    hue = np.degrees(np.arctan2(lab[:, 2], lab[:, 1])) % 360
    vivid = hue[chroma > WB_VIVID_CHROMA]
    if len(vivid):
        sectors = np.bincount((vivid // 45).astype(int), minlength=8)
        if sectors.max() / len(small) >= WB_DOMINANT_HUE_SHARE:
            return np.ones(3, np.float32)
    small = small.astype(np.float32)
    top, low = small.max(axis=1), small.min(axis=1)
    ok = (top < 250) & (top > 30) & (low > 5)
    if ok.sum() < 300:
        return np.ones(3, np.float32)
    est = np.power(np.mean(np.power(small[ok], 6), axis=0), 1 / 6)
    gains = est.mean() / np.maximum(est, 1e-3)
    return np.clip(gains, *WB_GAIN_LIMITS).astype(np.float32)


def apply_gains(pixels, gains):
    if gains is None:
        return pixels
    return np.clip(pixels.astype(np.float32) * gains, 0, 255).astype(np.uint8)


def classify_pixels_lab(lab):
    """CIELAB pixels (N, 3) -> colour index per pixel, UNKNOWN_INDEX for no clear colour."""
    L, a, b = lab[:, 0], lab[:, 1], lab[:, 2]
    chroma = np.hypot(a, b)
    out = np.full(len(lab), UNKNOWN_INDEX, np.int8)
    achromatic = (chroma < LAB_ACHROMATIC_C) | (chroma < LAB_ACHROMATIC_REL * L)
    out[achromatic] = _INDEX["gray"]
    out[achromatic & (L >= LAB_WHITE_L)] = _INDEX["white"]
    out[achromatic & (L < LAB_BLACK_L)] = _INDEX["black"]
    chromatic = ~achromatic
    if chromatic.any():
        d = lab[chromatic][:, None, :] - _REF_LAB[None, :, :]
        d[:, :, 0] *= LAB_LIGHTNESS_WEIGHT
        dist = np.sqrt((d ** 2).sum(axis=2))
        nearest = dist.argmin(axis=1)
        labels = _REF_NAMES[nearest].copy()
        labels[dist[np.arange(len(nearest)), nearest] > LAB_MAX_DISTANCE] = UNKNOWN_INDEX
        out[chromatic] = labels
    out[L < LAB_DARK_L] = _INDEX["black"]
    return out


def background_lab(frame, box, gains=None):
    """Median CIELAB colour of two strips just left and right of the person box, or None."""
    h, w = frame.shape[:2]
    x1, y1, x2, y2 = (int(v) for v in box)
    width = max(4, (x2 - x1) // 6)
    ys = slice(max(0, y1 + (y2 - y1) // 5), min(h, y1 + (y2 - y1) // 2))
    strips = [frame[ys, max(0, x1 - width):max(0, x1 - 2)], frame[ys, min(w, x2 + 2):min(w, x2 + width)]]
    pixels = [st.reshape(-1, 3) for st in strips if st.size]
    if not pixels:
        return None
    pixels = np.concatenate(pixels)
    if len(pixels) < 30:
        return None
    return np.median(_to_lab(apply_gains(pixels, gains)), axis=0)


def scene_brightness(frame):
    """Median brightness (HSV V, 0-255) of the whole frame, on a small copy."""
    small = cv2.resize(frame, (64, 48), interpolation=cv2.INTER_AREA)
    return float(np.median(cv2.cvtColor(small, cv2.COLOR_BGR2HSV)[:, :, 2]))


def _region_color(frame, rect, blockers, min_share, min_margin, skin_guard, method="hsv",
                  gains=None, background=None):
    """Dominant colour of `rect` (x1, y1, x2, y2 in pixels), ignoring pixels inside `blockers`."""
    x1, y1, x2, y2 = rect
    if x2 - x1 < 4 or y2 - y1 < 4:
        return RegionColor(None, reason="region too small")
    roi = frame[y1:y2, x1:x2]
    # Nearest-pixel sampling keeps real colours: averaging red and white stripes would
    # invent pink.
    sample = cv2.resize(roi, (SAMPLE_SIDE, SAMPLE_SIDE), interpolation=cv2.INTER_NEAREST)

    keep = np.ones((SAMPLE_SIDE, SAMPLE_SIDE), bool)
    ys = y1 + (np.arange(SAMPLE_SIDE) + 0.5) * (y2 - y1) / SAMPLE_SIDE
    xs = x1 + (np.arange(SAMPLE_SIDE) + 0.5) * (x2 - x1) / SAMPLE_SIDE
    for bx1, by1, bx2, by2 in blockers:
        rows = (ys >= by1) & (ys < by2)
        cols = (xs >= bx1) & (xs < bx2)
        keep &= ~np.outer(rows, cols)
    visible = keep.mean()
    if visible < MIN_VISIBLE_SHARE:
        return RegionColor(None, reason=f"overlapped by another detection ({1 - visible:.0%} covered)")

    pixels = sample[keep]
    if len(pixels) < MIN_REGION_PIXELS:
        return RegionColor(None, reason="too few visible pixels")
    hsv = cv2.cvtColor(pixels.reshape(-1, 1, 3), cv2.COLOR_BGR2HSV).reshape(-1, 3)
    # Clipped to white: every channel at the top (bright AND unsaturated). A vivid orange has
    # V near 255 too, but keeps its saturation.
    if ((hsv[:, 2] >= OVEREXPOSED_V) & (hsv[:, 1] < 30)).mean() > 0.3:
        return RegionColor(None, reason="overexposed")

    if method == "lab":
        lab = _to_lab(apply_gains(pixels, gains))
        if background is not None:
            near_bg = np.sqrt(((lab - background) ** 2).sum(axis=1)) < BACKGROUND_DELTA_E
            # Remove background seen through the box, unless it would remove most of the region
            # (then the garment simply has the colour of the wall behind: keep the pixels).
            if 0 < near_bg.mean() <= 0.5:
                lab, pixels = lab[~near_bg], pixels[~near_bg]
                if len(pixels) < MIN_REGION_PIXELS // 2:
                    return RegionColor(None, reason="mostly background")
        labels = classify_pixels_lab(lab)
        counts = np.bincount(labels[labels >= 0], minlength=len(_NAMES))
        shares = counts / max(1, len(labels))          # unknown pixels count against the winner
    else:
        labels = classify_pixels(hsv)
        counts = np.bincount(labels, minlength=len(_NAMES))
        shares = counts / counts.sum()
    order = np.argsort(shares)[::-1]
    top, second = order[0], order[1]
    histogram = {_NAMES[i]: round(float(shares[i]), 3) for i in order if shares[i] >= 0.05}
    name, share = _NAMES[top], float(shares[top])
    if share < min_share or share - shares[second] < min_margin:
        return RegionColor(None, share, f"mixed or patterned ({_NAMES[top]} {share:.0%}, "
                                        f"{_NAMES[second]} {shares[second]:.0%})", histogram)

    if name in SKIN_TONED and skin_guard < 1.0:
        ycc = cv2.cvtColor(pixels[labels == top].reshape(-1, 1, 3), cv2.COLOR_BGR2YCrCb).reshape(-1, 3)
        skin = ((ycc[:, 1] >= SKIN_CR[0]) & (ycc[:, 1] <= SKIN_CR[1]) &
                (ycc[:, 2] >= SKIN_CB[0]) & (ycc[:, 2] <= SKIN_CB[1])).mean()
        if skin > skin_guard:
            return RegionColor(None, share, f"{name} looks like skin ({skin:.0%} skin-toned)", histogram)
    return RegionColor(name, share, f"{share:.0%} of the region", histogram)


def clothing_regions(box, frame_w, frame_h):
    """(upper_rect or None, lower_rect or None, reason) for a person box in pixels."""
    x1, y1, x2, y2 = box
    w, h = x2 - x1, y2 - y1
    mx, my = EDGE_MARGIN * frame_w, EDGE_MARGIN * frame_h
    if x1 <= mx or x2 >= frame_w - mx:
        return None, None, "person cut off at the side of the view"
    if y1 <= my:
        return None, None, "head cut off at the top of the view"
    bottom_cut = y2 >= frame_h - my

    def rect(fx, top, bottom):
        return (int(x1 + fx[0] * w), int(top), int(x1 + fx[1] * w), int(bottom))

    if bottom_cut:
        top, bottom = y1 + UPPER_FROM_WIDTH[0] * w, y1 + UPPER_FROM_WIDTH[1] * w
        if (min(bottom, y2) - top) < 0.6 * (bottom - top):
            return None, None, "too little of the body is in view"
        upper = rect(UPPER_X, top, min(bottom, y2))
    else:
        upper = rect(UPPER_X, y1 + UPPER_FULL_BODY[0] * h, y1 + UPPER_FULL_BODY[1] * h)

    lower = None
    if not bottom_cut and h >= FULL_BODY_ASPECT * w:
        lower = rect(LOWER_X, y1 + LOWER_Y[0] * h, y1 + LOWER_Y[1] * h)
    return upper, lower, ""


def describe_clothing(frame, box, others=(), *, min_box_height=0.25, min_scene_brightness=50.0,
                      min_share=0.55, min_margin=0.25, brightness=None, method="hsv", gains=None):
    """Clothing colours of one person.

    `box`: the person's (x1, y1, x2, y2) in frame pixels. `others`: boxes of every other
    detection in the frame; their pixels are not counted. `min_box_height`: share of the frame
    height below which the person is too far away to judge. `brightness`: scene_brightness()
    of this frame, if already computed. `method`: "hsv" or "lab" (module docstring). `gains`:
    illuminant_gains() of this frame for "lab", if already computed."""
    frame_h, frame_w = frame.shape[:2]
    if brightness is None:
        brightness = scene_brightness(frame)

    if brightness < min_scene_brightness:
        reason = f"too dark (brightness {brightness:.0f} < {min_scene_brightness:g})"
        return ClothingResult(RegionColor(None, reason=reason), RegionColor(None, reason=reason), brightness)
    x1, y1, x2, y2 = (int(round(v)) for v in box)
    x1, y1 = max(0, x1), max(0, y1)
    x2, y2 = min(frame_w, x2), min(frame_h, y2)
    if (y2 - y1) < min_box_height * frame_h:
        reason = "person too small (far away)"
        return ClothingResult(RegionColor(None, reason=reason), RegionColor(None, reason=reason), brightness)

    upper_rect, lower_rect, why = clothing_regions((x1, y1, x2, y2), frame_w, frame_h)
    if upper_rect is None:
        return ClothingResult(RegionColor(None, reason=why), RegionColor(None, reason=why), brightness)
    blockers = [tuple(b) for b in others]
    # No skin guard on the torso: brown cloth falls inside the skin range, and bare skin
    # across the middle of the chest is rare. Bare legs below are not, so the lower region
    # drops skin-toned results.
    extra = {}
    if method == "lab":
        if brightness < DIM_SCENE_BRIGHTNESS:
            min_share = max(min_share, DIM_MIN_SHARE)
        if gains is None:
            gains = illuminant_gains(frame)
        extra = {"method": "lab", "gains": gains, "background": background_lab(frame, (x1, y1, x2, y2), gains)}
    upper = _region_color(frame, upper_rect, blockers, min_share, min_margin, skin_guard=1.0, **extra)
    lower = (_region_color(frame, lower_rect, blockers, min_share, min_margin, skin_guard=0.6, **extra)
             if lower_rect is not None else RegionColor(None, reason="lower body not fully in view"))
    if upper.color is None:
        # The lower colour alone, with no upper one, is too easily a misplaced region.
        lower = RegionColor(None, reason="upper body unclear") if lower.color else lower
    return ClothingResult(upper, lower, brightness)


class ClothingColorTracker:
    """Per tracked person: a colour counts only after `required` of the last `window` samples
    agree. Samples are taken at most every `interval` seconds, so a stationary person costs
    little and one odd frame (someone walking past, a shadow) cannot decide."""

    def __init__(self, window=4, required=3, interval=0.3):
        self.window, self.required, self.interval = window, required, interval
        self._upper = deque(maxlen=window)
        self._lower = deque(maxlen=window)
        self.last_sample = float("-inf")
        self.announced = False
        self.last_result = None

    def due(self, now):
        return now - self.last_sample >= self.interval

    def add(self, result, now):
        self.last_sample = now
        self.last_result = result
        self._upper.append(result.upper.color)
        self._lower.append(result.lower.color)

    def _stable(self, samples):
        if len(samples) < self.required:
            return None
        color, n = Counter(samples).most_common(1)[0]
        return color if color is not None and n >= self.required else None

    def stable(self):
        """(upper, lower) colour names that held across samples; either may be None. A lower
        colour is only kept together with an upper one."""
        upper = self._stable(self._upper)
        return (upper, self._stable(self._lower)) if upper else (None, None)
