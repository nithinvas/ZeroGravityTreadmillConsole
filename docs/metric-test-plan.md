# Test plan: every metric on the zero gravity treadmill

## Context

You want to test every metric the built machine shows, using iPhone video as the reference, and have me analyse the results. The software tests pass, but no metric has been checked against an outside reference. Status on 24 December 2026: tools built, no recordings made yet.

**Order matters.** Load feeds almost everything, and belt speed feeds step length, distance and calories. If Stage 1 or 2 fails, fix it before testing people.

## What each metric is checked against

Marks with * are already proposed in `docs/design.md`. The others are my proposals: agree them before testing starts.

| Metric on screen | Reference | Pass mark |
|---|---|---|
| Weight, total and four-corner load, peak deck load | Known weights | within 1% or 0.5 kg |
| COP position, forward/back, sideways | Weight on measured spots | within 1 cm |
| Belt speed | Tape mark on belt, 240 fps video | within 2% |
| Incline | Phone level on the deck | within 0.5° |
| Deck height | Tape measure (the console shows the *requested* height) | within 1 cm |
| Steps | Count in video | at least 98% found, at most 1% false * |
| Cadence, average step time | Video | within 2%, or 2 steps/min * |
| Step and stride length | Video landing times × measured belt speed, plus floor scale | within 5% * |
| Stance, swing, single support | Video | within 30 ms on average |
| Stance %, double support % | Video | within 3 points |
| Left/right difference | Video, plus a deliberate limp | correct side every time |
| Load on each leg (peak, median, % body weight) | Recomputed from raw data; one-leg standing | within 3% of body weight |
| Left/right force curve, both feet down | Second force plate | **Not testable with iPhone** |
| Steps over the weight limit | Recount from raw data | exact |
| Offload %, measured offload | Standing deck load, before and after | within 3 points |
| Chamber pressure | Separate pressure gauge | within 0.01 psi |
| Duration, countdown, walking time | Phone stopwatch / video | within 1 s; walking time within 2% |
| Distance, belt distance, average pace | Measured belt speed × time | within 2%; step-based distance within 5% |
| Calories, METs | Hand calculation with the ACSM formula | exact arithmetic only |
| Heart rate | Chest strap | within 5 bpm |
| Resting SpO₂ | Fingertip oximeter | within 3 points |
| Skin temperature | Contact thermometer beside the band | within 0.5 °C |
| Step width | Rear video with a ruler on the deck | within 2 cm |
| COP test: load share, foot line, wander, 95% area, five answers | Recomputed from raw data; repeat test | see Stage 5 |
| Comfortable speed | Repeat test; walker's own choice | within 0.3 km/h |
| Gait quality score | Recount: accepted steps ÷ all steps | exact |
| Pain, effort, start → peak → end | Values written down as entered | exact |
| Charts, averages, exports, patient trend | Recomputed from the session files | exact after rounding |

## Test stages

**Stage 1. Deck, nobody on it.** Use the **Recording** button on the engineering console's Live tab, not a session, because a session starts the belt. Confirm the current calibration, then:
- Empty deck for 60 s. Then run a session with the empty belt at 3 km/h: it must count **zero steps and zero distance**.
- Leave every weight alone for at least 10 s, and lift it off completely before moving it. Place them in the order on the sheet.
- Known weights at the centre: about 20, 40, 60, 80 kg, going up and then down.
- 20 kg at the centre, at each corner and at two measured in-between spots.
- 40 kg left for 10 minutes, to see drift.

**Stage 2. Belt, nobody on it.**
- Stick tape on the belt and measure the belt's full length. Film 10 turns at 3, 5 and 8 km/h, and 5 turns at 1 km/h. Real speed = length × turns ÷ time.
- Repeat 3 and 5 km/h with a person walking, because load can slow a belt.
- Check incline and height at low, middle and top settings.

**Stage 3. Walking, 0% offload.** Healthy adult staff, not patients: 3 people of different weights.

| Take | Setup | Tests |
|---|---|---|
| 3A **Pilot** | 1 person, 3 km/h, one take from each side | The method itself. Stop here until analysed |
| 3B Timing | 3 people × 2, 3, 5 km/h × left and right side, 45 s steady | Steps, cadence, length, stance, swing, support |
| 3C Long walk | Each person, 5 min at 3 km/h | Distance, time, pace, calories, heart rate |
| 3D Limp | 1 person, one shoe on, 3 km/h | Left/right difference names the correct side |
| 3E Weight limit | 1 person, limit set about 5 kg below their usual peak | Over-limit count |
| 3F Run | 1 confident runner, 8 km/h, 30 s | Running steps; double support shows "none" |

