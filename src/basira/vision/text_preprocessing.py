"""
vision/text_preprocessing.py — Image quality checks and OpenCV preprocessing for OCR.

    assess_quality(frame)        → Quality: blur / darkness / glare / tilt / "is there text?"
    prepare(frame, mode, quality)→ Prepared: the image the OCR engine gets, plus how it was made
    alternative(prepared, ...)   → a second variant (binarised, or turned 180°) for a weak first pass

Every step is conditional: it runs only when the measurement says it should
help, because each one costs time on the Pi and some (thresholding, heavy
denoising) make clean text *worse* for Tesseract, which binarises internally.
Which steps really help is measured with `python -m basira.tools.ocr_bench
--variants` on labelled images, not assumed.

Thresholds are on a frame scaled to ANALYSIS_WIDTH so they don't depend on the
camera resolution. Nothing here writes to disk.
"""

import math
from dataclasses import dataclass, field

import cv2
import numpy as np

from ..config import Config

ANALYSIS_WIDTH = 640     # sharpness / brightness / skew
TEXT_WIDTH     = 1024    # finding text regions: small print vanishes at lower resolution


@dataclass
class Quality:
    sharpness: float          # contrast-normalised edge sharpness, see sharpness_of()
    brightness: float         # mean grey level 0-255
    contrast: float           # local edge contrast 0-255 (99.5th percentile of the 3x3 gradient)
    glare: float              # fraction of saturated pixels
    text_coverage: float      # fraction of the frame that looks like text strokes
    skew_deg: float           # estimated text-line angle; 0 = level
    char_height: float        # estimated text height in px at full resolution (0 = unknown)
    issues: list = field(default_factory=list)   # blurry | dark | glare | tilted | no_text_visible

    @property
    def usable(self):
        """False when the frame is too poor to be worth OCR at all (we ask the user to adjust)."""
        return not ({"dark", "blurry"} & set(self.issues)) or self.text_coverage >= 0.02


@dataclass
class Prepared:
    image: np.ndarray            # what the OCR engine reads (grey or binary)
    steps: list                  # e.g. ["gray", "crop", "clahe", "deskew(-4.0)", "upscale(2.0)"]
    scale: float = 1.0           # processed px per original px
    offset: tuple = (0, 0)       # crop origin in the original frame
    geometric: bool = False      # rotated / warped: boxes no longer map back by scale + offset

    def to_original(self, bbox):
        """Box in the captured frame, or None after rotation / perspective correction."""
        if self.geometric:
            return None
        x, y, w, h = bbox
        s = self.scale or 1.0
        return (int(x / s + self.offset[0]), int(y / s + self.offset[1]), int(w / s), int(h / s))


def to_gray(frame):
    if frame.ndim == 2:
        return frame
    if frame.shape[2] == 4:
        return cv2.cvtColor(frame, cv2.COLOR_BGRA2GRAY)
    return cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)


def _resize_to_width(gray, width):
    h, w = gray.shape[:2]
    if w <= width:
        return gray, 1.0
    s = width / w
    return cv2.resize(gray, (width, max(1, int(h * s))), interpolation=cv2.INTER_AREA), s


def _gradient(gray):
    return cv2.morphologyEx(gray, cv2.MORPH_GRADIENT, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))


def _edge_level(grad):
    """Typical contrast of the edges present (0-255), or 0 when there are hardly any edges.
    Taken over edge pixels only, so a small label in a large empty frame still counts."""
    edges = grad[grad > 15]
    if edges.size < max(20, 0.0002 * grad.size):
        return 0.0
    return float(np.percentile(edges, 90))


def edge_contrast(gray):
    """Local ink-to-background contrast at the edges (0-255); works for sparse small text."""
    return _edge_level(_gradient(gray))


