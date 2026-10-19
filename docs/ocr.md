# Text reading (OCR)

"Read this" / "اقرأ النص" reads printed Arabic and English aloud, offline. This
page covers how it fits into Basira, setup, settings, how to measure it on the
Pi, and what is and isn't verified yet.

## How it works

```
voice ("read this") ─► voice_command/module.py ─► assistant/commands.py (route_command, read_mode)
GPIO / Omi button, R key ─────────────────────────► assistant/assistant.py  Assistant._do_read (worker thread)
   "Reading" (pre-warmed, instant) ◄──────────────────┤
                                                       ▼
   vision/ocr_service.py   capture_still ─ Pi still / Omi Glass photo / next video frame
                           assess_quality ─ blur, dark, glare, tilt, "is there text?"   (text_preprocessing.py)
                           prepare ─ crop to text, CLAHE, denoise, deskew, perspective, upscale
                           engine.recognize ─ Tesseract 5 subprocess, ara+eng        (ocr_engines.py)
                           build_paragraphs ─ RTL/LTR word order, columns            (text_layout.py)
                           ─► OcrResult (text, blocks, boxes, engine confidence, timings, warnings)
                                                       ▼
   assistant/reading_session.py  chunks ─► VoiceEngine.speak() per script run (speech/tts.py)
                                 stop / pause / continue / again / slowly / next paragraph
```

### Where it plugs into the existing code

| Existing part | What changed |
|---|---|
| `assistant/commands.py` | `READING_COMMANDS` (read + controls, English + Egyptian Arabic, matched on `sos.triggers.normalize` text), `read_mode()`. Existing commands route as before. |
| `assistant/assistant.py` | `_do_read` uses `OcrService`; the old vision-LLM read remains as `_do_read_llm`, used only when no OCR engine is installed. Reading controls bypass the worker queue, so they never get "busy". A new request stops the current reading. |
| `voice_command/module.py` | While text is read aloud (`OCR_BARGE_IN`), the echo guard lets the mic through, but only SOS and reading controls act. Overheard read-aloud text is never recorded as conversation. Bare "stop"/"next" with nothing to read is ordinary speech. `save_text` needs the wake word. |
| `speech/tts.py` | `speak()` returns an `Utterance` (wait / cancel / finish reason), with slow rate and `local_only` (Piper/SAPI only). `say*` behaviour is unchanged. |
| `speech/piper.py` | Optional `length_scale` (slow reading). |
| `camera/picamera.py` | `capture_still()`: one high-resolution still, taken by the camera thread itself (`switch_mode_and_capture_array`). |
| `sos/service.py` | `add_trigger_listener()`: every SOS trigger first cancels OCR (kills Tesseract) and stops reading. |
| `ui/headless.py`, `ui/display.py`, `omi/controls.py` | **X** key stops reading. A short GPIO press or Omi single tap stops reading while reading, and describes otherwise. |
| `app.py` | `_attach_ocr()` builds the engine once at start and wires the SOS listener. |

## Setup

**Raspberry Pi OS Bookworm (64-bit):** `scripts/pi_setup.sh` installs it, or run:

```bash
sudo apt install tesseract-ocr tesseract-ocr-ara tesseract-ocr-eng
tesseract --list-langs        # must list ara and eng
```

Bookworm ships Tesseract 5.3. The Debian language packs are the fast models.
For better Arabic (slower), download `ara.traineddata` from `tessdata_best`
into a folder and set `OCR_TESSDATA_DIR` to it. Measure both with the
benchmark below before choosing.

**Windows (development):** install Tesseract from the UB-Mannheim build with
the Arabic language selected. Basira finds it on `PATH` or in
`Program Files\Tesseract-OCR`.

At start the log shows one of:

```
[OCR] Ready — tesseract 5.3.0, languages ara+eng
[OCR] Tesseract not found — 'read' falls back to the vision LLM ...
```

No pip package is needed. Basira runs the `tesseract` program with the image on
stdin and the result on stdout, so nothing is written to disk.

## Voice commands

