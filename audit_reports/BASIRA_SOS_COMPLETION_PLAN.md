# BASIRA: SOS Completion Plan

Date: 2026-12-16. Status: **PLAN.** No SOS code was changed in phase 1, every test stays in dry
run (`BASIRA_SOS_DRY_RUN=true`), and no real Telegram message was or will be sent without your
explicit approval and a consenting recipient.

## 1. What exists and is kept (inspected 2026-12-16)

| Part | Where | State |
|---|---|---|
| Durable record before any send | `services/sos.py: SosStore` (SQLite, WAL, `synchronous=FULL`, append-only `sos_history`) | Good, keep |
| Honest states | `pending → sending → accepted / retrying / failed / unknown`, plus `dry_run`, `cancelled` | Good; "accepted" means **Telegram accepted it**, never "delivered" |
| Idempotency | same `request_id` joins the same alert; presses within `SOS_COOLDOWN` (60 s) join; `RESTARTABLE_STATES` = failed, cancelled | Good |
| Possible-duplicate labelling | resend after a timeout is prefixed `POSSIBLE REPEAT` | Good |
| Crash recovery | `sending` at start-up → `retrying` with `maybe_sent` | Good |
| Retries | 5 attempts, 5/10/20/40 s backoff, Telegram `retry_after` honoured | **Too short** (about 75 s, then gives up) |
| Transport | one Telegram chat from `.env` | **One recipient, not editable** |
| Location | API accepts `latitude`/`longitude`; app never sends them; `_format` prints "not available" | **Missing** |
| Mobile trigger | `onLongPress` (default 500 ms), no countdown | **Accidental activation risk** (BUG-029) |
| Phone fallback | none: if the Pi has no internet, nothing is sent | **Missing** |

## 2. Design of the remaining parts

### 2.1 Emergency contacts (mobile management)

* New table `sos_contacts(id, name, channel, address, verified_at, enabled, created_at)`;
  `channel` = `telegram` (chat id) first; `sms` reserved for the phone fallback (§2.5).
* API (bearer-token protected, like every route): `GET /sos/contacts`, `POST /sos/contacts`,
  `DELETE /sos/contacts/<id>`, `POST /sos/contacts/<id>/test`.
* A contact counts only after a **test message** the contact confirms receiving (`verified_at` set
  by the user in the app after the contact says "received"). The Bot API cannot confirm reading,
  so verification is a human step, stated as such in the app.
* App screen: list, add (name + Telegram chat id, with a short guide: the contact must start a
  chat with the bot first), test, remove with a **confirmation dialog**.
* Sending: one `sos_deliveries(event_id, contact_id, status, attempts, provider_ref, ...)` row per
  contact, with the same state machine per contact. The alert's overall status is derived:
  `accepted` when **at least one** contact's provider accepted; the app shows each contact.
* Secrets: chat ids are not secrets but are personal data: stored in the Pi database only, never
  logged in full (last 4 digits in logs).

### 2.2 Phone GPS location, with permission

* `expo-location` (Expo SDK 58 module; works in Expo Go). Permission asked **once, in the SOS
  setup screen**, with the reason in plain words, never at the moment of an emergency.
