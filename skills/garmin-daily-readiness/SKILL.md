---
name: garmin-daily-readiness
description: Assess whether the athlete should train TODAY based on overnight and morning recovery-readiness data (training readiness, sleep, HRV, resting HR, Body Battery, stress, respiration, SpO2, training status) AND, when there is a workout scheduled for today, ADAPT it — keep / reduce intensity / shorten / move / replace / cancel / insert rest — proposing the change as a DRAFT for approval. Use when the user asks "how should I train today", "should I change today's workout", "I slept badly, should I still do my intervals", "am I recovered", "what's my readiness/recovery this morning", or "is today a good day to train hard". Do NOT use to DESIGN a workout or build a multi-week training plan/program (that is daniels-running-planner / garmin-plan-designer), to review the WHOLE week planned-vs-completed or plan NEXT week (garmin-weekly-review), to analyze a COMPLETED workout (garmin-debrief), to assess multi-week load/overtraining (garmin-load), to check login/connection (garmin-session), or to report units/timezone/profile (garmin-profile).
metadata: {"clawdbot":{"emoji":"⌚","requires":{"bins":["gcoach"]}}}
---

# Garmin Daily Readiness

The flagship **daily-loop** skill (S08). It answers ONE question: *given this
morning's recovery data, how should the athlete train TODAY?* It fetches the
readiness signal set, classifies readiness on a **green / yellow / orange / red**
tier vs the athlete's baseline, and recommends a concrete action with evidence.

It does NOT design workouts or build training plans (that is
`daniels-running-planner`), does NOT analyze a finished run (debrief), and does
NOT handle connection or profile questions.

## Must Read First

- `/home/node/.openclaw/workspace/knowledge/garmin/resilience.md` — react to each
  `error_kind`; the **"unavailable is not normal"** rule (critical here:
  **on this account HRV and sleep are usually NULL**).
- `/home/node/.openclaw/workspace/knowledge/garmin/explanation.md` — answer shape
  (short answer first), and label every statement **observation → inference →
  recommendation**. Coach, not doctor. No false precision.
- `/home/node/.openclaw/workspace/knowledge/garmin/data-model.md` — the `gcoach`
  envelope, the §7.4 Daily Snapshot schema, and read-before-overwrite.

## When to use

- "How should I train today?" / "What should today's workout be?" (readiness lens)
- "Should I change today's workout?" / "I slept badly — should I still do my
  intervals?" (readiness + adaptation of TODAY's scheduled session)
- "Am I recovered enough to do intervals / my hard workout?"
- "What's my training readiness / recovery this morning?"
- "Is today a good day to push?" / "Should I rest today?"

## NOT this skill

- "Build me an 8-week 10k plan / marathon block / design a workout" →
  **daniels-running-planner** / **garmin-plan-designer** (they DESIGN; we ASSESS
  today's readiness and adapt only TODAY's already-scheduled session).
- "Review my week / how did this week go vs plan / plan my next week" →
  **garmin-weekly-review** (whole-week planned-vs-completed + next-week). We own
  only TODAY.
- "How was my last run?" / analyze a completed activity → garmin-debrief.
- "Am I overtraining over the last month?" (multi-week load trend) → garmin-load.
- "Is my Garmin connected / log me in" → **garmin-session**.
- "What units / timezone / profile am I on" → **garmin-profile**.

## Routing Pseudocode

```text
if (user asks whether/how to train TODAY, or about today's readiness/recovery)
    -> run `gcoach readiness today --save`   (one call: all signals + baseline)
    -> if they ask about ONE signal only, also/instead `gcoach metric <signal> --date today`
    -> CHECK availability map; CLASSIFY tier; RECOMMEND; label confidence + missing data
    -> ADAPTATION (S15): if there IS a workout scheduled for TODAY
         (gcoach workout schedule list --start <today> --end <today>):
         map tier -> keep / reduce / shorten / move / replace / cancel-rest
         (preserve key workouts by MOVING; never double-up a missed session;
          red/illness -> rest + conservative ramp; lower-load alternatives;
          short subjective check-in when objective data conflicts)
       -> present as a DRAFT proposal. NEVER auto-write the real today.
       -> if it needs a Garmin calendar change -> hand to garmin-workout-builder
          (its gated preview -> explicit approval -> confirm flow). Ask, never apply.
else if (user wants a workout/plan DESIGNED)        -> daniels-running-planner / garmin-plan-designer
else if (whole-week review / plan next week)        -> garmin-weekly-review
else if (user wants a COMPLETED workout analyzed)   -> garmin-debrief
else if (multi-week load / overtraining trend)      -> garmin-load
else if (connection/login)                          -> garmin-session
else if (units/timezone/profile)                    -> garmin-profile

after any gcoach call -> parse `ok`; on ok:false follow resilience.md for error_kind
```

