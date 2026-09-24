"""speech/phrases.py — Fixed bilingual phrases, pre-warmed in the TTS cache so they play instantly."""

ASSISTANT_PHRASES = {
    "looking":   ("Looking",                          "لحظة، بشوف"),
    "reading":   ("Reading",                          "لحظة، بقرأ"),
    "thinking":  ("Thinking",                         "لحظة، بفكر"),
    "listening": ("Listening",                        "أنا سامعك"),
    "busy":      ("One moment, still working",        "لحظة، لسه بشتغل"),
    "offline":   ("The AI assistant is not available", "المساعد الذكي غير متاح"),
    "no_mic":    ("Voice input is not installed",      "الإدخال الصوتي غير مثبت"),
    "not_heard": ("I didn't hear a question",          "مسمعتش سؤال"),
    "no_memory": ("I have no memories from today yet", "لسه مفيش ذكريات النهارده"),
    "no_face":   ("I can't see a face",                "مش شايف وش"),
    "many_faces": ("I see more than one person, face just one", "شايف أكتر من شخص، خلي واحد بس قدامك"),
    "far_face":  ("The face is too far, come closer",  "الوش بعيد، قرب شوية"),
    "face_hint": ("To save someone, say: Basira, remember this is, and their name",
                  "عشان تحفظ حد، قول: يا بصيرة، احفظ ده، واسمه"),
    "no_faces_saved": ("I don't know anyone yet",        "لسه مش عارف حد"),
    "voice_only": ("That works with the glasses microphone", "ده بيشتغل بمايك النظارة بس"),
    "no_voice":   ("I didn't hear anyone else speak just now", "مسمعتش حد تاني بيتكلم دلوقتي"),
}