def text_mask(gray):
    """Binary mask of likely text strokes, joined into words/lines (white = text)."""
    grad = _gradient(gray)
    if _edge_level(grad) < 20:   # no real edges: Otsu on noise would "find" text everywhere
        return np.zeros_like(gray)
    _t, bw = cv2.threshold(grad, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    k = max(3, gray.shape[1] // 80)
    return cv2.morphologyEx(bw, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (k, 1)))


def _text_components(mask):
    """Bounding boxes (x, y, w, h) of mask components shaped like words or lines."""
    n, _labels, stats, _c = cv2.connectedComponentsWithStats(mask, connectivity=8)
    H, W = mask.shape[:2]
    boxes = []
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        if h < 4 or w < 6 or h > 0.5 * H or w > 0.98 * W:
            continue
        fill = area / float(w * h)
        if 0.2 <= fill <= 0.95 and w >= 0.8 * h:          # wide-ish, partly filled: like text
            boxes.append((x, y, w, h))
    return boxes


def _profile_score(mask, angle):
    """Variance of the row sums after rotating by `angle`: highest when text lines are level."""
    h, w = mask.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    rows = cv2.warpAffine(mask, m, (w, h), flags=cv2.INTER_NEAREST).sum(axis=1, dtype=np.float64)
    return float(np.var(rows))


def _skew_from_mask(mask, limit=45):
    """Text-line angle in degrees (+ = text rises to the right) by projection profile; 0 if unclear."""
    if not mask.any():
        return 0.0
    coarse = max(range(-limit, limit + 1, 3), key=lambda a: _profile_score(mask, a))
    fine = [coarse + d / 2 for d in range(-6, 7)]
    best = max(fine, key=lambda a: _profile_score(mask, a))
    return float(best)


def sharpness_of(gray):
    """
    Edge sharpness independent of contrast: mean |Laplacian| at the strongest edges divided
    by their local contrast, x100. Sharp print ~70, faded but sharp print ~70, a 9 px
    Gaussian blur ~32, heavy blur ~13. (Plain Laplacian variance would call faded print blurry.)
    """
    grad = _gradient(gray)
    edge = _edge_level(grad)
    if edge < 10:
        return 0.0
    mask = grad >= edge * 0.5
    lap = np.abs(cv2.Laplacian(gray, cv2.CV_64F))
    return float(lap[mask].mean() / edge * 100)


def assess_quality(frame):
    gray = to_gray(frame)
    small, s = _resize_to_width(gray, ANALYSIS_WIDTH)
    sharpness  = sharpness_of(small)
    brightness = float(np.mean(small))
    # Local contrast at up to 1280 px: shrinking further would wash out small print
    contrast   = edge_contrast(_resize_to_width(gray, 1280)[0])
    glare      = float(np.mean(small >= 250))
    medium, sm = _resize_to_width(gray, TEXT_WIDTH)
    mask = text_mask(medium)
    boxes = _text_components(mask)
    coverage = float(sum(w * h for _x, _y, w, h in boxes)) / float(medium.size)
    skew_mask = cv2.resize(mask, (small.shape[1], small.shape[0]), interpolation=cv2.INTER_NEAREST)
    skew = -_skew_from_mask(skew_mask) if boxes else 0.0   # image y grows down: flip to math convention
    heights = sorted(h for _x, _y, _w, h in boxes)
    char_h = float(heights[len(heights) // 2] / sm) if heights else 0.0

    issues = []
    if brightness < Config.OCR_DARK_LEVEL:
        issues.append("dark")
    if sharpness < Config.OCR_BLUR_THRESHOLD and contrast >= 20:   # a featureless frame isn't "blurry"
        issues.append("blurry")
    if Config.OCR_GLARE_FRACTION < glare < 0.6:   # a fully white frame is a white page, not a glare spot
        issues.append("glare")
    if abs(skew) > Config.OCR_MAX_SKEW_DEG:
        issues.append("tilted")
    if coverage < 0.002:
        issues.append("no_text_visible")
    return Quality(sharpness=round(sharpness, 1), brightness=round(brightness, 1), contrast=round(contrast, 1),
                   glare=round(glare, 4), text_coverage=round(coverage, 4), skew_deg=round(skew, 1),
                   char_height=round(char_h, 1), issues=issues)


# ── Preprocessing steps ───────────────────────────────

def crop_to_text(gray, margin=0.04):
    """(cropped, (x, y)) around the text-like components, or (gray, (0, 0)) if no gain."""
    small, s = _resize_to_width(gray, TEXT_WIDTH)
    boxes = _text_components(text_mask(small))
    if not boxes:
        return gray, (0, 0)
    x0 = min(b[0] for b in boxes); y0 = min(b[1] for b in boxes)
    x1 = max(b[0] + b[2] for b in boxes); y1 = max(b[1] + b[3] for b in boxes)
    H, W = small.shape[:2]
    mx, my = int(margin * W), int(margin * H)
    x0, y0, x1, y1 = max(0, x0 - mx), max(0, y0 - my), min(W, x1 + mx), min(H, y1 + my)
    if (x1 - x0) * (y1 - y0) > 0.8 * W * H:
        return gray, (0, 0)
    X0, Y0, X1, Y1 = (int(round(v / s)) for v in (x0, y0, x1, y1))
    return gray[Y0:Y1, X0:X1], (X0, Y0)


def rotate(gray, angle_deg):
    """Rotate about the centre, growing the canvas so no text is cut off; border = white-ish."""
    h, w = gray.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angle_deg, 1.0)
    cos, sin = abs(m[0, 0]), abs(m[0, 1])
    nw, nh = int(h * sin + w * cos), int(h * cos + w * sin)
    m[0, 2] += nw / 2 - w / 2
    m[1, 2] += nh / 2 - h / 2
    border = int(np.median(gray))
    return cv2.warpAffine(gray, m, (nw, nh), flags=cv2.INTER_CUBIC, borderValue=border)


def _order_quad(pts):
    pts = pts.reshape(4, 2).astype(np.float32)
    s, d = pts.sum(1), np.diff(pts, axis=1).ravel()
    return np.array([pts[np.argmin(s)], pts[np.argmin(d)], pts[np.argmax(s)], pts[np.argmax(d)]], np.float32)


def find_page(gray):
    """Four corners of a page / card filling >= 25% of the frame, or None."""
    small, s = _resize_to_width(gray, ANALYSIS_WIDTH)
    edges = cv2.Canny(cv2.GaussianBlur(small, (5, 5), 0), 50, 150)
    edges = cv2.dilate(edges, np.ones((3, 3), np.uint8))
    contours, _h = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    for c in sorted(contours, key=cv2.contourArea, reverse=True)[:5]:
        if cv2.contourArea(c) < 0.25 * small.size:
            break
        approx = cv2.approxPolyDP(c, 0.02 * cv2.arcLength(c, True), True)
        if len(approx) == 4 and cv2.isContourConvex(approx):
            return _order_quad(approx) / s
    return None


def warp_page(gray, quad):
    tl, tr, br, bl = quad
    w = int(max(np.linalg.norm(br - bl), np.linalg.norm(tr - tl)))
    h = int(max(np.linalg.norm(tr - br), np.linalg.norm(tl - bl)))
    if w < 50 or h < 50:
        return None
    dst = np.array([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]], np.float32)
    return cv2.warpPerspective(gray, cv2.getPerspectiveTransform(quad, dst), (w, h), flags=cv2.INTER_CUBIC)


def clahe(gray):
    return cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)