## Canonical Params

- `readiness today [--date today|yesterday|YYYY-MM-DD] [--save]` — default date
  is `today`, resolved in the athlete timezone (Asia/Aqtobe). `--save` writes the
  readiness section of `memory/garmin/snapshots/<date>.json`.
- `metric <hrv|sleep|rhr|body-battery|stress|spo2|respiration|training-status|training-readiness|morning-readiness> --date <...>`
  — single-signal accessor for targeted follow-ups.

## Representative Calls

```bash
# The daily-loop call: all readiness signals + availability + baseline + suggested_tier
gcoach readiness today --save

# Yesterday (e.g. running it after the overnight sync, before today fully populates)
gcoach readiness today --date yesterday

# Targeted single-signal follow-ups
gcoach metric training-readiness --date today
gcoach metric rhr --date today
gcoach metric body-battery --date today
gcoach metric stress --date today
```

`readiness today` returns `data.signals` (normalized scalars: training readiness
`score`/`level`, `rhr.resting_hr_bpm`, `body_battery.current_level`/`charged`/
`drained`, `stress.avg_stress`, `spo2`, `respiration`, `training_status`),
`data.baseline` (RHR vs Garmin 7-day mean; Body Battery & stress trailing-window
means + deltas), `data.availability` (per-signal available/unavailable), and
`data.suggested_tier` (an **advisory** deterministic hint — see below).

## The tiered rules (S08) — YOU apply these, not the CLI

Classify against the athlete's baseline using the signals that ARE available.
The CLI gives you values + deltas; you assign the tier and justify it.

- **GREEN — proceed.** Key signals inside normal ranges AND data quality is good:
  training readiness moderate/high, RHR at/near baseline, Body Battery adequate,
  stress normal, training status not "overreaching". Recommend: proceed with the
  planned session.
- **YELLOW — one important signal is off.** e.g. short sleep, low Body Battery,
  elevated stress, or lower-than-normal HRV (when available). Recommend: reduce
  intensity, shorten, or swap a hard session for easy — keep moving, ease off.
- **ORANGE — multiple correlated signals off.** e.g. HRV below baseline + RHR
  above baseline, OR poor sleep + high stress, OR low readiness + low Body Battery
  + elevated RHR. Recommend: recovery day or easy-only; move the key workout later.
- **RED — illness / overreaching pattern.** Very elevated RHR + elevated
  respiration or **low SpO2**, repeated overreaching training status, a sudden
  HRV collapse, or user-reported symptoms (fever, sore throat, unusual fatigue).
  Recommend: rest; see medical guardrails below.
- **DATA-QUALITY (confidence modifier, NOT a health alarm).** Missing sleep/HRV,
  impossible values, device-not-worn, or stale sync → this LOWERS your CONFIDENCE
  in the classification. It does not by itself push the tier toward red.

### Advisory `suggested_tier`

The envelope includes `suggested_tier` — a transparent deterministic hint over
the PRESENT signals. Treat it as a convenience flag only. **You are the
authority:** apply the full rules above, show your own evidence, and you may
disagree with the hint (say why). Never present the hint as the final verdict
without your own reasoning.

## Recommendation set

Pick exactly one and state it plainly:
**proceed** · **reduce intensity** · **swap session** (e.g. hard → easy) ·
**recovery day** · **user check-in needed** (when objective data is conflicting
or key inputs are missing — ask about sleep, soreness, illness, stress).

## Subjective Check-In (S28) — ask brief, persist, fold in

The objective signals here are often thin: **on this account HRV and sleep are
usually NULL**, and even when present they can CONFLICT (e.g. good Body Battery
but the athlete feels wrecked). When objective data is **missing or conflicting**,
ask a **brief subjective check-in** (2-4 short questions), persist it, and combine
it with your readiness classification.

### When to ask

Ask only when it changes the call:

- a key objective input is **unavailable** (HRV/sleep null — the norm here), OR
- the present signals **conflict** (e.g. low readiness score but normal RHR +
  good Body Battery), OR
- you are about to **reduce / move / cancel** today's session and want to confirm.

If the objective picture is clear and consistent (clean green or clean red),
don't pester — just classify.

### What to ask (keep it to 2-4)

Pick the few that matter for today: subjective sleep quality, overall soreness,
RPE of yesterday's session, mood/motivation, time available, workout preference,
and lifestyle factors (travel, alcohol, illness symptoms, heat).

**Guardrail — keep it brief; sensitive only when relevant + opted in.** Do NOT
ask about **pain location/severity** unless the athlete raised pain or you are
adapting around an injury. Do NOT ask about **menstrual symptoms** unless the
athlete has explicitly opted in / brought it up. Store these sensitive fields
ONLY when the athlete actually provides them.

