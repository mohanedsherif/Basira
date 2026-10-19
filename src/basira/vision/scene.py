"""
vision/scene.py — What the offline detector sees, in natural English and Egyptian Arabic.

    scene_summary(boxes)            "I can see two cars, two dogs, and stairs ahead."
                                    "قدامك عربيتين، وكلبين، وسلالم."
    scene_hazards(boxes)            one "Careful: ..." per hazard kind, nearest first
    describe_offline(boxes, depth)  objects with directions + depth obstacles, for "describe"
                                    when the vision LLM is unavailable
    unknown_faces_text(matches)     "Two people I don't recognise: one on your left and one ahead."

Object names come from NOUNS, never from Config.OBJECTS: those texts are live
alert phrases ("Warning, car", "Dog nearby") and must not end up inside a list.
Every distance is "about": monocular estimates are approximate even when calibrated.
Nothing here ever says the way is clear: YOLO only knows its object classes and
depth does not see kerbs or steps down (see NOTHING_RECOGNISED).
"""

from collections import Counter, defaultdict

from ..config import Config
from .geometry import ZONES, half_metre

PRIORITY_RANK = {"danger": 0, "high": 1, "medium": 2, "low": 3}
MAX_KINDS     = 5   # object kinds in one summary
MAX_HAZARDS   = 3

# label -> (en singular, en plural, ar singular, ar dual, ar plural). en plural None = mass noun ("stairs").
NOUNS = {
    "person":        ("person", "people", "شخص", "شخصين", "أشخاص"),
    "car":           ("car", "cars", "عربية", "عربيتين", "عربيات"),
    "truck":         ("truck", "trucks", "شاحنة", "شاحنتين", "شاحنات"),
    "bus":           ("bus", "buses", "أتوبيس", "أتوبيسين", "أتوبيسات"),
    "motorbike":     ("motorbike", "motorbikes", "موتوسيكل", "موتوسيكلين", "موتوسيكلات"),
    "motorcycle":    ("motorcycle", "motorcycles", "موتوسيكل", "موتوسيكلين", "موتوسيكلات"),
    "bicycle":       ("bicycle", "bicycles", "عجلة", "عجلتين", "عجل"),
    "train":         ("train", "trains", "قطر", "قطرين", "قطارات"),
    "chair":         ("chair", "chairs", "كرسي", "كرسيين", "كراسي"),
    "dining table":  ("table", "tables", "ترابيزة", "ترابيزتين", "ترابيزات"),
    "door":          ("door", "doors", "باب", "بابين", "أبواب"),
    "bed":           ("bed", "beds", "سرير", "سريرين", "سراير"),
    "toilet":        ("toilet", "toilets", "تواليت", "تواليتين", "تواليتات"),
    "sink":          ("sink", "sinks", "حوض", "حوضين", "أحواض"),
    "refrigerator":  ("fridge", "fridges", "تلاجة", "تلاجتين", "تلاجات"),
    "couch":         ("sofa", "sofas", "كنبة", "كنبتين", "كنب"),
    "tv":            ("TV", "TVs", "تليفزيون", "تليفزيونين", "تليفزيونات"),
    "laptop":        ("laptop", "laptops", "لابتوب", "لابتوبين", "لابتوبات"),
    "cell phone":    ("phone", "phones", "موبايل", "موبايلين", "موبايلات"),
    "book":          ("book", "books", "كتاب", "كتابين", "كتب"),
    "bottle":        ("bottle", "bottles", "إزازة", "إزازتين", "إزايز"),
    "cup":           ("cup", "cups", "كوباية", "كوبايتين", "كوبايات"),
    "backpack":      ("backpack", "backpacks", "شنطة ضهر", "شنطتين ضهر", "شنط ضهر"),
    "suitcase":      ("suitcase", "suitcases", "شنطة سفر", "شنطتين سفر", "شنط سفر"),
    "umbrella":      ("umbrella", "umbrellas", "شمسية", "شمسيتين", "شماسي"),
    "stairs":        ("stairs", None, "سلالم", "سلالم", "سلالم"),
    "traffic light": ("traffic light", "traffic lights", "إشارة مرور", "إشارتين مرور", "إشارات مرور"),
    "stop sign":     ("stop sign", "stop signs", "علامة قف", "علامتين قف", "علامات قف"),
    "fire hydrant":  ("fire hydrant", "fire hydrants", "حنفية حريق", "حنفيتين حريق", "حنفيات حريق"),
    "bench":         ("bench", "benches", "دكة", "دكتين", "دكك"),
    "potted plant":  ("plant", "plants", "زرعة", "زرعتين", "زرع"),
    "sports ball":   ("ball", "balls", "كورة", "كورتين", "كور"),
    "dog":           ("dog", "dogs", "كلب", "كلبين", "كلاب"),
    "cat":           ("cat", "cats", "قطة", "قطتين", "قطط"),
    "horse":         ("horse", "horses", "حصان", "حصانين", "أحصنة"),
    "keyboard":      ("keyboard", "keyboards", "كيبورد", "كيبوردين", "كيبوردات"),
    "clock":         ("clock", "clocks", "ساعة", "ساعتين", "ساعات"),
}