**Stage 4. Offload.** Each person at the console's own presets, 0, 20, 40, 50 and 70%:
- Stand still 20 s, arms off the frame, then walk 1 min at 3 km/h. Go up, then back down.
- Photograph the screen at each level (deck kg, offload %, psi), so each reading has a time.
- **Known trap:** offload % is worked out from the deck's own weight, so it can't prove itself. Chamber air may also press on the deck. If the opening can be sealed safely with nobody inside, inflate it and see whether the empty deck still reads zero.
- The chamber may hide the feet. Film through a clear panel if there is one; otherwise check only step count and cadence here.

**Stage 5. Assessments, each done twice.**
- COP test, 3 people at 3 km/h: 30 s settling plus up to 2 min recording. Rest 10 min and repeat. Film from **behind** for step width.
- Comfortable speed test, 3 people, twice. Hide the speed and compare with the speed they pick themselves.
- COP repeats show normal variation. Two repeats from 3 people give a first look, not a clinical limit.

**Stage 6. Vitals.** Compare band and reference every 30 s: 2 min resting, 5 min walking, 2 min recovery. SpO₂ is resting only.

**Stage 7. Things that go wrong.** The console should show a dash or a reason, never a confident wrong number: holding the handrail, shuffling at 1 km/h, standing still, stepping off mid-session, band removed, speed changed mid-walk.

## How to record a take

1. iPhone 17, Slo-mo **1080p at 240 fps**, tripod, landscape, side-on, 2-3 m away, level with the belt. Bright light, focus locked, different tape on each shoe.
2. Start the video, then the session. **The console starts the belt by itself**, so stand clear on the side rails, pause it and wait until it has fully stopped. Stomp hard and **unevenly: stomp-stomp, pause, stomp**. Start the belt, walk, stop it fully, then stomp the same way again. The stomps line up the two clocks, and an even rhythm can match in the wrong place.
3. No handrail except in Stage 7. Keep the safety key attached and a second person beside the stop button.
4. Fill in one log line per take: take code, person code (T1, T2, T3), speed, offload, camera side, session time, video name, anything odd.
5. Send the **original** video by cable or AirDrop, not WhatsApp, with the whole session folder including `raw/`.

Film only legs, with permission. Use codes instead of names. Use test profiles, not patient records.

## Marking and analysing

| File in `tools/validation/` | Use |
|---|---|
| `sheets/log-sheet.csv` | Every take, ready to fill in |
| `sheets/weights-*.csv` | Weights in the order placed. Correct the kg and positions to what you really used |
| `sheets/readings.csv` | Screen value beside the reference, for everything the video cannot judge |
| `label.html` | Open in Chrome or Safari and step through a video. The first frame where the shoe touches is *lands*; the first frame with the whole shoe clear is *lifts* |
| `compare.py` | The analysis |

Mark all 6 stomps, then at least 20 landings per foot with the lift-offs between them. Mark one take twice to see how repeatable the marking is.

```
cd backend
.venv/bin/python ../tools/validation/compare.py belt     tape.csv --length-m 2.60 --kph 3
.venv/bin/python ../tools/validation/compare.py deck     RECORDING ../tools/validation/sheets/weights-1C.csv --calibration SESSION
.venv/bin/python ../tools/validation/compare.py take     SESSION 3A-L-me.csv --true-kph 2.97
.venv/bin/python ../tools/validation/compare.py check    SESSION
.venv/bin/python ../tools/validation/compare.py labels   first.csv second.csv
.venv/bin/python ../tools/validation/compare.py readings ../tools/validation/sheets/readings.csv
.venv/bin/python ../tools/validation/compare.py report
```

Each metric gets **pass**, **fixable offset** (always wrong by about the same amount), **fail** or **not enough data**. The tool refuses to answer when the video and session do not belong together. `report` writes `reports/Metric validation results.md`.

**No changes to the console's calculations** until the results have been seen.

**Suspicions from reading the code, to check first:**
- *Load on each leg* takes the highest **total** load between two landings. That period includes time with both feet down, so it may read too high (`gait/weightbearing.py`).
- *Distance* and *Belt distance* are calculated differently, so one report can show two different distances (`sessions/summary.py`, `sessions/energy.py`).
- *Toe-off* may be late or early. I also try the published "dip in total force" method beside ours.

## Checking the test tools

- A simulated walk with known answers must come back within one video frame (4 ms).
- Recomputed values must match the saved session report before any video is compared.
- Existing backend and frontend tests must still pass.

## What this cannot prove

The split of load while both feet are down (needs a second force plate), true calories (needs breath-gas equipment), or that "Gait quality" and the COP answers are clinically meaningful (needs a patient study). Three people is enough to find faults, not to publish an accuracy claim.
