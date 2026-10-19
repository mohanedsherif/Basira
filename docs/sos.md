# SOS: ask a caregiver for help

When the wearer needs help, Basira sends a Telegram message to one caregiver
through a Telegram bot. The message has a current photo from the glasses camera
and the time of the request. An SOS from the mobile app also has a map link to
the phone's location (see [Location](#location)).

> **SOS is not an emergency service.** It sends a notification to a
> caregiver; it does not call the police, an ambulance or any emergency
> number. It works only while the Basira Pi can reach Telegram over the
> internet. Telegram accepting the message does not prove the caregiver has
> read it. If Basira says the request could not be sent, or that it couldn't
> confirm it, the wearer should contact the caregiver another way.

## Ways to ask for help

Every way to trigger SOS goes through the same service
(`src/basira/sos/service.py`). The same cooldown and history apply to all of
them.

| Trigger | How |
|---|---|
| English voice | Say **"Basira, help"** (also "Basira help", "Hey Basira, help me") |
| Arabic voice | Say **"يا بصيرة، إلحقني"** (also "يا بصيرة الحقني", "بصيرة الحقني", "الحقيني") |
| GPIO button | Hold the button on `BUTTON_GPIO` for **2 seconds** |
| Omi button | Hold the Omi pendant / DevKit button for **2 seconds** after its long press starts |
| Mobile app | Tap the big **SOS / طلب مساعدة** button on the SOS tab, once |

### Supported hardware

| Device | SOS trigger | Status |
|---|---|---|
| Raspberry Pi GPIO push button | Hold 2 s | Supported (headless mode). Logic tested with simulated press/release events; not yet tested on a physical button |
| Omi pendant / DevKit | Hold 2 s after the firmware's long-press start | Supported when the device exposes the BLE button characteristic. Tested with simulated BLE events only |
| Omi Glass | **None** | Not supported: no BLE button events, and a 2 s hold **powers the glasses off** (firmware `handleButton`). Basira never maps SOS onto it and logs this on connect. Use voice, GPIO or the app |
| Microphone (voice) | "Basira, help" / "يا بصيرة، إلحقني" | Supported with the existing recognizers |
| Mobile app | SOS button | Supported |

`python -m basira.sos check` prints which of these are set up.

The whole sentence must be the SOS phrase. Sentences that only contain "help",
such as "Can you help me understand this?", "How do I say Basira help?" or
"Do not call Basira help.", do nothing. Before matching, Basira ignores case,
punctuation, extra spaces, Arabic diacritics and tatweel, and treats أ/إ/آ as
ا and ة as ه. The match runs on Basira's final transcript, and no LLM or cloud
classifier is involved. This is a narrow, fixed-phrase match: it rejects the
sentences above, but no phrase matcher can tell every quotation or joke from a
real request.

Basira ignores the microphone while it is speaking
(`VOICE_COMMAND_ECHO_GUARD`), and none of its own spoken phrases matches an
SOS phrase, so Basira cannot set off an SOS by itself. The same final
transcript arriving several times creates only one event (the cooldown).

Voice SOS uses the existing recognizers (the always-on voice commands and the
push-to-talk listener); no extra microphone listener is added. With the
default `VOICE_COMMAND_STT = "whisper"` recognition runs on the Pi, offline.
With `"deepgram"` it needs the internet, but then Telegram does too. The
buttons and the app never depend on speech recognition.

### What happens next

1. Basira saves the event (ID and UTC time) in `.runtime/sos.db`.
2. Basira says **"Sending help."** / **"جاري إرسال طلب المساعدة."** A voice
   trigger answers in the language the wearer used. Button and app triggers
   use `Config.LANGUAGE` (the app sends its own language setting). With
   `LANGUAGE = "both"`, Basira says it in both languages. SOS messages are
   spoken even when Basira is muted.
3. Basira takes a current photo from the camera that detection already uses.
   It does not open the camera a second time.
4. Basira sends the photo and a caption to the caregiver chat, with the
   location (or why there is none), the time in UTC, the trigger source and
   the event ID. Arabic events get an Arabic caption.
