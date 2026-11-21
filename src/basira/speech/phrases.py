"""
speech/phrases.py — The fixed sentences Basira speaks, in one place.

The detector builds its announcements here and the voice engine pre-synthesises the same
strings, so an urgent alert is never a cache miss because two lists drifted apart.
"""

from ..config import Config

DIRECTIONS = (("on your left", "على يسارك"), ("ahead", "أمامك"), ("on your right", "على يمينك"))
_PERSON_DIRECTION = {"on your left": "to your left", "on your right": "to your right", "ahead": "ahead of you"}

COLORS = (("red", "أحمر"), ("blue", "أزرق"), ("green", "أخضر"), ("yellow", "أصفر"),
          ("orange", "برتقالي"), ("purple", "بنفسجي"), ("pink", "وردي"), ("white", "أبيض"),
          ("black", "أسود"), ("gray", "رمادي"), ("brown", "بني"), ("unknown", "غير محدد"))
EMOTIONS = (("happy", "سعيد"), ("sad", "حزين"), ("angry", "غاضب"), ("surprised", "متفاجئ"),
            ("scared", "خائف"), ("disgusted", "متضايق"), ("neutral", "محايد"))

READY              = ("Smart glasses are ready", "النظارة الذكية جاهزة")
NOTHING_AHEAD      = ("No objects detected ahead", "لا يوجد عوائق أمامك")
DETECTION_DOWN     = ("Warning, obstacle detection is not working", "تحذير، كشف العوائق لا يعمل")
DETECTION_UP       = ("Obstacle detection is working again", "كشف العوائق يعمل من جديد")
CAMERA_DOWN        = ("Warning, camera lost, obstacle warnings have stopped",
                      "تحذير، فقدت الكاميرا، توقفت تنبيهات العوائق")
CAMERA_UP          = ("Camera is working again", "الكاميرا تعمل من جديد")
READING            = ("Reading", "جاري القراءة")
READING_OFF        = ("Text reading is disabled", "قراءة النص معطلة")
READING_BUSY       = ("Text reading is already in progress", "قراءة النص قيد التنفيذ")
NO_TEXT            = ("No readable text found", "لم يتم العثور على نص واضح")
READ_FAILED        = ("I could not read the text", "لم أتمكن من قراءة النص")
DESCRIBING         = ("Describing the scene, please wait", "جاري وصف المشهد، انتظر قليلاً")
SOS_SENT           = ("Emergency alert sent to the server", "تم إرسال نداء الطوارئ إلى الخادم")
SOS_QUEUED         = ("Emergency alert saved, still trying to send", "تم حفظ نداء الطوارئ، جاري المحاولة")
SOS_FAILED         = ("Warning, emergency alert could not be sent", "تحذير، تعذر إرسال نداء الطوارئ")
SOS_NOT_CONFIGURED = ("Emergency alerts are in test mode, nothing was sent",
                      "نداء الطوارئ في وضع الاختبار، لم يتم الإرسال")

MUTED              = ("Voice muted. Danger warnings stay on", "تم كتم الصوت. تحذيرات الخطر تبقى مفعلة")
UNMUTED            = ("Voice on", "تم تشغيل الصوت")

SYSTEM_PHRASES = (READY, NOTHING_AHEAD, DETECTION_DOWN, DETECTION_UP, CAMERA_DOWN, CAMERA_UP, READING,
                  READING_OFF, READING_BUSY, NO_TEXT, READ_FAILED, DESCRIBING, SOS_SENT, SOS_QUEUED,
                  SOS_FAILED, SOS_NOT_CONFIGURED, MUTED, UNMUTED)

# Status messages about the device itself. Mute is for everyday chatter only: a muted user must
# still hear every danger alert (any message said at "danger" priority), that obstacle warnings
# stopped or came back, and what happened to their SOS. The voice engine also exempts these from
# the alert queue cap and gives them a longer expiry (Config.SYSTEM_TTL). Keyed by the English
# text, which say() always receives.
MUTE_EXEMPT = frozenset(en for en, _ in (DETECTION_DOWN, DETECTION_UP, CAMERA_DOWN, CAMERA_UP,
                                          SOS_SENT, SOS_QUEUED, SOS_FAILED, SOS_NOT_CONFIGURED,
                                          MUTED, UNMUTED))


def spoken_name(label):
    """(en, ar) object name without the 'Warning,' prefix, for use inside a sentence."""
    obj = Config.OBJECTS.get(label)
    if obj is None:
        return label, label
    return obj[1].replace("Warning, ", ""), obj[2].replace("تحذير، ", "")


def object_phrase(label, direction, dist=None):
    _, en_prefix, ar_prefix, _ = Config.OBJECTS[label]
    dir_en, dir_ar = direction
    en, ar = f"{en_prefix}, {dir_en}", f"{ar_prefix}، {dir_ar}"
    if dist:
        en += f", {dist:g} meters"
        ar += f"، {dist:g} متر"
    return en, ar


def person_phrase(direction, dist=None, name_en=None, name_ar=None):
    dir_en, dir_ar = direction
    subject_en, subject_ar = name_en or "Someone", name_ar or "شخص"
    where = _PERSON_DIRECTION[dir_en]
    if dist:
        return f"{subject_en} is {dist:g} meters {where}", f"{subject_ar} يبعد {dist:g} متر {dir_ar}"
    return f"{subject_en} is {where}", f"{subject_ar} {dir_ar}"


def danger_phrase(label):
    name_en, name_ar = spoken_name(label)
    return f"Danger! {name_en.capitalize()} is very close, stop immediately", f"خطر! {name_ar} قريب جداً، توقف فوراً"


def obstacle_phrase(direction):
    dir_en, dir_ar = direction
    return f"Obstacle {dir_en}", f"عائق {dir_ar}"


def all_fixed_phrases(active_objects, distances=()):
    """Every (en, ar) sentence the detector can produce for these labels."""
    pairs = list(SYSTEM_PHRASES)
    for direction in DIRECTIONS:
        pairs.append(person_phrase(direction))
        pairs.append(obstacle_phrase(direction))
        pairs += [person_phrase(direction, d) for d in distances]
    for label in active_objects:
        if label not in Config.OBJECTS:
            continue
        for direction in DIRECTIONS:
            pairs.append(object_phrase(label, direction))
            pairs += [object_phrase(label, direction, d) for d in distances]
        if Config.OBJECTS[label][0] in Config.DANGER_ZONE_RATIOS:    # can trigger the danger zone
            pairs.append(danger_phrase(label))
    if Config.COLOR_DETECTION:
        pairs += [(f"It's {en}", f"لونه {ar}") for en, ar in COLORS]
    if Config.EMOTION_DETECTION:
        pairs += [(f"Looks {en}", f"يبدو {ar}") for en, ar in EMOTIONS]
    return pairs
