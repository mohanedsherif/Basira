# Obstacle alerts count as said only when heard

Branch `basira-obstacle-delivery`, 2026-12-19, based on release 1408d1b. Not deployed, no release built,
**not run on the Raspberry Pi**. Rules: `docs/alert_policy.md`, section "Delivery".

## What changed

- Each alert is queued, started, completed, interrupted, expired or discarded (`GET /diagnostics`:
  `alerts[].status`, `outcome`, `attempts`; totals in `alert_policy.delivery`).
- Only a completed alert counts as said. Otherwise it is due again, if a fresh frame still shows the object
  and the same rule is still met. The sentence is built from that frame.
- "Danger! ... stop immediately" no longer waits behind queued descriptions such as "Warning, car, on your
  left", which have the same voice priority.
- Expiry uses a clock that does not jump when the Pi gets the time from the network.

Camera, OCR, API, control and face recognition files are identical to 1408d1b.

## Tests

Complete suite on the committed code: 1384 passed, 5 skipped, 0 failed. Mobile: 186 of 186.

| Requirement | Tests |
|---|---|
| Danger priority | lost warning repeated at danger priority; goes before queued vehicle descriptions; cuts into a playing sentence (real voice engine) |
| Stale frames | old frames never cause a retry; queued description dropped when detection stalls; age judged by capture time; clock jump |
| Bounded retries | pauses of 1, 2, 4, 4 ... s; a sentence cut off three times is given up; one repeated description on its way at a time |
| Queue and overload | 16 objects at once; several danger warnings at once; dead speaker |
| Mute and unmute | danger still heard; after unmuting, only what is still in view, once |
| Face names | existing name tests; a heard name replaces the lost description |
| OCR pause | a 2 s capture pause loses nothing and repeats nothing |

All in `tests/test_announcement_delivery.py`, `test_alert_policy.py` and `test_face_identity.py`.

## Queue limits

- Ordinary alerts: at most 2 waiting, as before.
- Danger priority has no count limit, as before, but the same sentence is never queued twice. It expires
  after 5 s. Descriptions of vehicles have this priority even when the vehicle is far away.
- Repeats add at most one description at a time over all objects. Each close object repeats its warning at
  most once a second, and only until it is heard.

## Measurements against 1408d1b (Windows PC, not the Pi)

Real detector (YOLO11n, 416 px, 4 threads) and real Piper voice with prepared audio; 100 s of street pictures
changing every 3 s, then 40 s of one unchanged picture. A stand-in player took as long as each sentence lasts.
Two runs per version, alternating; the runs agreed closely.

| Busy scene | 1408d1b | New |
|---|---|---|
| Detection FPS (limited by the 0.132 s interval) | 7.58 | 7.58 |
| Time per frame, median / 95 % | 24-27 / 28 ms | 27 / 28-29 ms |
| CPU | 20 % | 20 % |
| RAM, median | 902-903 MB | 900-902 MB |
| Queue to audio, median / 95 % | 327 ms / 3.4 s | 295 ms / 2.5 s |
| "Stop immediately" to audio, longest | 2.3 s | 0.5 s |
| Sentences / share of time speaking | 29 / 57 % | 27 / 54 % |
| Longest queue | 3 | 3 |

In the unchanged picture both versions spoke two sentences and then stayed silent. 1408d1b spent one on a car
from the previous picture that was no longer there and did not mention the chair in view; the new version
said the chair.

Camera and OCR, whole app with a stand-in camera (**assumed** timings), phone and cloud; nothing was sent to
Railway or OpenAI. Four readings per version: completed, refused, offline, cancelled.

| | 1408d1b | New |
|---|---|---|
| Detection FPS before / capture / cloud wait / after | 7.2 / 1.8 / 7.2 / 7.2 | 7.2 / 2.0 / 7.3 / 7.2 |
| Camera FPS before / capture / cloud wait / after | 30 / 3.8 / 30 / 30 | 30 / 3.7 / 30 / 30 |
| Longest frame age outside / during capture | 0.14 / 1.93 s | 0.14 / 1.87 s |
| CPU / RAM after the readings | 20 % / 770 MB | 20 % / 766 MB |
| Live video back after | 2.03 s | 2.03 s |

With one photograph that never arrives, the new version recovered in 3.3 s and the next reading worked.

## Remaining limitations

1. Completed means the audio was played, not that the wearer heard it (headphones off, loud street).
2. A description already playing is not cut off by "stop immediately" when both have danger priority
   (vehicles). The warning follows when that sentence ends. 1408d1b does the same.
3. In a crowded scene objects are described one after another; some pass before their turn.
4. Vehicle descriptions are still spoken while muted, because of their danger priority, as before.
5. After unmuting, objects still in view are described, the last ones possibly after several seconds.
6. A first danger warning can play up to 5 s late for an object the camera no longer sees. This is on purpose:
   something that fills the view is easily lost by the detector.
7. Detection errors are not fixed: a false detection that persists is also repeated until heard.
8. After an OCR pause a name can be said again once 30 s have passed. Unchanged.
9. Live video and detection still pause about 2 s per reading: one camera does both.
10. The phone app does not show the new statuses. The old timer rules (`BASIRA_EVENT_ALERTS=0`) do not retry.

## Needed on the Raspberry Pi

Validate release 1408d1b first and keep its numbers as the baseline. Then, with a release of this branch:

1. Run the test suite on the Pi.
2. Compare detection FPS, frame age, CPU, RAM, temperature and throttling with 1408d1b over 10 minutes, and
   run `benchmark_ocr_recovery.py` (runbook Part E).
3. With the real headphones, time from an object appearing to hearing it, for both versions, with Piper and
   eSpeak. The headphones' own delay was not measured here.
4. Stand still in front of a chair for 60 s: one announcement.
5. Let a person come close while another sentence plays: the danger warning comes first, and the lost sentence
   returns only if its object is still there.
6. Cover the camera, or walk away, while something is queued: nothing about the old scene is repeated.
7. Mute for 30 s with a chair and a close person in view: only the danger warning; then unmute.
8. Switch the headphones off and on: no burst of old alerts.
9. Start a reading with a recognised person and an obstacle in view: both are handled after the pause.
10. Walk a busy corridor for 10 minutes and judge whether it speaks too much. No simulation answers that.
    `alert_policy.delivery` and `discarded` from `/diagnostics` show what was lost and why.

Do not walk near real traffic for these tests, and have a sighted person along.