| English | Egyptian Arabic | Action |
|---|---|---|
| Read text · Read this · What does this say? · What's written here? | اقرأ النص · اقرأ الكلام · اقرئي الكلام اللي قدامي · بصيرة اقرئي | Read (normal mode) |
| Read the sign | اقرأ اليافطة · اقرأ اللافتة | Sign mode (sparse text) |
| Read this page / document / receipt / menu | اقرأ الورقة · اقرأ الصفحة · اقرأ الفاتورة | Document mode (page flattening) |
| Stop reading · Stop | وقف القراءة · وقف · خلاص · بس | Stop |
| Pause reading | استنى | Pause ("Paused") |
| Continue reading · Resume | كمل قراءة · كمل | Continue from the current sentence |
| Read again · Repeat | عيد الكلام · عيد | Replay from memory (no new photo) |
| Read slowly · Slower | اقرأ ببطء · بالراحة | Repeat the current chunk slowly. With nothing read yet, read slowly. |
| Read next paragraph · Next | الفقرة اللي بعدها | Skip ahead |
| Basira, save this text | يا بصيرة، احفظ الكلام ده | Save to local memory (`.runtime/memory.db`) |

The wake word works as elsewhere in Basira. "Read" and the controls work
without it, like "read this" always did. Saving needs it. Controls also work
from the GPIO button, the Omi tap and the **X** key (stop only).

## What the wearer hears

| Situation | Spoken (en / ar) |
|---|---|
| Request accepted | "Reading" / "لحظة، بقرأ" (pre-warmed, instant) |
| Nothing readable after the retry | "I couldn't read any clear text. Please point the camera closer." / "مش قادر أقرأ كلام واضح. قرّب الكاميرا شوية." |
| Bad photo (said **once**, before the single recapture) | blurry → "Hold still", dark → "Try more light", glare → "Tilt it a little", tilted → "Hold it straight", no text → "Move a little closer" |
| Some words uncertain | "I'm not sure about some words." before the text |
| Medicine / dose / warning / expiry, and uncertain or blurry | "This may be important and I'm not sure of every word. Please double-check it." |
| Text touches the frame edge | "Some text may be cut off at the edge." after the text |
| Camera down / OCR failed | "I can't get a picture from the camera." / "Reading failed. Please try again." (never the raw error) |
| SOS during OCR or reading | Nothing from OCR. The SOS speaks. |

## Behaviour details

- **Bounded work.** Each request gets at most `OCR_MAX_CAPTURES` (2) photos and
  `OCR_MAX_PASSES` (2) Tesseract passes per photo. Each pass has a time limit of
  `OCR_TIMEOUT` (12 s), after which the process is killed. The whole request has
  `OCR_TOTAL_BUDGET` (20 s). The recapture happens only when nothing (or nothing
  certain) was read.
- **Preprocessing is conditional.** It always converts to grey. It crops to the
  text region, applies CLAHE (plus median denoise when dark) only on low
  contrast, deskews only between 1° and 30°, and upscales only if text is
  smaller than ~22 px. In document mode it flattens a page that fills ≥25% of
  the frame. The second pass tries adaptive thresholding (glare / dark / low
  contrast) or 180° rotation (upside-down). Which steps help is measured with
  `ocr_bench dataset --variants`, not assumed.