5. Basira saves the result and says one of these:
   - **"Help request sent."** / **"تم إرسال طلب المساعدة."** Telegram accepted
     the message.
   - **"I couldn't send the help request. Please contact your caregiver another way."**
     / **"تعذر إرسال طلب المساعدة. حاول التواصل مع الشخص المسؤول عن مساعدتك بطريقة أخرى."**
   - **"I couldn't confirm whether the help request was sent. Please contact your caregiver another way."**
     / **"لم أتمكن من التأكد من إرسال طلب المساعدة. حاول التواصل مع الشخص المسؤول عن مساعدتك بطريقة أخرى."**
     Basira says this when Telegram may have received the message but did not
     confirm it.

"Sent" means that Telegram accepted the message. It does **not** mean the
caregiver has seen it.

SOS speech is queued at the highest ("danger") priority: it goes ahead of scene
descriptions and assistant answers, and sits alongside immediate obstacle
warnings without dropping them. SOS phrases never expire in the queue (live
obstacle alerts do after 5 s). Queuing never waits for the TTS engine, so a
stalled or missing speaker can't hold up delivery.

Offline speech: every fixed SOS phrase (sending, sent, couldn't send, couldn't
confirm, not set up, and "An SOS was already started. Please wait." /
"تم بدء طلب مساعدة بالفعل. يرجى الانتظار.") is pre-generated into the audio
cache at startup and plays offline afterwards. That needs **one start with
internet**, or Piper (`piper-tts` + voices in `models/piper/`), which
synthesises offline on the Pi. The spoken countdown ("Please wait 35 seconds")
is only said when it is cached or can be synthesised locally; otherwise Basira
says the fixed "Please wait" phrase. The app always shows the exact countdown.

### Delivery status

| Status | Meaning |
|---|---|
| `pending` | Saved. Delivery has not started (no request has left the Pi). |
| `sending` | A worker has claimed it: it is taking the photo or talking to Telegram. |
| `sent` | Telegram's API confirmed it accepted the message (`message_id` stored). Not proof the caregiver read it. |
| `failed` | Certainly not delivered: bad settings, no network before sending, retries used up, or too old to send (`expired`). |
| `delivery_unknown` | The request may have reached Telegram, but no confirmation arrived. Never resent automatically. |

`delivery_kind` is `photo` or `text_only`. When there is no photo, the reason is
kept separately in `photo_error` (`no_camera`, `stale_frame`, `camera_error`,
`encode_failed`, `too_large`). A missing photo never stops the alert.

The Telegram Bot API has no idempotency key, so no client can guarantee
exactly-once delivery over the network. Basira instead never repeats a
request that may already have arrived, and says so when it can't be sure.

**Local duplicate prevention.** Each event is delivered by exactly one worker,
even with two Basira processes on one database: a worker must atomically
*claim* the event (`pending` → `sending`, one SQLite write) before it takes the
photo, and the claim carries a 90 s lease. Before every request to Telegram the
worker renews the lease and records that a request may now have left the Pi.
Recovery (at startup and every 30 s while idle) ignores events whose lease is
still running, so it can't take over a delivery in progress. When a lease has
expired:

- a request may have gone out → `delivery_unknown` (never resent);
- nothing was sent yet (e.g. Basira died while taking the photo) → `pending`
  again, sent once if it is under 2 minutes old;
- a worker whose lease was taken over does not send.

This prevents duplicates that Basira itself could cause. It cannot stop a
duplicate on Telegram's side, which is why uncertain requests are reported,
not retried.

### Cooldown

Basira accepts one SOS per 60 seconds, whatever triggered it. The cooldown
starts when an SOS is accepted, even if delivery fails later.

- It is stored in the database, so restarting Basira does not reset it.
- It uses SQLite's write lock, so two triggers at the same moment can never
  both be accepted, even from two processes.
- A trigger during the cooldown creates no event. By voice or button, Basira
  says "An SOS was already started. Please wait 35 seconds." (at most once
  every 10 s; it does not claim the earlier request succeeded). The app shows
  the seconds left, and the API returns `cooldown_remaining` /
  `cooldown_remaining_seconds`.
- The cooldown can be set longer, never shorter than 60 s.
- **Scope:** Basira has one wearer per device, so every trigger on that Pi
  (voice, both buttons, and every phone paired with it) shares one cooldown.
