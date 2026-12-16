"""
Compare the clothing-colour methods ("hsv", the first prototype, and "lab", phase 1) on the SAME
images.

The images are SYNTHETIC, rendered here with a fixed seed: a standing person (skin-toned head,
neck and hands; plain garment on the torso and the legs; fabric texture and folds) in front of
a wall, under a set of conditions. No colour-labelled real Pi camera frames exist yet. These
numbers therefore rank the methods on the effects that are modelled (colour casts, dim light,
shadows, background seen through the box, patterned garments, two people); they are NOT the
accuracy on real people, which the plan's real-frame matrix must still measure.

Fairness rules:
  * garment colours are standard CSS/X11 named shades, not the "lab" method's reference shades;
  * conditions include scenes that break the gray-world assumption (a strongly coloured wall);
  * one --seed is for development; the report is made on another --seed, unchanged code.

    python scripts/evaluation/evaluate_clothing_color.py --seed 2 --out benchmarks/results/clothing_color
"""

from __future__ import annotations

import argparse
import itertools
import json
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from basira.perception.clothing_color import describe_clothing  # noqa: E402

W, H = 640, 480

# Named shades (RGB), CSS/X11 where a name exists. Deliberately not the method's references.
GARMENTS = {
    "red": [(220, 20, 60), (178, 34, 34), (139, 0, 0), (230, 10, 10), (170, 40, 40)],
    "orange": [(255, 140, 0), (255, 120, 20), (230, 110, 10), (255, 160, 50)],
    "yellow": [(255, 215, 0), (255, 255, 0), (240, 230, 60), (225, 190, 30)],
    "green": [(34, 139, 34), (46, 139, 87), (0, 100, 0), (50, 205, 50), (107, 142, 35)],
    "blue": [(65, 105, 225), (0, 0, 128), (70, 130, 180), (30, 144, 255), (25, 25, 112), (21, 96, 189)],
    "purple": [(128, 0, 128), (75, 0, 130), (102, 51, 153), (147, 112, 219)],
    "pink": [(255, 105, 180), (255, 192, 203), (255, 182, 193), (219, 112, 147), (255, 20, 147)],
    "brown": [(139, 69, 19), (160, 82, 45), (101, 67, 33), (111, 78, 55)],
    "black": [(15, 15, 15), (30, 30, 32), (40, 38, 45)],
    "white": [(245, 245, 245), (255, 255, 250), (235, 235, 230)],
    "gray": [(128, 128, 128), (169, 169, 169), (105, 105, 105), (150, 150, 155)],
}
SKIN = [(255, 219, 172), (224, 172, 105), (198, 134, 66), (141, 85, 36), (92, 51, 23)]
# Residual colour casts the camera's own white balance did not remove (RGB gains).
ILLUMINANTS = {"neutral": (1.0, 1.0, 1.0), "warm_indoor": (1.25, 1.0, 0.68),
               "cool_led": (0.88, 1.0, 1.15), "shade": (0.85, 0.96, 1.22)}
BACKGROUNDS = {"gray_wall": (128, 126, 120), "beige_wall": (200, 190, 170),
               "red_wall": (170, 40, 40), "green_hedge": (50, 110, 45), "blue_door": (40, 70, 150)}
EXPOSURES = {"normal": 1.0, "dim": 0.45}
SHADOWS = ("none", "side_shadow")
POSES = ("frontal", "sideways")          # sideways: background visible inside the torso band


def texture(shape, rng, folds=True):
    """Multiplicative fabric texture: fine noise and soft vertical folds."""
    h, w = shape
    t = 1 + rng.normal(0, 0.04, (h, w))
    if folds:
        x = np.arange(w)
        t *= 0.88 + 0.12 * np.cos(2 * np.pi * x / rng.uniform(18, 40) + rng.uniform(0, 6))[None, :]
    return t


def fill(img, x1, y1, x2, y2, rgb, rng, folds=True):
    x1, y1, x2, y2 = (int(v) for v in (x1, y1, x2, y2))
    bgr = np.array(rgb[::-1], np.float32)
    img[y1:y2, x1:x2] = bgr[None, None, :] * texture((y2 - y1, x2 - x1), rng, folds)[:, :, None]