- **Reading order.** Words are reordered within each line, never letters within
  a word. An Arabic line is reversed word by word, and runs of English and
  numbers inside it keep their own order ("السعر 20 جنيه", "اتصل على 010 1234
  5678"). Columns are ordered with an XY-cut: right column first on an Arabic
  page, left first on an English page, with headers first.
- **Confidence.** Confidence is Tesseract's own per-word value (0–100). A
  block's confidence is the mean of its words. When the engine gives no value it
  is `None`, never invented. Words below 20 are dropped as noise. If only a few
  words remain at a mean below 40, the result is "no readable text" rather than
  guesses.
- **Speech.** Text is spoken unchanged, apart from rejoining an English word
  hyphenated across lines. Chunks are sentences of up to 220 characters. Each
  chunk is split into Arabic and English runs, each with its own voice. With
  `OCR_TTS_LOCAL_ONLY` (default) the text goes only to Piper (Pi) or SAPI
  (Windows), never to cloud TTS. If no offline voice is installed, it says so
  instead.
- **Privacy.** Photos live only in memory for one request. Logs show counts,
  confidence and timings, never the text (unless `OCR_LOG_TEXT = True`). The
  last result is kept in RAM for "read again" for `OCR_KEEP_RESULT_S` (10 min).
  It goes into memory only on "save this text" (or `OCR_REMEMBER_TEXT = True`).
  No cloud OCR exists in the code.
- **Safety and resource sharing.**
  - SOS cancels a running OCR at once through the trigger listener, which kills
    the Tesseract process.
  - Tesseract runs as a separate process with `OMP_THREAD_LIMIT=2` and `nice 5`,
    so YOLO and the obstacle monitor keep their CPU.
  - Danger alerts and SOS speech interrupt a reading chunk in the voice engine.
    The session waits for the alert and repeats that chunk. After 5 alerts it
    pauses.
  - The camera is never opened twice: the still is taken by the camera thread.
    Detection misses only the frames of the mode switch.

### Fallbacks

| Missing | Behaviour |
|---|---|
| Tesseract | "read" uses the vision LLM (the previous behaviour; may guess, no confidence). Set `OCR_ENGINE = "tesseract"` to refuse that. |
| `ara` or `eng` data | Runs with what is installed. The result carries `missing_language:ara`. |
| Pi camera still mode | Uses the next live video frame, never an older buffered one. Results warn `low_resolution` below 1000 px. |
| Omi Glass (`SNAPSHOT_SOURCE = "omi_glass"`) | Its photo is used first. |
| Piper voices with `OCR_TTS_LOCAL_ONLY` | "I can't speak the text: the offline voice is not installed." |
| Hailo AI HAT+ | Not used. Tesseract runs on the CPU only (see below). |

## Performance

Initial targets: **< 4 s** from command to the first spoken word for a clear
short sign, and **< 8 s** for an ordinary page. These are targets, not
measurements. Nothing has been measured on a Pi 5 yet.

Measure on the Pi, with the real camera, Basira **not** running (it owns the
camera):

```bash
python -m basira.tools.ocr_bench live --runs 10 --mode sign --json sign.json
python -m basira.tools.ocr_bench live --runs 10 --mode document --json page.json
```

This reports the time of each stage (capture, quality, preprocess, OCR,
layout), command-to-text, command-to-first-audio (Piper synthesis of the first
chunk), CPU seconds, peak RAM of Tesseract and Python, and SoC temperature at
start and end. To measure the full system under load, run Basira and watch the
`[OCR] ... capture Xs ocr Ys total Zs` log lines while `vcgencmd measure_temp`
and `top` run in another shell.

**Hardware acceleration.** Tesseract and PaddleOCR are **not** accelerated by
the AI HAT+ (Hailo). An NPU path would need a text detector *and* an
Arabic-capable recogniser compiled to HEF with the Hailo Dataflow Compiler.
That pipeline has not been verified or measured, so none is shipped. CPU
Tesseract comes first, as planned. Before adding one, require: a model that
runs on Hailo-10H, measured CER/WER on the dataset below at least as good as
Tesseract, and lower end-to-end latency.

**PaddleOCR** is not bundled: it has not been verified on Raspberry Pi OS ARM64
here (paddlepaddle wheels, RAM, Arabic model quality). It can be added later as
another engine with `available()` and `recognize()` (see `vision/ocr_engines.py`)
once those are measured.

## Accuracy evaluation

No accuracy figures exist yet. Never quote one without running this.

1. Collect a labelled set of at least 20 photos per category, taken **with the
   glasses camera**. Categories: Arabic signs, English signs, mixed
   Arabic-English, receipts, printed pages, medicine/product labels, skewed
   text, low light, and empty frames (no text, with an empty `.txt`). Name
   files `ar_*`, `en_*` or `mixed_*`, each with a `.txt` holding the exact text
   in reading order.
2. Run:
   ```bash
   python -m basira.tools.ocr_bench dataset data/ocr_eval --variants --json eval.json
   ```
3. Report CER and WER **separately for Arabic and English** (and mixed), for
   each preprocessing variant. State whether `--arabic-letters` normalisation
   was used. Set the acceptance thresholds from these first measurements, then
   re-run after every change to preprocessing or models.

Empty frames must give no text. Any text read from them is a hallucination bug.

## Hardware test procedure (Pi 5)

1. `tesseract --list-langs` lists `ara` and `eng`. Basira logs `[OCR] Ready`.
2. Clear English sign at ~40 cm: say "read this". You hear "Reading" at once,
   then the text. Note the time to the first word.
3. Arabic sign, mixed sign (e.g. "صيدلية Pharmacy"), and a two-column Arabic page:
   check the word order and that each language uses its own voice.
4. While a page is being read, say "stop reading", "continue reading", "read
   again", "read slowly", "read next paragraph", and the Arabic forms.
   Repeat with the Omi tap and the GPIO short press.
5. Point at a blank wall: you hear the "closer" hint once, then "I couldn't read
   any clear text". No text is invented.
6. Low light and a moving camera: you hear the specific hint once, with no
   repeated retries.
7. A medicine box photographed blurry: you hear the double-check warning.
8. During OCR of a page, and again while reading, trigger SOS (voice "Basira,
   help", GPIO long press, and the mobile app). Reading stops immediately and
   the SOS feedback plays.
9. While reading, walk towards an obstacle: "Stop! Obstacle ahead" cuts in, then
   reading resumes. Object detection keeps announcing during OCR (check the FPS
   in the log).
10. Unplug the camera, then say "read this": "I can't get a picture from the camera".
11. Run `ocr_bench live` (sign and document) and record the results in the table below.

| Measurement (Pi 5 8 GB) | Sign | Page |
|---|---|---|
| Still capture (s) | not measured | not measured |
| OCR (s) | not measured | not measured |
| Command → first audio (s) | not measured | not measured |
| Peak RAM, Tesseract (MB) | not measured | not measured |
| SoC temperature after 10 runs (°C) | not measured | not measured |
| Arabic CER / WER | not measured | not measured |
| English CER / WER | not measured | not measured |

## Status

| Feature | Status |
|---|---|
| Bilingual commands, modes, wake-word rules | Implemented, unit-tested (router + `parse_utterance`) |
| Immediate acknowledgement, short bilingual feedback, no raw errors | Implemented, tested with the real `Assistant` worker |
| Quality checks, bounded single recapture | Implemented, tested on synthetic images |
| Preprocessing (crop, CLAHE, denoise, deskew, perspective, upscale, binarise, 180°) | Implemented, tested on synthetic images. Benefit on real photos **not measured**. |
| Tesseract adapter (pipes, timeout, cancel, missing language packs) | Implemented, tested against a fake `tesseract` subprocess. **Real Tesseract not run in this environment** (that test is skipped when Tesseract is absent). |
| RTL/LTR/mixed word order, column order | Implemented, unit-tested with synthetic word boxes |
| Structured result, engine confidence, warnings, log redaction | Implemented, tested |
| Chunked reading, per-script voices, stop/pause/continue/again/slow/next, alert resume, expiry | Implemented, tested with a fake voice and the real `VoiceEngine` queue |
| Barge-in while reading (controls + SOS only) | Implemented, tested at the `_handle` level. Real echo behaviour with the glasses mic **untested**. |
| SOS preemption (kills OCR, stops reading) | Implemented, tested through the real `SosService.trigger` |
| Pi camera high-resolution still | Implemented, **untested on hardware** (Picamera2 not available here) |
| Piper slow rate (`length_scale`) | Implemented, **untested on hardware** |
| Save to local memory on request | Implemented, tested |
| Benchmark / CER-WER tool | Implemented. Metrics unit-tested. **No measurements yet.** |
| Share text to the mobile app | Deferred: the mobile API has no endpoint for it, and none was invented |
| User-selected region ("read the top line") | Deferred: no pointing UI exists. Crop-to-text is automatic. |
| PaddleOCR / Hailo NPU OCR | Deferred until verified and measured on the Pi (see above) |
| Translation of read text | Not implemented (needs an explicit translation command) |

## Acceptance checklist

- [ ] Invoked by voice without another app: implemented. Verify on the glasses (procedure steps 2–3).
- [ ] Clear printed Arabic and English are read aloud: verify on the Pi with real Tesseract (steps 2–3).
- [x] Core OCR works without internet: Tesseract is local, OCR text uses local TTS by default.
- [x] Reading can be stopped reliably: voice, button and key. Replay and navigation work (tested). Real-mic barge-in still to verify (step 4).
- [x] Poor recognition gives clear feedback instead of invented text (tested). Verify on real photos (steps 5–7).
- [x] OCR does not break existing features: all earlier tests pass. SOS preempts OCR (tested). Verify detection FPS during OCR on the Pi (step 9).
- [ ] Performance and accuracy reported from real measurements: tools ready, numbers still to be measured (step 11, accuracy evaluation).
- [x] Code, tests, configuration and docs are consistent.
