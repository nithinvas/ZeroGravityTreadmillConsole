# AI analysis on the patient page

How to build it with no internet, what it can honestly say, and where the line
is between an observation and a prescription.

## The short answer

**Most of what you want is not a language model, and should not be.** The
valuable part — "her step length has not moved in four sessions", "he went over
the surgeon's limit on a third of his steps today, up from a twentieth" — is
arithmetic over data you already store. It runs in milliseconds, it is
explainable to a clinician and an auditor, and you can write a test for it.

A language model is useful for exactly one thing here: turning those findings
into a paragraph a therapist reads in five seconds instead of a table they
skip. That is worth having, and it is the second job, not the first.

So: two layers, built in that order.

```
   session records  ──►  insights engine  ──►  findings (numbers + evidence)
   (already stored)      (pure Python)              │
                                                    ├──►  the patient page, as cards
                                                    └──►  local model  ──►  one paragraph
                                                          (optional)
```

The rule that keeps this safe: **the engine computes, the model only phrases.**
The model never sees raw samples and is never asked for a number. It is handed
findings that are already true and asked to write them in English. A model that
can invent a statistic will eventually invent one into a patient record.

## What you already have to work with

Per session, on disk, for every patient:

| | |
|---|---|
| cadence, step length, stride length, step time | each as median, q1, q3 — so variability comes free |
| weight bearing | per-leg peak, steps over the surgeon's limit, quality flag |
| offload | the BWS percent the session ran at |
| volume | walking time, distance, steps accepted vs detected |
| conditions | every speed change within a session, with its own block of the above |
| context | diagnosis, body weight, date, who ran it |

That is a richer base than most of this category ships with. Nothing below
needs a new sensor.

## The insights worth computing

Ordered by what a therapist will actually act on.

**1. Offload weaning.** The single most important trend on an anti-gravity
treadmill, and nothing in the console tracks it today. A patient who has gone
40% → 30% → 20% while holding cadence is recovering; one stuck at 40% for six
sessions is not progressing, however good each individual session looks. This
is the headline insight.

**2. Progress against their own baseline.** Cadence, step length and walking
time versus this patient's first session and versus last week. Their own
baseline, never a population norm — a 71-year-old six weeks after a hip
fracture and a 38-year-old after an ACL repair share no useful reference.

**3. Weight-bearing compliance over time.** You already count steps over the
limit within a session. The trend is what matters: a patient going from 80% of
steps over the limit to 10% is learning to offload their leg, which is the
point of the prescription.

**4. Symmetry.** Left/right peak difference across sessions. For a unilateral
injury this is the recovery curve. Carry the decomposition's own quality flag
with it, and say nothing when the legs could not be separated.

**5. Variability.** The IQR you already compute on step time is a recognised
marker of unsteady gait. Widening variability at a constant cadence is worth
flagging; it often precedes a fall.

**6. Plateau and regression.** The two findings a therapist most wants pushed
at them: "no measurable change in four sessions" and "step length down 15% on
last week". Both are simple change detection over a short series.

**7. Attendance.** Gaps between sessions, and walking minutes per week. Dull,
and it explains a great deal of apparent plateau.

A finding should always carry its evidence: the numbers, the session ids, and
how many sessions it is based on. Three sessions is a hint; ten is a trend, and
the card should say which it is.

## Running a language model with no internet

Perfectly possible, with eyes open about the hardware. The console is a GMKtec
N150: four efficiency cores, no usable GPU, and — the part that decides this —
single-channel memory at roughly 25 GB/s in practice. Local model speed is set
by memory bandwidth, not cores.

| model | file (Q4) | rough speed | 120-word summary |
|---|---|---|---|
| ~1B (Llama 3.2 1B, Qwen2.5 1.5B) | 0.8–1.1 GB | ~15–25 tok/s | 7–11 s |
| ~3B (Llama 3.2 3B, Qwen2.5 3B) | ~2 GB | ~5–8 tok/s | 20–32 s |
| 7B and up | 4 GB+ | ~2–3 tok/s | over a minute |

Those are estimates from the bandwidth, not measurements — worth half an hour
with `llama-bench` on the actual machine before committing.

**The shape that works:** `llama.cpp` built CPU-only, a quantised 1–3B
instruct model, invoked once when a session ends, writing its paragraph into
the session folder beside the report. By the time the therapist opens the
patient page it is already there. Nothing waits on it, and nothing breaks if
the model is missing — the finding cards are the feature, the paragraph is the
polish.

**Do not** put it in the request path of a screen. A therapist tapping a
patient and waiting 20 seconds will stop tapping.

**Packaging.** The release tarball is 391 KB today. A model is two to five
thousand times that, so it does not belong in it. Ship it as a separate
one-time payload — installed by `provision.sh --with-model`, or copied from a
USB stick to `/var/lib/treadmill/models/`. Releases stay small and a console
without the model simply shows the cards.

## What it may say, and what it may not

This is the part that matters more than the engineering.

The moment the console says *"reduce offload to 20%"* it is making a treatment
recommendation, and it stops being a measuring instrument. In India that is the
difference between a device that might argue for a low-risk class and one that
cannot; the same logic applies to CE and FDA. You already lose the Class A
software exemption by having load cells. Do not spend the rest of the margin on
a sentence.

**Safe — observations and questions:**

> Cadence has held at 104–108 steps/min across the last five sessions while
> offload stayed at 40%. Step length is unchanged since 12 October.
>
> 31% of steps exceeded the 35 kg limit today, against 8% last week.
>
> Left/right difference has narrowed from 22% to 9% over eight sessions.
>
> Nothing has changed measurably in four sessions — worth reviewing the plan.

**Not safe — instructions and diagnoses:**

> ~~Reduce offload to 20%.~~
> ~~This patient is ready to progress to overground walking.~~
> ~~The pattern suggests quadriceps weakness.~~

The test: does the sentence tell the clinician *what the machine measured*, or
*what to do about it*? The first is yours. The second is theirs.

Say it on the screen too. A line under the panel — "Measured on this machine.
Not a clinical assessment" — costs nothing and is the difference between a tool
and a claim. There is already precedent in the console: the gait-quality score
carries exactly that caveat.

## What I would build, in order

**First, the engine, no model at all.** `treadmill/insights/`, pure functions
over the session index, returning findings with evidence. A panel on the
patient page showing them as cards. Perhaps a week. Ship it and watch whether
therapists read it — that answers whether the second layer is worth anything.

**Second, the narrative**, if the cards prove useful. `llama.cpp`, a 1B model,
run at session end, paragraph cached in the session folder, feature flag off by
default. Strictly phrasing what the engine found.

**What I would not do:** a chat box. It invites exactly the questions the
machine must not answer, it needs a model too big for this hardware to be
responsive, and every answer is unlogged and unrepeatable in a clinical record.

## The honest caveat

Insights computed from a machine with a dead load cell are confident nonsense.
`zerogravity` has had a failed bottom-left cell since October — every weight it
records reads about 26% low, which means weight-bearing compliance, peak load
and symmetry are all wrong there right now. The cell-health monitor already
knows. Whatever this feature becomes, it should refuse to draw trends across
sessions the console flagged as suspect, and say why.
