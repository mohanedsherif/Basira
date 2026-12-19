"""
speech/phrases.py — The fixed sentences Basira speaks, in one place.

The detector builds its announcements here and the voice engine pre-synthesises the same
strings, so an urgent alert is never a cache miss because two lists drifted apart.
"""

from ..config import Config

DIRECTIONS = (("on your left", "على يسارك"), ("ahead", "أمامك"), ("on your right", "على يمينك"))
_PERSON_DIRECTION = {"on your left": "to your left", "on your right": "to your right", "ahead": "ahead of you"}
# A recognised person, by name: "Mohanad is in front of you", "Mohanad is on your left".
_NAMED_DIRECTION = {"on your left": "on your left", "on your right": "on your right", "ahead": "in front of you"}

COLORS = (("red", "أحمر"), ("blue", "أزرق"), ("green", "أخضر"), ("yellow", "أصفر"),
          ("orange", "برتقالي"), ("purple", "بنفسجي"), ("pink", "وردي"), ("white", "أبيض"),
          ("black", "أسود"), ("gray", "رمادي"), ("brown", "بني"), ("unknown", "غير محدد"))
EMOTIONS = (("happy", "سعيد"), ("sad", "حزين"), ("angry", "غاضب"), ("surprised", "متفاجئ"),
            ("scared", "خائف"), ("disgusted", "متضايق"), ("neutral", "محايد"))

READY              = ("Smart glasses are ready", "النظارة الذكية جاهزة")
# Never "the path is clear": the detector knows a fixed list of objects and misses some of them.
NOTHING_AHEAD      = ("I don't detect any objects I know. That does not mean the path is clear",
                      "لا أكتشف أي أشياء أعرفها، وهذا لا يعني أن الطريق خالٍ")
DETECTION_DOWN     = ("Warning, obstacle detection is not working", "تحذير، كشف العوائق لا يعمل")
DETECTION_UP       = ("Obstacle detection is working again", "كشف العوائق يعمل من جديد")
CAMERA_DOWN        = ("Warning, camera lost, obstacle warnings have stopped",
                      "تحذير، فقدت الكاميرا، توقفت تنبيهات العوائق")
CAMERA_UP          = ("Camera is working again", "الكاميرا تعمل من جديد")
# A scene summary was asked for but no fresh, checked frame exists: never "nothing ahead".
SCENE_UNAVAILABLE  = ("I can't see right now: the camera or obstacle detection is not working",
                      "لا أستطيع الرؤية الآن: الكاميرا أو كشف العوائق لا يعمل")
READING            = ("Reading", "جاري القراءة")
READING_OFF        = ("Text reading is disabled", "قراءة النص معطلة")
READING_BUSY       = ("Text reading is already in progress", "قراءة النص قيد التنفيذ")
NO_TEXT            = ("No readable text found", "لم يتم العثور على نص واضح")
READ_FAILED        = ("I could not read the text", "لم أتمكن من قراءة النص")
DESCRIBING         = ("Describing the scene, please wait", "جاري وصف المشهد، انتظر قليلاً")
# Reading through the phone (BASIRA_OCR_PROVIDER=mobile_cloud). Each says what actually happened;
# none claims text was read before the phone has returned it.
READ_NO_PHONE      = ("The phone is not connected. Open the Basira app on your phone",
                      "الهاتف غير متصل. افتح تطبيق بصيرة على هاتفك")
READ_CLOUD_OFF     = ("Cloud reading is turned off in the Basira app",
                      "القراءة السحابية متوقفة في تطبيق بصيرة")
READ_TIMEOUT       = ("The reading request timed out", "انتهت مهلة طلب القراءة")
READ_CAMERA_FAILED = ("The camera could not take a picture for reading",
                      "لم تتمكن الكاميرا من التقاط صورة للقراءة")
READ_CANCELLED     = ("Reading cancelled", "تم إلغاء القراءة")
READ_LANGUAGE      = ("The phone cannot read this language", "لا يستطيع الهاتف قراءة هذه اللغة")
READ_TOO_DARK      = ("The image is too dark", "الصورة مظلمة جداً")
READ_HOLD_STILL    = ("The image was blurred. Hold the glasses still and try again",
                      "كانت الصورة غير واضحة. ثبّت النظارة وحاول مرة أخرى")