def stripes(img, x1, y1, x2, y2, a, b, rng, period=10):
    x1, y1, x2, y2 = (int(v) for v in (x1, y1, x2, y2))
    for y in range(y1, y2):
        rgb = a if ((y - y1) // (period // 2)) % 2 == 0 else b
        img[y, x1:x2] = np.array(rgb[::-1], np.float32)


def render(rng, upper, lower, condition, box=(250, 60, 390, 460), second=None):
    """Returns (BGR uint8 frame, person boxes). upper/lower: RGB, or ("stripes", a, b)."""
    illum, background, exposure, shadow, pose = condition
    img = np.empty((H, W, 3), np.float32)
    bg = np.array(BACKGROUNDS[background][::-1], np.float32)
    img[:] = bg * texture((H, W), rng, folds=False)[:, :, None]
    img[int(H * 0.8):] *= 0.8                                      # floor
    boxes = []
    for person_box, (up, lo) in [(box, (upper, lower))] + ([second] if second else []):
        x1, y1, x2, y2 = person_box
        w, h = x2 - x1, y2 - y1
        skin = SKIN[rng.integers(len(SKIN))]
        torso_w = 0.42 if pose == "sideways" else 0.80
        tx1, tx2 = x1 + (1 - torso_w) / 2 * w, x2 - (1 - torso_w) / 2 * w
        fill(img, x1 + 0.33 * w, y1, x2 - 0.33 * w, y1 + 0.14 * h, skin, rng, folds=False)   # head
        fill(img, x1 + 0.42 * w, y1 + 0.14 * h, x2 - 0.42 * w, y1 + 0.17 * h, skin, rng, folds=False)
        torso = (tx1, y1 + 0.17 * h, tx2, y1 + 0.52 * h)
        if isinstance(up, tuple) and up and up[0] == "stripes":
            stripes(img, *torso, up[1], up[2], rng)
        else:
            fill(img, *torso, up, rng)
        if pose == "frontal":                                       # arms with sleeves, hands
            fill(img, x1, y1 + 0.18 * h, tx1, y1 + 0.45 * h, up if not isinstance(up, tuple) or up[0] != "stripes" else up[1], rng)
            fill(img, tx2, y1 + 0.18 * h, x2, y1 + 0.45 * h, up if not isinstance(up, tuple) or up[0] != "stripes" else up[1], rng)
            fill(img, x1, y1 + 0.45 * h, tx1, y1 + 0.52 * h, skin, rng, folds=False)
            fill(img, tx2, y1 + 0.45 * h, x2, y1 + 0.52 * h, skin, rng, folds=False)
        lx1, lx2 = x1 + 0.22 * w, x2 - 0.22 * w
        if isinstance(lo, tuple) and lo and lo[0] == "stripes":
            stripes(img, lx1, y1 + 0.52 * h, lx2, y1 + 0.95 * h, lo[1], lo[2], rng)
        else:
            fill(img, lx1, y1 + 0.52 * h, lx2, y1 + 0.95 * h, lo, rng)
        fill(img, lx1, y1 + 0.95 * h, lx2, y2, (30, 30, 30), rng, folds=False)                  # shoes
        if shadow == "side_shadow":
            ramp = np.linspace(0.45, 1.0, int(w))[None, :, None]
            img[int(y1):int(y2), int(x1):int(x1) + ramp.shape[1]] *= ramp
        boxes.append(person_box)
    img *= np.array(ILLUMINANTS[illum][::-1], np.float32)[None, None, :]
    img *= EXPOSURES[exposure]
    img += rng.normal(0, 4 if exposure == "normal" else 9, img.shape)
    img = np.clip(img, 0, 255).astype(np.uint8)
    ok, jpg = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 75])
    return cv2.imdecode(jpg, cv2.IMREAD_COLOR), boxes


def run(seed, methods, min_share=0.55):
    rng = np.random.default_rng(seed)
    conditions = list(itertools.product(ILLUMINANTS, BACKGROUNDS, EXPOSURES, SHADOWS, POSES))
    stats = {m: {"plain": [], "patterned": [], "two_people": [], "ms": []} for m in methods}
    for name, shades in GARMENTS.items():
        for condition in conditions:
            shade = shades[rng.integers(len(shades))]
            lower_name = list(GARMENTS)[rng.integers(len(GARMENTS))]
            lower = GARMENTS[lower_name][rng.integers(len(GARMENTS[lower_name]))]
            frame, boxes = render(rng, shade, lower, condition)
            for m in methods:
                started = time.perf_counter()
                r = describe_clothing(frame, boxes[0], method=m, min_share=min_share)
                stats[m]["ms"].append((time.perf_counter() - started) * 1000)
                stats[m]["plain"].append((name, r.upper.color, condition, "upper"))
                stats[m]["plain"].append((lower_name, r.lower.color, condition, "lower"))
    # Patterned garments: the right answer is no colour.
    names = list(GARMENTS)
    for condition in conditions[::2]:
        a, b = rng.choice(len(names), 2, replace=False)
        pa, pb = GARMENTS[names[a]][0], GARMENTS[names[b]][0]
        frame, boxes = render(rng, ("stripes", pa, pb), GARMENTS["black"][0], condition)
        for m in methods:
            stats[m]["patterned"].append(describe_clothing(frame, boxes[0], method=m, min_share=min_share).upper.color)
    # Two people side by side: each must get their own colour, never the other's.
    for condition in conditions[::3]:
        a, b = rng.choice(len(names), 2, replace=False)
        ca, cb = GARMENTS[names[a]][0], GARMENTS[names[b]][0]
        box_a, box_b = (150, 60, 290, 460), (350, 60, 490, 460)
        frame, boxes = render(rng, ca, (40, 40, 40), condition, box=box_a,
                              second=(box_b, (cb, (40, 40, 40))))
        for m in methods:
            ra = describe_clothing(frame, box_a, [box_b], method=m, min_share=min_share).upper.color
            rb = describe_clothing(frame, box_b, [box_a], method=m, min_share=min_share).upper.color
            stats[m]["two_people"] += [(names[a], ra, names[b]), (names[b], rb, names[a])]
    return stats