* On SOS press: send the SOS **at once** with the last known fix if it is younger than 2 minutes
  (`getLastKnownPositionAsync`); in parallel request a fresh fix with a **5 s budget**; when it
  arrives, `POST /sos/<id>/location` updates the alert and a follow-up message is sent ("Updated
  location ..."). **An SOS is never delayed waiting for GPS.**
* Fields stored and sent: latitude, longitude, **accuracy in metres**, **fix time** (UTC) and its
  age at send time, source (`last_known` / `fresh`). Message: "Location (±35 m, 40 s old): map link".
* Permission denied or no fix: the alert says "Location: not available (permission denied)" or
  "(no fix)", honestly.
* Schema: add `accuracy_m`, `location_at`, `location_source` to `sos_events` (schema version 2,
  migration in `_migrate`).

### 2.3 Offline persistence

* Pi: already durable. Add a **long retry tail**: after the fast attempts, retry every 60 s for up
  to 30 minutes (`SOS_RETRY_WINDOW`), spoken "Emergency alert still not sent, still trying" every 5
  minutes at danger priority, then `failed`/`unknown`.
* Phone: keep a local queue (`expo-secure-store` is small; use a JSON file via `expo-file-system`)
  of SOS presses not confirmed by the Pi, so a press made while the Pi is unreachable is
  delivered to the Pi when it comes back, with its original press time and `request_id`.

### 2.4 Reliable retries and recovery, duplicate prevention

* Keep `request_id` idempotency end to end: the phone generates it once per press and reuses it on
  every retry to the Pi (already so for the Pi API).
* Per-contact deliveries (§2.1) keep the existing `maybe_sent` / `POSSIBLE REPEAT` logic per
  contact, so a retry to contact B never resends to contact A who already accepted.
* Restart recovery: as now, per delivery row.

### 2.5 Phone fallback when the Pi has no internet

* If the Pi reports `retrying` with a network error for more than 30 s, the app offers (spoken
  through the phone and shown) **"Send from this phone"**: it opens the SMS composer
  (`expo-sms`) pre-filled to the verified SMS contacts with the message and location. The user must
  tap Send: an app cannot send SMS silently on iOS, and should not on Android.
* Recorded as delivery channel `sms_composer` with state `handed_to_user` (never "sent").

### 2.6 Cancellation

* Keep: cancel allowed in `pending` and `retrying`, refused during `sending` (honest).
* New: **3-5 s countdown** after the trigger (app: `delayLongPress` 1.5 s, then a countdown screen
  with a large Cancel; GPIO: 2 s hold, then a spoken countdown "Sending emergency alert in 3, 2,
  1", cancel by pressing again). The countdown is local; nothing is sent before it ends.
* After acceptance, "cancel" sends a follow-up "False alarm, please ignore" to the contacts who
  accepted, only on explicit confirmation.

### 2.7 Provider acceptance versus recipient acknowledgement

* Spoken and shown wording, fixed:
  * `accepted`: "Emergency alert sent to Telegram for <n> contact(s). Delivery to their phone is
    not confirmed." Never "delivered", never "received".
  * Optional **acknowledgement**: the message includes a short reply code; a contact who replies
    to the bot with it (`getUpdates` polling by the Pi) marks the delivery `acknowledged` with the
    time. That is the **only** state that may be spoken as "<name> has seen your alert".
* `unknown`: "The alert may have been sent, but this was not confirmed."
* `failed`: "Warning, the emergency alert could not be sent. Call for help another way."

## 3. Test plan (all dry run)

| Test | How | Real send? |
|---|---|---|
| Contact CRUD, validation, delete confirmation | API + mobile unit tests | no |
| Location: fresh fix, last known, permission denied, timeout, never delays the SOS (> 1 s budget fails the test) | mobile tests with a mocked `expo-location` | no |
| Per-contact deliveries, partial acceptance, `POSSIBLE REPEAT` per contact | `FakeTransport` in `tests/test_sos.py` | no |
| 10-minute outage simulation: alert accepted after the network returns; spoken "still trying" | fake transport failing then succeeding, fake clock | no |
| Crash during send → recovery → labelled resend | existing pattern, per delivery | no |
| Countdown cancel (app, GPIO) | unit + UI tests | no |
| Acknowledgement parsing | recorded `getUpdates` JSON fixtures | no |
| **Controlled live send** | one consenting recipient, written approval, `BASIRA_SOS_DRY_RUN=false` for that test only, then back to true | **only with your approval** |

## 4. Hardware and field acceptance

* GPS: outdoor fix within 50 m of a reference within 5 s with a warm phone; indoor result recorded
  honestly (accuracy figure shown).
* The SOS is recorded on the Pi within **1 s** of the countdown ending, with location denied.
* Network outage of 10 minutes: alert accepted after reconnection, no unlabelled duplicate.
* Physical GPIO button (optional, `GPIO_SOS_HOLD` 2 s): a 0.5 s brush never triggers; a 2 s hold
  triggers exactly one alert.

## 5. Dependencies and effort (estimate)

| Item | Dependency | Effort |
|---|---|---|
| Contacts table, API, app screen | none | 2.5 d |
| Location (app + Pi schema v2) | `expo-location` (needs your approval to add) | 1.5 d |
| Long retry tail, spoken progress | none | 0.5 d |
| Phone queue + SMS composer fallback | `expo-sms`, `expo-file-system` | 2 d |
| Countdown (app, GPIO) | none | 1 d |
| Acknowledgement by reply code | none | 1 d |
| Dry-run test suite above | none | 1.5 d |
| Controlled live send | **your approval**, consenting recipient | 0.5 d |