# Spoken as a separate "Careful" announcement, never folded into the object list
HAZARD_LABELS = {label for label, v in Config.OBJECTS.items() if v[0] == "danger"} | {"stairs"}

_EN_NUM = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
_AR_NUM_COUNTED = {3: "تلات", 4: "أربع", 5: "خمس", 6: "ست", 7: "سبع", 8: "تمن", 9: "تسع", 10: "عشر"}
_AR_NUM_ALONE   = ("", "واحد", "اتنين", "تلاتة", "أربعة", "خمسة", "ستة", "سبعة", "تمنية", "تسعة", "عشرة")

# Said instead of "no obstacles": not seeing anything is not the same as the way being clear
NOTHING_RECOGNISED = (
    "I don't recognise any objects right now. That doesn't mean the way is clear: "
    "I can't detect kerbs or steps down.",
    "مش شايف حاجة أعرفها دلوقتي. ده مش معناه إن الطريق فاضي، أنا مش بقدر أشوف الرصيف أو السلم النازل.",
)


def _noun(label):
    return NOUNS.get(label) or (label, f"{label}s", label, label, label)


def _ahead_ar(dir_ar):
    """The Egyptian "قدامك" for ahead in sentences (ZONES keeps "أمامك" for the cached alerts)."""
    return "قدامك" if dir_ar == ZONES[1][1] else dir_ar


# ── Counting ──────────────────────────────────────────

def count_en(label, n):
    """"a car", "two cars", "12 cars", "stairs"."""
    sing, plural = _noun(label)[:2]
    if plural is None:
        return sing
    if n == 1:
        return ("an " if sing[0].lower() in "aeiou" else "a ") + sing
    return f"{_EN_NUM[n] if n <= 10 else n} {plural}"


def count_ar(label, n):
    """"عربية", "عربيتين", "تلات عربيات", "12 عربية" (11+ takes the singular)."""
    _s, en_plural, sing, dual, plural = _noun(label)
    if en_plural is None or n == 1:     # mass noun ("سلالم") or just one
        return sing
    if n == 2:
        return dual
    if n <= 10:
        return f"{_AR_NUM_COUNTED[n]} {plural}"
    return f"{n} {sing}"


def join_en(items):
    if len(items) <= 1:
        return "".join(items)
    if len(items) == 2:
        return f"{items[0]} and {items[1]}"
    return ", ".join(items[:-1]) + f", and {items[-1]}"


def join_ar(items):
    if len(items) <= 1:
        return "".join(items)
    if len(items) == 2:
        return f"{items[0]} و{items[1]}"
    return "، و".join(items)


def _metres(dist):
    return f"{max(0.5, half_metre(dist)):g}"


def _about_en(dist):
    m = _metres(dist)
    return f"about {m} meter" + ("" if m == "1" else "s")


# ── Summaries ─────────────────────────────────────────

def _kinds(boxes):
    """[(label, count)] most urgent first, then most numerous, then first seen."""
    counts = Counter(b["label"] for b in boxes)
    order = {label: i for i, label in reversed(list(enumerate(b["label"] for b in boxes)))}
    rank = lambda lb: PRIORITY_RANK.get(Config.OBJECTS.get(lb, ("low",))[0], 3)
    return sorted(counts.items(), key=lambda kv: (rank(kv[0]), -kv[1], order[kv[0]]))


def scene_summary(boxes):
    """(en, ar) list of what is in view, counted, without directions or warnings."""
    if not boxes:
        return NOTHING_RECOGNISED
    kinds = _kinds(boxes)
    shown, more = kinds[:MAX_KINDS], len(kinds) > MAX_KINDS
    en = [count_en(lb, n) for lb, n in shown] + (["other things"] if more else [])
    ar = [count_ar(lb, n) for lb, n in shown] + (["حاجات تانية"] if more else [])
    return f"I can see {join_en(en)} ahead.", f"قدامك {join_ar(ar)}."


def _nearest(group):
    """The closest box: known distance first, otherwise the biggest box."""
    def key(b):
        x1, y1, x2, y2 = b.get("coords", (0, 0, 0, 0))
        return (b.get("dist") is None, b.get("dist") or 0, -(x2 - x1) * (y2 - y1))
    return min(group, key=key)


def _zone_of(direction_en):
    return next((z for z in ZONES if z[0] == direction_en), ZONES[1])