### Persist it (memory only — no Garmin)

Store the structured answers with `gcoach checkin` (writes
`memory/garmin/checkins/<date>.json`; only the fields provided are stored):

```bash
# Example: bad sleep + sore legs, no objective HRV/sleep
gcoach checkin add --sleep-subjective 3 --soreness 6 --illness   # illness flag if reported
gcoach checkin show            # read today's check-in back
gcoach checkin history --days 7
```

Available fields (all optional): `--soreness 0-10`, `--pain-location`,
`--pain-severity 0-10` (sensitive), `--rpe 1-10`, `--mood 1-10`,
`--motivation 1-10`, `--sleep-subjective 1-10`, `--travel`, `--alcohol`,
`--illness`, `--heat`, `--time-available-min N`, `--workout-preference`,
`--menstrual-symptoms` (sensitive, opt-in only), `--notes`.

### Fold it into readiness

Combine the subjective answers WITH the objective classification:

- reported **illness symptoms** (fever, sore throat) → treat as a **red** input,
  rest + conservative ramp + medical guardrails — regardless of green objective.
- poor subjective sleep / high soreness / low motivation **corroborating** a
  yellow/orange → strengthens the ease-off; nudge toward reduce/shorten/swap.
- good subjective state **conflicting** a low-but-incomplete objective read (HRV/
  sleep missing) → you may hold the planned session but keep confidence modest and
  say which inputs you lacked.

Always cite both: "training readiness unavailable (HRV+sleep null); you reported
sleep 3/10 and sore legs → easy day."

## Morning note / alerts (S29, cross-cutting)

Alerts are **on-demand, cross-cutting** (no autonomous delivery, no cron). For the
morning note you MAY run `gcoach alerts evaluate` (memory only — it reads the
latest saved snapshot you just wrote with `--save`, no Garmin call) and surface
the `morning-plan` and `data-quality` alerts. See
`knowledge/garmin/alerts.md`. urgent-health alerts belong to garmin-health-monitor.

## S15 — TODAY's-workout ADAPTATION (draft, write-after-approval)

After you classify readiness, **if there is a workout scheduled for today**, you
also decide what to DO with it. This is the S15 adaptation extension folded into
this skill. It produces a **DRAFT proposal** — it NEVER writes to the calendar by
itself; any Garmin schedule change routes through `garmin-workout-builder`'s
gated preview → explicit-approval flow.

### Is there a workout today?

Look up today's scheduled session (read-only):

```bash
# today resolved in the athlete tz; use the same date for --start and --end
gcoach workout schedule list --start <today> --end <today>
```

If there is nothing scheduled, there is nothing to adapt — give the readiness
verdict (and optionally suggest a session matching the tier). If there IS a
scheduled workout, map the readiness tier to an adaptation decision below.

### The adaptation decision set (pick one, justify it)

- **keep** — green readiness (or yellow but the session is already easy):
  proceed with the planned workout as scheduled.
- **reduce intensity** — yellow and the session is quality (intervals/threshold):
  downgrade the quality to easy aerobic, OR cut the hard portion. Keep the day.
- **shorten** — yellow with low Body Battery / short sleep: keep the type but cut
  duration/volume.
- **move** — orange, OR a yellow day landing on a KEY workout that you want to
  protect: MOVE the key session later in the week where there is room, swap an
  easy day into today. **Preserve key workouts by MOVING, not deleting.**
- **replace** — offer a **lower-load alternative**: easy run, walk, rest,
  mobility, short bike, technique swim. Use when the planned session is too much
  but the athlete still wants to move.
- **cancel / insert rest** — red readiness or suspected illness: insert REST
  today and **ramp back conservatively** — do NOT jump straight back to the
  missed peak session afterwards.

### Hard adaptation rules (from S15)

- **Preserve the goal trajectory** where possible; protect the KEY workout by
  moving it, not dropping it.
- **Never "make up" a missed session by doubling** the next day. Instead drop the
  lowest-value session, redistribute load gently, or protect only the key workout.
- **Red / illness → REST + conservative ramp**, never hard intervals into a red
  day (see medical guardrails). A lighter option only if the user explicitly
  overrides AND the risk is clearly non-medical.
- **Conflicting objective data → ask a short subjective check-in** (sleep,
  soreness, illness symptoms, life stress, motivation) BEFORE committing to a
  reduce/move/cancel — one or two questions, then decide.
- Progression increases (fitness ahead of plan) stay **within conservative
  limits** and only after consent — they are not part of the daily downgrade path.