READ_PHONE_FAILED  = ("I could not read the text. Please try again", "لم أتمكن من قراءة النص. حاول مرة أخرى")
READ_NO_INTERNET   = ("Internet connection is unavailable. Cloud reading is unavailable",
                      "الاتصال بالإنترنت غير متاح. القراءة السحابية غير متاحة")
READ_CLOUD_DOWN    = ("Cloud reading is unavailable right now. Please try again later",
                      "القراءة السحابية غير متاحة الآن. حاول لاحقاً")
READ_UNCLEAR       = ("The photographs are unclear. Please try again", "الصور غير واضحة. حاول مرة أخرى")
READ_INCONSISTENT  = ("The photographs did not show the same text. Hold still and try again",
                      "الصور لم تُظهر النص نفسه. ثبّت رأسك وحاول مرة أخرى")
READ_UNCERTAIN     = ("Some text could not be read clearly", "تعذرت قراءة بعض النص بوضوح")
READ_RATE_LIMITED  = ("Too many reading requests. Please wait a moment", "طلبات قراءة كثيرة. انتظر قليلاً")
# Connectivity failures the phone tells apart (mobile/src/ocr.js): which link broke.
READ_PHONE_LINK    = ("The phone lost its connection to the glasses. Check the Wi-Fi and try again",
                      "انقطع اتصال الهاتف بالنظارة. تحقق من شبكة الواي فاي وحاول مرة أخرى")
READ_UPLOAD_FAILED = ("Sending the photographs to the reading service failed. Please try again",
                      "فشل إرسال الصور إلى خدمة القراءة. حاول مرة أخرى")
# Spoken in place of a word the reader marked as unreadable ("[?]").
UNCLEAR_WORD       = ("unclear word", "كلمة غير واضحة")
# Said after the text when it was longer than BASIRA_OCR_MAX_SPOKEN_CHARS.
READ_TRUNCATED     = ("The text continues. The full text is shown in the Basira app",
                      "النص أطول من ذلك. النص الكامل معروض في تطبيق بصيرة")
# Said after the text when "read English" left out lines in another language.
READ_SKIPPED_OTHER = ("Some text that is not in English was not read. It is shown in the Basira app",
                      "لم تتم قراءة نص ليس بالإنجليزية. النص معروض في تطبيق بصيرة")
READ_PHRASES = (READ_NO_PHONE, READ_CLOUD_OFF, READ_TIMEOUT, READ_CAMERA_FAILED, READ_CANCELLED, READ_LANGUAGE,
                READ_TOO_DARK, READ_HOLD_STILL, READ_PHONE_FAILED, READ_NO_INTERNET, READ_CLOUD_DOWN,
                READ_UNCLEAR, READ_INCONSISTENT, READ_UNCERTAIN, READ_RATE_LIMITED, READ_TRUNCATED,
                READ_SKIPPED_OTHER, READ_PHONE_LINK, READ_UPLOAD_FAILED)
# Provider acceptance is NOT delivery: only an acknowledgement (the contact replied with the
# alert's code) may be spoken as "seen".
SOS_SENT           = ("Emergency alert sent to Telegram. Delivery to your contact's phone is not confirmed",
                      "تم إرسال نداء الطوارئ إلى تيليجرام. لم يتأكد وصوله إلى هاتف جهة الاتصال")
SOS_QUEUED         = ("Emergency alert saved, still trying to send", "تم حفظ نداء الطوارئ، جاري المحاولة")
SOS_FAILED         = ("Warning, emergency alert could not be sent. Call for help another way",
                      "تحذير، تعذر إرسال نداء الطوارئ. اطلب المساعدة بطريقة أخرى")
SOS_UNKNOWN        = ("The emergency alert may have been sent, but this was not confirmed. Call for help another way",
                      "ربما أُرسل نداء الطوارئ لكن لم يتأكد ذلك. اطلب المساعدة بطريقة أخرى")
SOS_STILL_TRYING   = ("Emergency alert not sent yet, still trying", "لم يُرسل نداء الطوارئ بعد، ما زلنا نحاول")
SOS_ACKNOWLEDGED   = ("Your emergency contact has confirmed seeing your alert",
                      "أكدت جهة الاتصال أنها رأت نداء الطوارئ")
