"""
sos/messages.py — Everything SOS says aloud or sends to the caregiver, in English and Arabic.

Spoken phrases are fixed so the voice engine can pre-warm them (instant playback),
and none of them contains an SOS trigger phrase (tests check this), so Basira's
own speech can never start an SOS.
"""

from datetime import datetime, timezone

SPOKEN = {
    "ack": {
        "en": "Sending help.",
        "ar": "جاري إرسال طلب المساعدة.",
    },
    "sent": {
        "en": "Help request sent.",
        "ar": "تم إرسال طلب المساعدة.",
    },
    "failed": {
        "en": "I couldn't send the help request. Please contact your caregiver another way.",
        "ar": "تعذر إرسال طلب المساعدة. حاول التواصل مع الشخص المسؤول عن مساعدتك بطريقة أخرى.",
    },
    "delivery_unknown": {
        "en": "I couldn't confirm whether the help request was sent. Please contact your caregiver another way.",
        "ar": "لم أتمكن من التأكد من إرسال طلب المساعدة. حاول التواصل مع الشخص المسؤول عن مساعدتك بطريقة أخرى.",
    },
    # Fixed, pre-warmed version of COOLDOWN_SPOKEN for when the countdown can't be synthesised
    "cooldown": {
        "en": "An SOS was already started. Please wait.",
        "ar": "تم بدء طلب مساعدة بالفعل. يرجى الانتظار.",
    },
    "unavailable": {
        "en": "Help requests are not set up. Please contact your caregiver another way.",
        "ar": "خدمة طلب المساعدة غير مُعدة. تواصل مع الشخص المسؤول عن مساعدتك بطريقة أخرى.",
    },
}

# Said when a trigger arrives during the cooldown. It never implies the earlier
# request succeeded. Not pre-warmed (the number changes): without a cached copy or
# local TTS, the fixed SPOKEN["cooldown"] phrase is said instead.
COOLDOWN_SPOKEN = {
    "en": "An SOS was already started. Please wait {seconds} seconds.",
    "ar": "تم بدء طلب مساعدة بالفعل. انتظر {seconds} ثانية.",
}
COOLDOWN_TEXT = "An SOS was already started. Please wait {seconds} seconds."

SOURCE_LABELS = {
    "voice":       ("Voice command", "أمر صوتي"),
    "omi_button":  ("Omi button (long press)", "زر Omi (ضغطة مطولة)"),
    "gpio_button": ("Glasses button (long press)", "زر النظارة (ضغطة مطولة)"),
    "mobile_app":  ("Mobile app", "تطبيق الهاتف"),
}

# Safe, user-facing explanations for stored error codes (never raw provider text)
SAFE_ERRORS = {
    "invalid_credentials": "The Telegram bot token was rejected. Check TELEGRAM_BOT_TOKEN.",
    "chat_not_found":      "The caregiver chat was not found. Check TELEGRAM_CHAT_ID.",
    "chat_forbidden":      "The bot cannot message the caregiver. The caregiver must start the bot first.",
    "rate_limited":        "Telegram asked Basira to slow down and the retries ran out.",
    "network_error":       "Basira could not reach Telegram. Check the internet connection.",
    "timeout":             "Telegram did not answer in time. The alert may or may not have been delivered.",
    "connection_lost":     "The connection dropped while sending. The alert may or may not have been delivered.",
    "provider_error":      "Telegram reported a server error. The alert may or may not have been delivered.",
    "invalid_response":    "Telegram gave an unexpected answer. The alert may or may not have been delivered.",
    "bad_request":         "Telegram rejected the alert.",
    "interrupted":         "Basira stopped before this alert was sent.",
    "expired":             "This alert was not sent because it was too old to send as a current request.",
    "interrupted_sending": "Basira stopped while sending. The alert may or may not have been delivered.",
    "sos_unconfigured":    "SOS is not set up on Basira (Telegram bot token or chat ID missing).",
    "sos_disabled":        "SOS is turned off on Basira.",
    "internal_error":      "Basira hit an unexpected error while sending.",
}


def languages(language):
    """"both" → ["en", "ar"]; anything else → a one-item list."""
    return ["en", "ar"] if language == "both" else [language if language == "ar" else "en"]


def format_utc(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def map_link(latitude, longitude):
    """Opens in Google Maps (app or browser); Telegram makes the bare URL tappable."""
    return f"https://maps.google.com/?q={latitude:.6f},{longitude:.6f}"


def location_lines(event, lang):
    """Where the wearer is: a map link from the phone's GPS, or why there is none."""
    if event.get("latitude") is None or event.get("longitude") is None:
        if event["source"] == "mobile_app":
            return ["الموقع غير متاح: تعذر على الهاتف تحديد الموقع." if lang == "ar" else
                    "Location unavailable: the phone could not get a location."]
        return ["الموقع: لم يُرسل (يُرسل الموقع فقط مع طلبات المساعدة من تطبيق الهاتف)." if lang == "ar" else
                "Location: not sent (only help requests from the phone app include a location)."]
    link = map_link(event["latitude"], event["longitude"])
    lines = [f"📍 الموقع: {link}" if lang == "ar" else f"📍 Location: {link}"]
    accuracy = event.get("location_accuracy_m")
    if accuracy is not None:
        lines.append(f"الدقة: حوالي {round(accuracy)} متر" if lang == "ar" else f"Accuracy: about {round(accuracy)} m")
    if event.get("location_at") is not None:
        minutes = round((event["created_at"] - event["location_at"]) / 60)
        if minutes >= 1:          # an older last-known fix: the wearer may have moved since
            lines.append(f"تم تحديد الموقع قبل الطلب بـ {minutes} دقيقة." if lang == "ar" else
                         f"Location recorded {minutes} min before the request.")
    return lines


def caregiver_message(event, photo_available):
    """Caption (photo) or message text (text-only fallback) for the caregiver."""
    when = format_utc(event["created_at"])
    source_en, source_ar = SOURCE_LABELS.get(event["source"], (event["source"], event["source"]))
    parts = []
    for lang in languages(event["language"]):
        if lang == "ar":
            lines = ["🚨 استغاثة من بصيرة", "", "طلب المستخدم المساعدة. يرجى الاطمئنان عليه.", "",
                     *location_lines(event, lang), "",
                     f"وقت الطلب: {when}", f"المصدر: {source_ar}", f"رقم الحدث: {event['id']}"]
            if not photo_available:
                lines.append("الصورة غير متاحة: تعذر التقاط صورة حالية من الكاميرا.")
        else:
            lines = ["🚨 BASIRA SOS", "", "The user requested help. Please check on them.", "",
                     *location_lines(event, lang), "",
                     f"Requested at: {when}", f"Source: {source_en}", f"Event ID: {event['id']}"]
            if not photo_available:
                lines.append("Photo unavailable: the camera could not capture a current image.")
        parts.append("\n".join(lines))
    return "\n\n".join(parts)