def summarise(stats):
    out = {}
    for m, s in stats.items():
        plain = s["plain"]
        claims = [(t, p) for t, p, _, _ in plain if p is not None]
        correct = sum(t == p for t, p in claims)
        per_colour = {}
        for colour in GARMENTS:
            truth = [(t, p) for t, p, _, _ in plain if t == colour]
            said = [(t, p) for t, p, _, _ in plain if p == colour]
            per_colour[colour] = {
                "samples": len(truth),
                "recall": round(sum(p == colour for _, p in truth) / len(truth), 3) if truth else None,
                "precision": round(sum(t == colour for t, _ in said) / len(said), 3) if said else None,
                "abstained": round(sum(p is None for _, p in truth) / len(truth), 3) if truth else None}
        by_factor = defaultdict(lambda: Counter())
        for t, p, cond, _ in plain:
            for factor, value in zip(("illuminant", "background", "exposure", "shadow", "pose"), cond):
                key = f"{factor}={value}"
                by_factor[key]["n"] += 1
                by_factor[key]["claimed"] += p is not None
                by_factor[key]["correct"] += p == t
        confusion = Counter((t, p) for t, p in claims if t != p)
        two = s["two_people"]
        out[m] = {
            "plain_regions": len(plain),
            "claim_rate": round(len(claims) / len(plain), 3),
            "precision": round(correct / len(claims), 3) if claims else None,
            "correct_of_all": round(correct / len(plain), 3),
            "wrong_of_all": round((len(claims) - correct) / len(plain), 3),
            "per_colour": per_colour,
            "by_condition": {k: {"precision": round(v["correct"] / v["claimed"], 3) if v["claimed"] else None,
                                 "claim_rate": round(v["claimed"] / v["n"], 3)} for k, v in sorted(by_factor.items())},
            "top_confusions": [{"true": t, "said": p, "count": n} for (t, p), n in confusion.most_common(12)],
            "patterned_false_claim_rate": round(sum(c is not None for c in s["patterned"]) / len(s["patterned"]), 3),
            "two_people": {"regions": len(two),
                           "own_colour": sum(t == p for t, p, _ in two),
                           "wrong_person_colour": sum(p == other and p != t for t, p, other in two),
                           "other_wrong": sum(p is not None and p != t and p != other for t, p, other in two)},
            "ms_per_person": {"median": round(float(np.median(s["ms"])), 3),
                              "p95": round(float(np.percentile(s["ms"], 95)), 3)},
        }
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seed", type=int, default=2)
    ap.add_argument("--out", default="")
    ap.add_argument("--sweep", action="store_true",
                    help="also compare at several minimum shares (precision vs claim rate)")
    args = ap.parse_args()
    summary = summarise(run(args.seed, ("hsv", "lab")))
    sweep = {}
    if args.sweep:
        for share in (0.55, 0.65, 0.75, 0.85):
            s = summarise(run(args.seed, ("hsv", "lab"), min_share=share))
            sweep[str(share)] = {m: {k: s[m][k] for k in ("precision", "claim_rate", "wrong_of_all",
                                                          "patterned_false_claim_rate")} for m in s}
            print("min_share", share, sweep[str(share)])
    for m, s in summary.items():
        print(f"{m}: precision {s['precision']}, claim rate {s['claim_rate']}, wrong of all "
              f"{s['wrong_of_all']}, patterned false claims {s['patterned_false_claim_rate']}, "
              f"two people {s['two_people']}, {s['ms_per_person']} ms")
    if args.out:
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        report = {"seed": args.seed, "kind": "SYNTHETIC images, see the script docstring", "methods": summary,
                  "min_share_sweep": sweep}
        (out / f"clothing_methods_seed{args.seed}.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"Results: {out / f'clothing_methods_seed{args.seed}.json'}")
    return summary


if __name__ == "__main__":
    main()