SOS_CANCELLED      = ("Emergency alert cancelled. Nothing was sent", "تم إلغاء نداء الطوارئ. لم يُرسل شيء")
SOS_NOT_CONFIGURED = ("Emergency alerts are in test mode, nothing was sent",
                      "نداء الطوارئ في وضع الاختبار، لم يتم الإرسال")

MUTED              = ("Voice muted. Danger warnings stay on", "تم كتم الصوت. تحذيرات الخطر تبقى مفعلة")
UNMUTED            = ("Voice on", "تم تشغيل الصوت")

# Voice assistant (one-tap question from the app).
LISTENING          = ("Listening", "أستمع إليك")
VOICE_NO_SPEECH    = ("I did not hear a question", "لم أسمع سؤالاً")
VOICE_UNKNOWN      = ("Sorry, I can answer what can you see, describe my surroundings, or read this text",
                      "عذراً، يمكنني الإجابة عن ماذا ترى، أو وصف المكان، أو قراءة النص")
VOICE_MIC_FAILED   = ("The microphone is not available", "الميكروفون غير متاح")
VOICE_SOS_REFUSED  = ("Emergency alerts are not sent by voice. Hold the SOS button",
                      "لا يتم إرسال الطوارئ بالصوت. اضغط مطولاً على زر الطوارئ")
TEXT_NOT_ENGLISH   = ("The text is not in English, so it was not read", "النص ليس بالإنجليزية فلم تتم قراءته")
# Everything the voice assistant can say. It speaks English only (whatever Config.LANGUAGE), so
# these are pre-synthesised in English even when the glasses are set to Arabic.
VOICE_ASSISTANT_PHRASES = (LISTENING, VOICE_NO_SPEECH, VOICE_UNKNOWN, VOICE_MIC_FAILED, VOICE_SOS_REFUSED,
                           TEXT_NOT_ENGLISH, NOTHING_AHEAD, SCENE_UNAVAILABLE, READING, READING_OFF, READING_BUSY, NO_TEXT,
                           READ_FAILED, DESCRIBING, *READ_PHRASES)

SYSTEM_PHRASES = (READY, NOTHING_AHEAD, SCENE_UNAVAILABLE, DETECTION_DOWN, DETECTION_UP, CAMERA_DOWN, CAMERA_UP, READING,
                  READING_OFF, READING_BUSY, NO_TEXT, READ_FAILED, DESCRIBING, SOS_SENT, SOS_QUEUED,
                  SOS_FAILED, SOS_NOT_CONFIGURED, SOS_UNKNOWN, SOS_STILL_TRYING, SOS_ACKNOWLEDGED,
                  SOS_CANCELLED, MUTED, UNMUTED, LISTENING, VOICE_NO_SPEECH,
                  VOICE_UNKNOWN, VOICE_MIC_FAILED, VOICE_SOS_REFUSED, TEXT_NOT_ENGLISH, *READ_PHRASES)

