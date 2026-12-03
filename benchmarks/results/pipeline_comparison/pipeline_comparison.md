# Old vs new pipeline on identical scripted sequences

Category: **scripted test**. Old = detector at `c44a260` (loaded from git); new = current code. Frames 0.132 s apart (Pi live rate). Model outputs are hand-written, so this measures decision logic only.

| Scenario | Metric | Old | New |
|---|---|---|---|
| Class flicker: one car read as car/truck/car... | announcements (ideal 1) | 2 | 1 |
| Boundary jitter: a person standing on the left/ahead border | announcements (ideal 1) | 2 | 1 |
| Duplicate boxes: one vehicle reported as car AND truck in every frame | announcements (ideal 1) | 2 | 1 |
| Two critical hazards at once: car and person both very close | delay of the SECOND danger warning, s (ideal 0) | not given in the sequence | 0.0 |
| Approaching car: box grows from 3% to 25% of the view in 1.6 s | first warning that mentions danger/approach, s after it appeared | not given in the sequence | 0.528 |
| Re-recognition: a chair re-read as a person in the same place | person announced? (ideal yes) | yes | yes |
| One-frame false positive at confidence 0.5 | announcements (ideal 0) | 0 | 0 |

What each pipeline said (time after the sequence started):

- **Class flicker: one car read as car/truck/car...** — old: 0.264s Warning, car, ahead; 0.396s Warning, truck, ahead — new: 0.132s Warning, car, ahead
- **Boundary jitter: a person standing on the left/ahead border** — old: 0.000s Someone is to your left; 0.132s Someone is ahead of you — new: 0.000s Someone is to your left
- **Duplicate boxes: one vehicle reported as car AND truck in every frame** — old: 0.000s Warning, truck, ahead; 0.000s Warning, car, ahead — new: 0.000s Warning, car, ahead
- **Two critical hazards at once: car and person both very close** — old: 0.000s Danger! Car is very close, stop immediately; 0.000s Someone is to your right — new: 0.000s Danger! Car is very close, stop immediately; 0.000s Danger! Person is very close, stop immediately
- **Approaching car: box grows from 3% to 25% of the view in 1.6 s** — old: 0.000s Warning, car, ahead — new: 0.000s Warning, car, ahead; 0.528s Caution! Car approaching ahead
- **Re-recognition: a chair re-read as a person in the same place** — old: 0.000s Chair, ahead; 0.396s Someone is ahead of you — new: 0.000s Chair, ahead; 0.396s Someone is ahead of you
- **One-frame false positive at confidence 0.5** — old: nothing — new: nothing