### How the adaptation is delivered — DRAFT, never an auto-write

1. Present the adaptation as a **proposal**: the readiness evidence → the
   decision (keep/reduce/shorten/move/replace/cancel) → the concrete change
   (e.g. "swap today's 5×1km threshold for a 40-min easy Z2 run", or "move the
   threshold to Thursday, easy run today").
2. If the proposal is just "keep" or a change the athlete makes on their watch
   themselves, you are DONE — no Garmin write needed.
3. If the proposal requires changing the **Garmin calendar** (un-scheduling,
   re-scheduling, or scheduling a replacement session), HAND OFF to
   `garmin-workout-builder`, which runs the gated preview → QUOTE → explicit
   approval → `--confirm` (+ echo for the destructive unschedule) flow. You
   describe the intended change; the builder owns the write loop.

**CRITICAL guardrail — never auto-write the real "today".** For a REAL today this
skill stays a DRAFT: it proposes the change and ASKS for approval. It does NOT
call any `--confirm` and it does NOT auto-apply anything to the real calendar.
One readiness reply is never standing approval to mutate the schedule. When the
user explicitly approves a specific change, the actual write goes through
`garmin-workout-builder`'s gated preview→confirm flow on the REAL date — one
action at a time, quoting the exact change first.

## Missing-data handling (CRITICAL for this account)

**HRV and sleep are usually NULL here.** When they are unavailable you MUST:
1. Say so explicitly ("Your device did not record HRV or sleep for that night").
2. **Do NOT treat missing as normal/good** and do NOT substitute 0.
3. **Lower your stated confidence** and name the inputs you lacked.
4. **Fall back** to the signals that ARE present: training readiness score,
   resting HR (vs the 7-day baseline), Body Battery, all-day stress, respiration,
   SpO2, and training status (§2.3). Give the best honest answer from those.

## Medical guardrails (coach, not doctor — §11)

- No diagnosis from HRV, SpO2, respiration, RHR, or sleep. State observations
  neutrally; do not infer disease.
- If **SpO2 is low, respiration is abnormal, or RHR is markedly elevated** (alone
  or together), advise **rest and consulting a medical professional** rather than
  training — especially if persistent or with symptoms.
- After a **red** classification, do **not** prescribe intense training. Only if
  the user explicitly overrides AND the risk is clearly non-medical may you offer
  a cautious lighter option — never hard intervals into a red day.
- No medication advice; no return-to-play clearance after injury/illness.

## Workflow Checklist

1. Resolve **today** in the athlete timezone (the CLI does this; default date is
   today). Run `gcoach readiness today --save`.
2. Parse `ok`. On `ok:false`: `auth` → hand to garmin-session; `rate_limit` →
   STOP, report `retry_after`; otherwise follow resilience.md. Never retry a
   429/401 yourself.
3. **Check the availability map.** Note which signals are available vs
   unavailable (expect HRV + sleep unavailable here).
4. **Classify** the tier (green/yellow/orange/red) using the rules above against
   the `baseline` deltas and `signals`. Use `suggested_tier` only as a hint.
5. **Recommend** one action from the recommendation set.
5a. **Adapt TODAY's workout (S15)** if one is scheduled: `gcoach workout schedule
   list --start <today> --end <today>`; map the tier to keep / reduce / shorten /
   move / replace / cancel-rest per the S15 rules; present it as a DRAFT proposal.
   If it needs a Garmin calendar change, hand to `garmin-workout-builder` for the
   gated approval flow — **never auto-confirm the real today**.
6. **Explain** as observation → inference → recommendation, citing REAL values
   (e.g. "training readiness 61/MODERATE; resting HR 60 bpm, ~baseline; Body
   Battery 38; avg stress 31") and the fetched_at date.
7. **Label confidence** and explicitly name missing inputs (HRV, sleep).
8. The `--save` already stored the inputs + `suggested_tier` + confidence in the
   Daily Snapshot. You add the human-facing **classification** in your reply.

## Guardrails

- Coach, not doctor (see medical guardrails). No false precision; consumer
  metrics are noisy — round sensibly.
- Never silently treat an unavailable signal as normal; always disclose it and
  lower confidence.
- **Adaptation is DRAFT-only. NEVER auto-write the real "today".** Propose the
  schedule change and ASK; do not call any `--confirm`. Garmin calendar changes
  go through `garmin-workout-builder`'s gated preview → explicit approval flow,
  one action at a time. A readiness reply is never standing approval to mutate
  the schedule. The actual write (on explicit approval) targets the REAL date.
- Never print tokens or full PII. Use the masked identity only.
- Don't design plans/workouts, review the whole week, or debrief completed runs
  here — hand off. We adapt only TODAY's already-scheduled session.