- **Clock policy:** acceptance stores both the wall-clock time and the
  system monotonic clock with the current boot id
  (`/proc/sys/kernel/random/boot_id`). Every Basira process on the Pi, until
  the next reboot, measures the cooldown on the monotonic clock, so changing
  the system time in **either** direction has no effect, also for a second
  process. After a reboot the monotonic clock restarts, so the stored
  wall-clock time is used, capped at one cooldown: a clock set backwards can
  extend it by at most 60 s, but a clock set **forwards** after a reboot can
  shorten it. On systems without a boot id (Windows, macOS) the monotonic
  protection covers only the process that accepted the SOS; other processes
  use the wall clock.
- **Idempotency:** the app sends a key with each tap. The same key again
  returns the original event (HTTP 200), even during the cooldown, and creates
  nothing new. The server's cooldown is always the one that decides.

### Long presses

- **GPIO button** (`BUTTON_GPIO`, the Pi's headless mode):
  - Short press: describe the scene, as before.
  - Release after 0.8 s: ask by voice.
  - Hold for 2 s: SOS. It fires once while the button is still held, and
    releasing it afterwards does nothing.

  With SOS on, "ask" starts when the button is **released**, not at 0.8 s
  while held. Otherwise a press on its way to an SOS would first start
  recording a question.

  Wire a momentary push button between the chosen BCM GPIO pin and GND. The
  pin uses gpiozero's internal pull-up (pressed = low), as before. Basira
  doesn't choose a pin and there is no environment variable for it: edit
  `BUTTON_GPIO = None` in `src/basira/config.py` to the BCM pin number, for
  example `BUTTON_GPIO = 17`. It needs headless mode (`HEADLESS = True`, the Pi
  default) and `gpiozero` (preinstalled on Raspberry Pi OS). The button works
  even before the camera sends its first frame. Only the hold time comes from
  the environment (`BASIRA_SOS_LONG_PRESS_MS`, minimum 500).
- **Omi pendant / DevKit:** single tap (describe) and double tap (read) are
  unchanged. The Omi firmware reports a long press as `LONG_START` (state 3)
  and then `RELEASE` (state 5). Basira times the hold from `LONG_START` with a
  monotonic clock:
  - Released within 2 s: "who is this", as before. Basira now runs it on
    release instead of on `LONG_START`.
  - Held for 2 s or longer: SOS, once.

  Because the firmware only sends `LONG_START` after its own hold threshold,
  the physical press is longer than 2 s. A disconnect cancels a press in
  progress.
- **Omi Glass cannot trigger SOS with its button.** It has no BLE button
  characteristic, so it sends no button events. Its firmware
  (`hardware/omi_glass/src/app.cpp`) also powers the glasses **off** after a
  2-second hold. Use voice, a GPIO button or the app with Omi Glass.

Duplicate press notifications, a release without a press, and contact bounce
under 50 ms are ignored. Repeated tap notifications within 300 ms are dropped.

## Photo and failure handling

| Situation | What Basira does |
|---|---|
| Camera frame newer than 2 s | Sent as the photo (downscaled to ≤1280 px JPEG, kept in memory only) |
| Only an older frame | Waits up to 3 s for a new one. It never sends an old frame as if it were current |
| No current frame | Sends a **text-only** alert that says the photo was unavailable. History shows it as "Text only" |
| Telegram rejects the photo (400) | Sends the alert as text instead |
| No internet / DNS failure / connection refused | Retries twice (2 s, 4 s), then **failed** (`network_error`) |
| Rate limit (429) | Waits `retry_after` (up to 30 s), 3 attempts at most, then **failed** |
| Bad token (401/404), chat not found (400), bot blocked / not started (403) | **Failed** with a clear reason, no retry |
| Timeout after sending, dropped connection, Telegram 5xx, unreadable answer | **delivery_unknown**: never resent automatically, and no text fallback after an uncertain photo, to avoid duplicate alerts |
| Speech fails | Basira still sends the alert and records the speech failure |
| Basira restarts during delivery | A request that may have been sent → **delivery_unknown**. An event never sent and under 2 minutes old → sent now (the caption shows its original time). Older → **failed** (`interrupted`) |
| An event waits more than 2 minutes before delivery starts | **failed** (`expired`), never sent late as if it were current |
| Basira shuts down | The delivery in progress gets up to 5 s. Queued events stay `pending` and are handled by the restart rules above |

Photos respect Telegram's `sendPhoto` limits (10 MB, aspect ratio at most 20)
and are downscaled to 1280 px.

Photos are not stored. The history keeps only metadata, plus the location when
the phone sent one. The bot token never appears in logs, the database, the API
or the phone app.

## Location

The Pi has no GPS, so the location comes from the phone, and **only an SOS
tapped in the mobile app includes one**. The caption then has a Google Maps
link, for example:

```text
📍 Location: https://maps.google.com/?q=30.044420,31.235712
Accuracy: about 12 m
```

| Situation | What the caption says |
|---|---|
| App SOS, fresh fix | Map link and accuracy |
| App SOS, only an older last-known fix (up to 10 min) | Map link, accuracy and "Location recorded 5 min before the request." |
| App SOS, no fix (permission denied, GPS off, no fix within 3 s, older than 10 min) | "Location unavailable: the phone could not get a location." |
| Voice, GPIO or Omi button | "Location: not sent (only help requests from the phone app include a location)." |

How the app gets it:

- The app asks for location permission (while in use only, never background)
  when the SOS tab opens, so no dialog appears during an emergency. If access
  is off, the SOS tab says so. The tap itself never asks.
- On a tap, a last-known fix under 60 s old is used at once. Otherwise the app
  waits at most **3 s** for a fresh fix, then falls back to a last-known fix
  under 10 min old, or sends without a location. A location problem never
  stops or fails the SOS.
- The app sends the fix's **age**, not its clock time, so a wrong phone clock
  can't misdate it. The Pi stores `latitude`, `longitude`,
  `location_accuracy_m` and `location_at` with the event.
- A malformed location (out of range, not a number, older than 1 hour) is
  dropped and the SOS is accepted without it. A retry with the same
  idempotency key keeps the first location.
- The API and history only expose `location_available`, never the
  coordinates. Logs never print them.

## Setup

### 1. Create the bot (BotFather)

1. In Telegram, open **@BotFather** (check for the blue verified tick) and
   send `/newbot`.
2. Choose a name, for example "Basira Alerts", and a username ending in `bot`,
   for example `basira_family_alerts_bot`.
3. BotFather replies with a token like `123456789:AA...`. Keep it secret.
   Anyone with the token controls the bot.

### 2. Get the caregiver's chat ID

A bot cannot message someone who has never talked to it.

1. The caregiver opens the bot (`t.me/<bot username>`), taps **Start** (or
   sends `/start`), and then sends any message.
2. On the Pi or another trusted computer, ask Telegram itself (never a
   third-party "get my chat ID" site or bot, which would see the token):

   ```bash
   curl -s "https://api.telegram.org/bot$TELEGRAM_BOT_TOKEN/getUpdates"
   ```

   Don't paste this URL into chats or shared documents, because it contains
   the token.
3. Find `"chat":{"id": ...}` in the reply. For a private chat it is a
   positive number such as `987654321`.
   - **Group of caregivers:** add the bot to the group, send a message in the
     group, then use the negative ID shown, such as `-1001234567890`.
4. If `getUpdates` is empty, send the bot another message and reload.

### 3. Configure Basira

Put the settings in `/home/pi/Basira/.env` on the Pi. The systemd unit also
loads this file (`EnvironmentFile`), and Basira reads it during manual runs.
Already-exported environment variables take precedence. On Windows you can still
set `$env:TELEGRAM_BOT_TOKEN="..."`. See [`.env.example`](../.env.example).

One variable per line, with no comment after the value (systemd would make the
comment part of the value):

```dotenv
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
BASIRA_SOS_ENABLED=true
BASIRA_SOS_COOLDOWN_SECONDS=60
BASIRA_SOS_LONG_PRESS_MS=2000
```

| Variable | Read by | Meaning |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | `sos/service.py`, `sos/__main__.py` | Bot token from BotFather (secret) |
| `TELEGRAM_CHAT_ID` | `sos/service.py`, `sos/__main__.py` | Caregiver chat, e.g. `987654321` |
| `BASIRA_SOS_ENABLED` | `config.py` `SOS_ENABLED` | `false` turns SOS off |
| `BASIRA_SOS_COOLDOWN_SECONDS` | `config.py` `SOS_COOLDOWN_SECONDS` | Values below 60 are raised to 60 |
| `BASIRA_SOS_LONG_PRESS_MS` | `config.py` `SOS_LONG_PRESS_MS` | GPIO / Omi hold time; minimum 500 |

Use the names exactly as shown: Basira had no Telegram or SOS settings before
this feature, so none are renamed. The settings that are not secret also live
in the "SOS" section of `src/basira/config.py` (photo age and timeout, and how
long after a restart an unsent event is still sent).

If the token or chat ID is missing or malformed, the rest of Basira still runs
normally. SOS reports "not set up" by voice, in the app, and in the startup log
(`[SOS] Unavailable (sos_unconfigured): TELEGRAM_BOT_TOKEN is not set`). The
log never prints the values. Set `BASIRA_SOS_ENABLED=false` to turn SOS off
completely.

Check the settings without sending anything:

```bash
python -m basira.sos check
```

## Mobile app

The app's first tab is **SOS**. It has:

- A large button labelled **SOS / طلب مساعدة**, with its own screen-reader label
  and hint. One tap sends the request; there is no confirmation dialog.
- Status shown with text and icons, not only colour: submitting (on its way
  to the Pi), accepted (stored by the Pi), sending, sent (accepted by
  Telegram), failed, delivery uncertain, cooldown, offline, not set up. An HTTP
  "accepted" answer is never shown as "sent".
- The seconds left in the cooldown. The button is disabled during the
  cooldown, and the last event's real status stays on screen. Screen readers
  hear the state change once, not every countdown second.
- A short vibration confirms the tap.
- After reopening the app, the status and cooldown come from the Pi. The app
  polls every 3 s while an alert is being delivered or the cooldown runs, and
  every 15 s otherwise.
- **Lost answers.** Before sending, the app saves the submission (its key) in
  the phone's secure storage. If the answer is lost, the submission stays
  *unresolved*, also across an app restart. Every later tap reuses that same
  key, however much time has passed, until the app can check the outcome with
  the read-only `GET /api/sos/requests/<key>`:
  - it arrived → resolved; the screen shows that event, and a new tap is a new
    request (the Pi's cooldown decides whether it is accepted);
  - it never arrived → resolved, nothing was sent, and the app says "An earlier
    SOS tap did not reach Basira … Tap SOS again if you still need help."
  The app never re-sends an old tap by itself when it reconnects. It only
  looks it up. A tap retries automatically only once, straight away, with the
  same key.
- **SOS history:** local times, trigger source, delivery status, photo or text
  only, whether a location was sent, and a safe explanation for failures.
- A language setting in Settings (English / العربية) for the SOS screens and
  the spoken answer. Arabic text is laid out right to left.

API (pairing code required, like every other mobile route):

| Method | Path | Result |
|---|---|---|
| `POST` | `/api/sos` `{"language": "en"\|"ar", "idempotency_key": "...", "location": {"latitude", "longitude", "accuracy_m", "age_seconds"}}` (location optional) | `202` accepted, `200` same key again (original event), `429` cooldown (`cooldown_remaining`), `503` unavailable (`error_code`) |
| `GET` | `/api/sos/status` | `enabled`, `configured`, `available`, `unavailable_reason`, `delivery_failing`, `cooldown_active`, `cooldown_remaining`, `last_event` |
| `GET` | `/api/sos/history?limit=20&before=<cursor>` | `events` (newest first, stable order), `next_cursor` |
| `GET` | `/api/sos/events/<id>` | `{"event": ...}`, or `404` for an unknown event or one that isn't this wearer's |
| `GET` | `/api/sos/requests/<key>` | The event created by that idempotency key, or `404` if it never arrived. Read-only |

Invalid input (bad key, language or paging numbers) gets `400`; a missing or
wrong pairing code gets `401`.

`available` means SOS is enabled and the settings are valid (**configured**).
It never means Telegram is reachable: `delivery_failing` is true when the latest
alert failed or could not be confirmed.

The server always sets the source to `mobile_app` and the owner to this
device's wearer. Basira has one wearer per device, identified by the pairing
code. Responses never include the token, the chat ID, file paths or raw
Telegram error text.

**Access boundary:** the mobile API listens on the local network
(`MOBILE_API_HOST = "0.0.0.0"`, port 8080) and every route, SOS included,
needs the pairing code in `Authorization: Bearer`. Don't forward this port to
the internet. The pairing code is the only credential; keep it in the
wearer's household.

Wrong pairing codes are rate-limited **per client address**: after 5 wrong
codes within 60 s, that address gets `429` (with `Retry-After`) for 30 s,
doubling up to 15 minutes, and its requests are refused without the code even
being checked. Other addresses, such as the already paired phone, keep full
access, SOS included, so a guesser can't lock the wearer out. The log names
the blocked address but never the code that was tried.

## Manual acceptance checklist

Automated tests (`python -m pytest`, `cd mobile && npm test`) use fake
Telegram, camera, audio, clock and button events. They never contact anyone,
and they are **not** hardware or live-service verification. Record each item
below as passed only after doing it on the real device.

Use a **designated test chat**, never the real caregiver, until the end:

1. **Setup.** Create a separate Telegram test account or group and put its
   chat ID in `TELEGRAM_CHAT_ID`. `python -m basira.sos check` should say
   `Telegram: configured`. `python -m basira.sos send-test --yes` sends a
   message labelled **TEST** (no event, no cooldown); confirm it arrives.
2. **English voice.** Start Basira (`python -m basira`, or the systemd
   service). Say **"Basira, help"**. Expect "Sending help.", then "Help
   request sent.", and a photo with caption in the test chat.
3. **Cross-source cooldown.** Within 60 s, hold the GPIO button, then tap SOS
   in the app. Expect the spoken "An SOS was already started. Please wait …"
   (at most once per 10 s), the countdown in the app, and **no** new message.
4. **Arabic voice.** After 60 s, say **"يا بصيرة، إلحقني"**. Expect Arabic
   speech and an Arabic caption.
5. **GPIO long press.** After 60 s, hold the GPIO button for 2 s. SOS fires
   while still held; releasing does not also run "describe". A short press
   still describes the scene.
6. **Omi pendant / DevKit** (if used). Hold the button past its long-press
   start for 2 s: one SOS. Shorter holds still run "who is this". With Omi
   Glass, confirm the log says it sends no button events, and do **not** hold
   its button (that powers it off).
7. **Mobile SOS.** After 60 s, tap SOS once. The screen should go through
   "sending your request" → "Basira received" → "sending" → "Telegram
   accepted", and the phone should vibrate briefly. Check it with TalkBack /
   VoiceOver in English and Arabic.

   **Location:** allow location when the SOS tab first opens. Outdoors, the
   caption's map link should open at the phone's real position, with an
   accuracy line. Then deny location in the phone's settings and, after 60 s,
   tap again: the tab should say location is off, the SOS should still go
   through, and the caption should say "Location unavailable". Try once
   indoors with poor GPS too: the alert should not be delayed by more than
   about 3 s.
8. **Real camera capture.** Check that the photo in the test chat is current,
   not an old frame.
9. **Camera failure.** Cover the camera or stop the stream, wait 60 s, and
   trigger. Expect a text-only alert with "Photo unavailable", and "Text only"
   in the history.
10. **Network failure.** Disconnect the Pi from the internet and trigger.
    After the retries, expect "I couldn't send the help request…" and
    **Failed** with "Basira could not reach Telegram" in the history.
11. **Uncertain delivery.** Block Telegram *after* connecting, for example by
    dropping outgoing packets to api.telegram.org mid-request with a firewall
    rule, so the request times out. Expect "I couldn't confirm whether the
    help request was sent…", **Delivery uncertain** in the history, and no
    automatic resend.
12. **Lost app response.** Turn on flight mode on the phone, tap SOS, wait
    more than 10 s, turn WiFi back on and tap again. The history should have
    at most one new event.
13. **History after restart.** Restart Basira and force-close and reopen the
    app. The SOS history and the last event's status should be the same.
14. **Audio priority.** While Basira is describing a scene, trigger SOS. The
    description should stop and "Sending help." should play at once.
    Obstacle warnings must still be spoken.
15. **Offline speech.** With the Pi offline (after one online start, or with
    Piper), trigger SOS and a cooldown. All SOS phrases should still be spoken.
16. **Go live.** Put the real caregiver's chat ID back, restart Basira, and
    tell the caregiver what an alert looks like and that it is not an
    emergency service.
