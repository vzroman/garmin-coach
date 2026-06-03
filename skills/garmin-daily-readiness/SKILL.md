---
name: garmin-daily-readiness
description: Assess whether the athlete should train TODAY based on overnight and morning recovery-readiness data (training readiness, sleep, HRV, resting HR, Body Battery, stress, respiration, SpO2, training status) and recommend proceed / reduce intensity / swap session / recovery day / check-in. Use when the user asks "how should I train today", "am I recovered", "should I do my hard workout / intervals", "what's my readiness/recovery this morning", or "is today a good day to train hard". Do NOT use to DESIGN a workout or build a multi-week training plan/program (that is daniels-running-planner), to analyze a COMPLETED workout (debrief), to check login/connection (garmin-session), or to report units/timezone/profile (garmin-profile).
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
- "Am I recovered enough to do intervals / my hard workout?"
- "What's my training readiness / recovery this morning?"
- "Is today a good day to push?" / "Should I rest today?"

## NOT this skill

- "Build me an 8-week 10k plan / marathon block / design a workout" →
  **daniels-running-planner** (it DESIGNS; we ASSESS today's readiness).
- "How was my last run?" / analyze a completed activity → debrief skill.
- "Am I overtraining over the last month?" (multi-week load trend) → load skill.
- "Is my Garmin connected / log me in" → **garmin-session**.
- "What units / timezone / profile am I on" → **garmin-profile**.

## Routing Pseudocode

```text
if (user asks whether/how to train TODAY, or about today's readiness/recovery)
    -> run `gcoach readiness today --save`   (one call: all signals + baseline)
    -> if they ask about ONE signal only, also/instead `gcoach metric <signal> --date today`
    -> CHECK availability map; CLASSIFY tier; RECOMMEND; label confidence + missing data
else if (user wants a workout/plan DESIGNED)        -> daniels-running-planner
else if (user wants a COMPLETED workout analyzed)   -> debrief skill
else if (multi-week load / overtraining trend)      -> load skill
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
- Never print tokens or full PII. Use the masked identity only.
- Don't design plans/workouts or debrief completed runs here — hand off.