# Status messages about the device itself. Mute is for everyday chatter only: a muted user must
# still hear every danger alert (any message said at "danger" priority), that obstacle warnings
# stopped or came back, and what happened to their SOS. The voice engine also exempts these from
# the alert queue cap and gives them a longer expiry (Config.SYSTEM_TTL). Keyed by the English
# text, which say() always receives.
MUTE_EXEMPT = frozenset(en for en, _ in (DETECTION_DOWN, DETECTION_UP, CAMERA_DOWN, CAMERA_UP, SCENE_UNAVAILABLE,
                                          SOS_SENT, SOS_QUEUED, SOS_FAILED, SOS_NOT_CONFIGURED,
                                          SOS_UNKNOWN, SOS_STILL_TRYING, SOS_ACKNOWLEDGED, SOS_CANCELLED,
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
    # A name with no Arabic spelling is still said, never replaced by "someone".
    subject_en, subject_ar = name_en or "Someone", name_ar or name_en or "شخص"
    where = (_NAMED_DIRECTION if name_en else _PERSON_DIRECTION)[dir_en]
    if dist:
        return f"{subject_en} is {dist:g} meters {where}", f"{subject_ar} يبعد {dist:g} متر {dir_ar}"
    return f"{subject_en} is {where}", f"{subject_ar} {dir_ar}"


def name_phrases(name_en, name_ar):
    """Every (en, ar) sentence that announces this person by name without a distance. The voice
    engine synthesises them in advance: a name that is synthesised only when the person is already
    there takes longer on the Pi than the announcement stays valid (Config.SPEECH_TTL)."""
    return [person_phrase(direction, None, name_en, name_ar) for direction in DIRECTIONS]


def danger_phrase(label):
    name_en, name_ar = spoken_name(label)
    return f"Danger! {name_en.capitalize()} is very close, stop immediately", f"خطر! {name_ar} قريب جداً، توقف فوراً"


def approach_phrase(label, direction):
    """Relative motion only (the box grows quickly): no distance, no speed in units."""
    name_en, name_ar = spoken_name(label)
    dir_en, dir_ar = direction
    return f"Caution! {name_en.capitalize()} approaching {dir_en}", f"انتبه! {name_ar} يقترب {dir_ar}"


_NUMBER_WORDS = {2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight", 9: "nine"}
_PLURALS = {"person": "people", "knife": "knives", "mouse": "mice", "skis": "skis", "sheep": "sheep",
            "scissors": "scissors", "bus": "buses", "couch": "couches", "bench": "benches",
            "wine glass": "wine glasses", "sandwich": "sandwiches", "toothbrush": "toothbrushes"}


def _plural(name):
    if name in _PLURALS:
        return _PLURALS[name]
    if name.endswith(("s", "x", "ch", "sh")):
        return name + "es"
    return name + "s"


def summary_sentence(counts):
    """[(label, count), ...] -> "I can detect a person and two chairs." Only names and counts:
    no positions or distances, which a summary of detections cannot vouch for."""
    parts = []
    for label, count in counts:
        name = spoken_name(label)[0].lower()
        if count == 1:
            parts.append(("an " if name[0] in "aeiou" else "a ") + name)
        else:
            parts.append(f"{_NUMBER_WORDS.get(count, count)} {_plural(name)}")
    if not parts:
        return NOTHING_AHEAD[0]
    listed = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
    return f"I can detect {listed}."


def possible_hazards_sentence(labels):
    """Experimental hazards for the scene summary, kept apart from confirmed COCO objects:
    ["stairs", "pole"] -> ("Possibly also stairs and a pole.", ...). Empty list -> ("", "")."""
    if not labels:
        return "", ""
    names = []
    for label in labels:
        name = spoken_name(label)[0].lower().replace("possible ", "")
        names.append(name if name.endswith("s") else ("an " if name[0] in "aeiou" else "a ") + name)
    listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    ar = "، ".join(spoken_name(label)[1] for label in labels)
    return f"Possibly also {listed}.", f"وربما أيضاً: {ar}"


_CLOTHING_WHERE_AR = {"on your left": "على يسارك", "ahead": "أمامك", "on your right": "على يمينك"}


def clothing_phrase(direction, upper, lower=None):
    """"Person ahead, wearing blue on top and black below". Colours only: from a box crop the
    garment (shirt, jacket, dress, trousers, skirt) cannot be told apart, so it is not named.
    `upper`/`lower`: names from perception.clothing_color.CLOTHING_COLORS; lower may be None."""
    from ..perception.clothing_color import CLOTHING_COLORS
    dir_en = direction[0]
    en = f"Person {dir_en}, wearing {upper} on top"
    ar = f"شخص {_CLOTHING_WHERE_AR.get(dir_en, direction[1])}، ملابسه العلوية لونها {CLOTHING_COLORS[upper]}"
    if lower:
        en += f" and {lower} below"
        ar += f"، والسفلية {CLOTHING_COLORS[lower]}"
    return en, ar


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
        if Config.APPROACH_WARNINGS and Config.OBJECTS[label][0] in Config.APPROACH_PRIORITIES:
            pairs += [approach_phrase(label, direction) for direction in DIRECTIONS]
    if Config.COLOR_DETECTION:
        pairs += [(f"It's {en}", f"لونه {ar}") for en, ar in COLORS]
    if Config.EMOTION_DETECTION:
        pairs += [(f"Looks {en}", f"يبدو {ar}") for en, ar in EMOTIONS]
    return pairs