def binarize(gray):
    """Adaptive threshold: helps with uneven light / shadows / glare, hurts clean print."""
    block = max(15, (min(gray.shape[:2]) // 30) | 1)
    return cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, block, 10)


def prepare(frame, mode="text", quality=None):
    """The first-pass OCR image for `mode` ("sign" | "text" | "document")."""
    quality = quality or assess_quality(frame)
    gray = to_gray(frame)
    steps, scale, offset, geometric = ["gray"], 1.0, (0, 0), False

    if mode == "document" and Config.OCR_PERSPECTIVE:
        quad = find_page(gray)
        warped = warp_page(gray, quad) if quad is not None else None
        if warped is not None:
            gray, geometric = warped, True
            steps.append("perspective")

    if not geometric and Config.OCR_CROP_TO_TEXT:
        cropped, offset = crop_to_text(gray)
        if cropped is not gray and cropped.size:
            gray = cropped
            steps.append("crop")

    if "dark" in quality.issues or quality.contrast < Config.OCR_LOW_CONTRAST:
        if "dark" in quality.issues:
            gray = cv2.medianBlur(gray, 3)       # dark frames are noisy; a cheap denoise first
            steps.append("denoise")
        gray = clahe(gray)
        steps.append("clahe")

    if Config.OCR_DESKEW and 1.0 <= abs(quality.skew_deg) <= Config.OCR_MAX_SKEW_DEG:
        gray = rotate(gray, -quality.skew_deg)
        geometric = True
        steps.append(f"deskew({quality.skew_deg:+.1f})")

    # Tesseract reads best at a cap height of roughly 20-40 px
    target = Config.OCR_TARGET_CHAR_PX
    if quality.char_height and quality.char_height < target * 0.7:
        factor = min(Config.OCR_MAX_UPSCALE, target / quality.char_height)
        h, w = gray.shape[:2]
        if factor >= 1.25 and h * w * factor * factor <= Config.OCR_MAX_PIXELS:
            gray = cv2.resize(gray, (int(w * factor), int(h * factor)), interpolation=cv2.INTER_CUBIC)
            scale = factor
            steps.append(f"upscale({factor:.1f})")

    h, w = gray.shape[:2]
    if h * w > Config.OCR_MAX_PIXELS:                # bound the OCR time on big stills
        f = math.sqrt(Config.OCR_MAX_PIXELS / float(h * w))
        gray = cv2.resize(gray, (max(1, int(w * f)), max(1, int(h * f))), interpolation=cv2.INTER_AREA)
        scale *= f
        steps.append(f"downscale({f:.2f})")
    return Prepared(gray, steps, scale, offset, geometric)


def alternative(prepared, quality, tried):
    """A second variant worth one more OCR pass, or None. `tried` = names already used."""
    if "binarize" not in tried and ({"glare", "dark"} & set(quality.issues)
                                    or quality.contrast < Config.OCR_LOW_CONTRAST):
        return Prepared(binarize(prepared.image), prepared.steps + ["binarize"], prepared.scale,
                        prepared.offset, prepared.geometric), "binarize"
    if "rotate180" not in tried:
        return Prepared(cv2.rotate(prepared.image, cv2.ROTATE_180), prepared.steps + ["rotate180"],
                        prepared.scale, prepared.offset, True), "rotate180"
    if "binarize" not in tried:
        return Prepared(binarize(prepared.image), prepared.steps + ["binarize"], prepared.scale,
                        prepared.offset, prepared.geometric), "binarize"
    return None