def scene_hazards(boxes, skip=()):
    """[(en, ar)] one per hazard kind (deduplicated: the nearest one), most urgent first.
    skip: labels that were just announced by the live danger alert."""
    groups = defaultdict(list)
    for b in boxes:
        if b["label"] in HAZARD_LABELS and b["label"] not in skip:
            groups[b["label"]].append(b)
    out = []
    for label, _n in _kinds([b for g in groups.values() for b in g]):
        b = _nearest(groups[label])
        dir_en, dir_ar = _zone_of(b.get("direction"))
        sing_en, sing_ar = _noun(label)[0], _noun(label)[2]
        en, ar = f"Careful: {sing_en} {dir_en}", f"خلي بالك: {sing_ar} {_ahead_ar(dir_ar)}"
        if b.get("dist"):
            en += f", {_about_en(b['dist'])}"
            ar += f"، حوالي {_metres(b['dist'])} متر"
        out.append((en + ".", ar + "."))
    return out[:MAX_HAZARDS]


def _depth_obstacles(obstacles, boxes):
    """[(en, ar)] for close surfaces depth sees that YOLO does not name."""
    if not obstacles:
        return []
    out = []
    for z, dist in enumerate(obstacles):
        limit = Config.OBSTACLE_WARN_M if z == 1 else Config.OBSTACLE_SIDE_M
        dir_en, dir_ar = ZONES[z]
        named = any(b.get("direction") == dir_en and b.get("dist") and b["dist"] <= limit + 0.5 for b in boxes)
        if dist <= limit and not named:
            out.append((f"Something is close {dir_en}, {_about_en(dist)}.",
                        f"في حاجة قريبة {_ahead_ar(dir_ar)}، حوالي {_metres(dist)} متر."))
    return out


def describe_offline(boxes, obstacles=None):
    """(en, ar) basic scene description from YOLO boxes + depth: objects with rough
    directions, then hazards. Says what it recognised, never that nothing else is there."""
    hazards = scene_hazards(boxes) + _depth_obstacles(obstacles, boxes)
    if not boxes:
        en, ar = NOTHING_RECOGNISED
        if hazards:
            return " ".join(h[0] for h in hazards) + " " + en, " ".join(h[1] for h in hazards) + " " + ar
        return en, ar
    by_place = defaultdict(int)
    for b in boxes:
        by_place[(b["label"], b.get("direction"))] += 1
    items_en, items_ar = [], []
    for label, _n in _kinds(boxes):
        for dir_en, dir_ar in ZONES:
            n = by_place.get((label, dir_en)) or (by_place.get((label, None)) if dir_en == ZONES[1][0] else 0)
            if n:
                items_en.append(f"{count_en(label, n)} {dir_en}")
                items_ar.append(f"{count_ar(label, n)} {_ahead_ar(dir_ar)}")
    more = len(items_en) > MAX_KINDS + 1
    items_en, items_ar = items_en[:MAX_KINDS + 1], items_ar[:MAX_KINDS + 1]
    if more:
        items_en.append("other things")
        items_ar.append("حاجات تانية")
    en = f"I can see {join_en(items_en)}."
    ar = f"شايف {join_ar(items_ar)}."
    if hazards:
        en += " " + " ".join(h[0] for h in hazards)
        ar += " " + " ".join(h[1] for h in hazards)
    return en, ar


def unknown_faces_text(matches):
    """(en, ar) for faces seen but not recognised, with their rough position in the image."""
    n = len(matches)
    if not n:
        return None
    places = Counter((m.dir_en, m.dir_ar) for m in matches)
    if n == 1:
        (dir_en, dir_ar), = places
        return (f"One person I don't recognise, {dir_en}.",
                f"في شخص مش عارفه {_ahead_ar(dir_ar)}.")
    pos_en = [f"{_EN_NUM[c] if c <= 10 else c} {d_en}" for (d_en, _a), c in places.items()]
    pos_ar = [f"{_AR_NUM_ALONE[c] if c <= 10 else c} {_ahead_ar(d_ar)}" for (_e, d_ar), c in places.items()]
    head_en = f"{_EN_NUM[n].capitalize() if n <= 10 else n} people I don't recognise"
    return f"{head_en}: {join_en(pos_en)}.", f"{count_ar('person', n)} مش عارفهم: {join_ar(pos_ar)}."


def people_without_faces(boxes):
    """(en, ar) when YOLO sees people but no face could be found, or None."""
    n = sum(1 for b in boxes if b["label"] == "person")
    if not n:
        return None
    if n == 1:
        return ("I can see a person, but I can't see their face clearly.",
                "شايف شخص، بس مش شايف وشه بوضوح.")
    return (f"I can see {count_en('person', n)}, but I can't see their faces clearly.",
            f"شايف {count_ar('person', n)}، بس مش شايف وشوشهم بوضوح.")
