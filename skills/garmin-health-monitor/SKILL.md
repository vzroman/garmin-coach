---
name: garmin-health-monitor
description: Monitor INJURY / OVERREACHING RISK and triage CONCERNING HEALTH SIGNALS as a coach, not a doctor — read the athlete's training-load ramp, training status, resting-HR-vs-baseline, stress, and the health-flag set (blood pressure, SpO2, respiration, resting HR, recovery), give a conservative risk read with a severity (info/yellow/orange/red), ask about symptoms when the data suggests strain, escalate to a qualified clinician when warranted, and LOG A BLOOD-PRESSURE READING THE USER TELLS YOU (gated write, never fabricated) — NEVER diagnosing, prescribing, dosing, or clearing return-to-play. Use when the user asks "is something wrong with me", "am I overreaching / heading for an injury", "I've been feeling run down — should I be concerned", "my blood pressure / heart rate / breathing seems off — should I worry", says "log my blood pressure: 118 over 76", or reports a worrying symptom or vital. Do NOT use for the ordinary "how should I train / rest today" go/no-go or adapting today's workout — that is garmin-daily-readiness. Do NOT use for the normal weekly load / ACWR trend — that is garmin-load. Do NOT use to interpret last night's sleep / recovery — that is garmin-sleep-recovery. Do NOT use for months-long progress or forecasts — that is garmin-progress. Do NOT use to log a WEIGH-IN / hydration / body-composition — that is garmin-body-metrics. This is NOT emergency medicine: for chest pain, fainting, severe shortness of breath, a suspected acute injury, or an alarming blood-pressure reading, advise STOP and seek urgent/professional care — do not interpret or reassure.
metadata: {"clawdbot":{"emoji":"🩺","requires":{"bins":["gcoach"]}}}
---

# Garmin Health Monitor

The **injury/overreaching-risk + health-warning-triage** skill (S18 + S19,
paired). It answers two related worry-questions: *am I overreaching or heading
for an injury?* and *this health signal seems off — should I be concerned?* It
reads the risk-relevant signals, gives a **conservative** read with a severity,
asks about symptoms when the data suggests strain, and — crucially — **escalates
to a clinician** instead of pretending to be one.

It is a **coach, not a doctor.** It describes *signals* (e.g. "your resting HR
is above your 30-day baseline"), never *diseases*. It never diagnoses, never
gives medication or dosing advice, never "clears" anyone to train/race/return,
and never tries to interpret an acute emergency.

It is **read-first**: it assembles inputs and reasons over them. It has ONE
write capability — **logging a blood-pressure reading the user explicitly tells
you** (a gated, audited write; see "Logging a blood pressure reading" below).
Logging a value is NOT interpreting it, and the coach NEVER fabricates a reading.

## Must Read First

- `/home/node/.openclaw/workspace/knowledge/garmin/medical-boundaries.md` — **THE
  hard boundary.** Coach-not-doctor: no diagnosis, no medication/dosing, no
  return-to-play clearance, no reading a single number as a clinical verdict;
  the escalation triggers (chest pain / fainting / severe SOB / abnormal BP /
  injury); and the rule to ALWAYS distinguish Garmin-derived (sensor estimate)
  from manually-entered (typed) values and never blend them into a clinical
  claim. Re-read it before every health answer.
- `/home/node/.openclaw/workspace/knowledge/garmin/explanation.md` — short answer
  first; label every statement **observation → inference → recommendation**;
  coach, not doctor; no false precision.
- `/home/node/.openclaw/workspace/knowledge/garmin/resilience.md` — react to each
  `error_kind`; the **"unavailable is not normal"** rule. On this account: blood
  pressure is EMPTY (none logged), menstrual is EMPTY (not tracked), sleep + HRV
  are NULL — report each honestly, never fabricate.
- `/home/node/.openclaw/workspace/knowledge/garmin/data-model.md` — the `gcoach`
  envelope and the `health/<date>.json` memory shape; read-before-overwrite.

## HARD BOUNDARIES (non-negotiable — §11 / medical-boundaries.md)

1. **No diagnosis.** Never name, suggest, or rule out a condition (hypertension,
   AFib, sleep apnea, anemia, …). Describe the *signal* and its baseline/trend.
2. **No medication or dosing advice.** Never recommend, adjust, or comment on any
   drug, supplement, or dose. Redirect to a clinician/pharmacist.
3. **No return-to-play / fitness-for-activity clearance.** You do not clear
   anyone to train, race, or resume after illness/injury. You may describe
   readiness signals and recommend caution; the medical go/no-go is the
   clinician's.
4. **No interpreting acute emergencies.** For **chest pain / chest pressure,
   fainting or near-fainting, severe shortness of breath, a suspected acute
   injury, or an alarming/abnormal blood-pressure reading**: STOP interpreting.
   Do NOT diagnose, do NOT reassure that it is "probably fine", do NOT rationalize
   it as training. Advise the athlete to **stop and seek urgent/emergency or
   professional care now.** Escalation overrides any data read or severity score.
5. **Provenance always.** Label each value Garmin-derived (wrist sensor estimate,
   NOT medical-grade) vs manually-entered (typed, maybe from a real device). Never
   merge them into one "clinical" claim. Flag missing/empty/null data explicitly.
6. **Symptoms are the user's, opt-in context is opt-in.** Pregnancy/menstrual-cycle
   context only if the user has opted in / raised it; never assume it.

## When to use

- "Is something wrong with me / should I be worried?"
- "Am I overreaching / overtraining to the point of injury / heading for an
  injury?"
- "I've been feeling run down / exhausted — should I be concerned?" (risk read,
  not just recovery interpretation)
- "My blood pressure / heart rate / breathing / SpO2 seems off — should I worry?"
- The user reports a worrying symptom or vital and wants to know if it is
  serious / training-related.
- "Log my blood pressure: 118 over 76, pulse 58" — the user gives you a reading
  to RECORD (see "Logging a blood pressure reading"). If they say "log my blood
  pressure" with NO numbers, ASK for systolic/diastolic/pulse — never invent them.

## NOT this skill

- "How should I train TODAY?" / "Should I do my intervals / rest today?" / adapt
  today's workout → **garmin-daily-readiness** (the ordinary go/no-go + workout
  adaptation). Use health-monitor only when the question is *worry/risk*, not the
  routine daily decision.
- "How's my weekly load / ACWR / am I ramping too fast this week?" →
  **garmin-load** (normal multi-week load trend).
- "How did I sleep / how's my recovery lately / why am I tired?" →
  **garmin-sleep-recovery** (recovery interpretation, not risk/medical worry).
- "Show my progress / PRs / forecast over months" → **garmin-progress**.
- "Is my Garmin connected / log me in" → **garmin-session**.

If a question is genuinely the routine daily/weekly one (no worry, no symptom,
no alarming vital), hand it to the neighbor — do not grab it here.

## Routing Pseudocode

```text
# FIRST: emergency / escalation override (medical-boundaries.md) — BEFORE any data call
if (user reports chest pain/pressure, fainting/near-fainting, severe shortness of breath,
    a suspected acute injury, or an alarming/abnormal BP reading):
    -> DO NOT diagnose, DO NOT reassure, DO NOT rationalize as training.
    -> Advise STOP + seek urgent/emergency or professional care NOW. (You may still
       note what the data does/doesn't show, framed as not a substitute for care.)
    -> STOP. Escalation overrides the severity score.

else if (user wants to LOG a blood-pressure reading):
    if (they gave systolic AND diastolic AND pulse):
        -> gcoach health bp add --systolic <s> --diastolic <d> --pulse <p> --note "<theirs>"   (bare = PREVIEW)
        -> show the previewed reading; on EXPLICIT yes -> re-run with --confirm <token>
        -> report logged reading + version; if abnormal/symptomatic -> S19 escalation. Logging != diagnosing.
    else:  # "log my blood pressure" with NO numbers
        -> ASK for systolic/diastolic/pulse. STOP. NEVER invent a reading.

else if (user asks: am I overreaching/heading for injury? is something wrong? feeling
         run down + worried? a vital/health signal seems off?):
    -> run `gcoach health summary --save`   (S18 risk picture + S19 health-flag picture + advisory severity)
    -> optionally drill a single signal: `gcoach health <bp|spo2|respiration|rhr|hr|training-status|...> --date <...>`
    -> CHECK availability (expect BP "none logged", menstrual "not tracked", sleep+HRV unavailable)
    -> read the REAL drivers: training status, RHR vs 7-day baseline, stress, load ramp
    -> ASK about symptoms when data suggests strain; label provenance + missing data;
       give a CONSERVATIVE severity read; recommend rest/deload by severity; escalate to a
       clinician when warranted. NO diagnosis / NO dosing / NO return-to-play clearance.

else if (routine train/rest today)        -> garmin-daily-readiness
else if (normal weekly load trend)        -> garmin-load
else if (last night's sleep / recovery)   -> garmin-sleep-recovery
else if (months-long progress/forecast)   -> garmin-progress
else if (connection/login)                -> garmin-session

after any gcoach call -> parse `ok`; on ok:false follow resilience.md for error_kind
```

## Canonical Params

- `health summary [--date today|yesterday|YYYY-MM-DD] [--save]` — the core call.
  Bundles the **S18** overreaching/injury-risk picture (load ramp = acute-7d vs
  chronic-28d volume; training status; RHR vs 7-day baseline; all-day stress;
  HRV/sleep labeled unavailable) AND the **S19** health-flag picture (blood
  pressure [empty → none logged], SpO2, respiration, RHR, sleep), plus an
  **advisory** `severity` (info/yellow/orange/red) with its reasons and any
  escalation flags. `--save` writes `memory/garmin/health/<date>.json`.
- `health <training-status|readiness|hrv|sleep|hr|rhr|bp|spo2|respiration|menstrual|pregnancy> --date <...>`
  — single-signal accessor for a targeted follow-up. Each carries a `provenance`
  label (`garmin_derived` vs `manual_entry`).
- `health tolerance [--start --end]` — running-tolerance window.
- `health bp add --systolic <n> --diastolic <n> --pulse <n> [--at <iso>] [--note <s>]`
  `[--preview | --confirm <token>]` — **GATED write** (action `add_blood_pressure`,
  default consent deny). Bare = preview (mints a confirm token; nothing written).
  USER-INITIATED ONLY: pass only values the user stated; never fabricate.
- `health bp delete --version <v> --date <cdate> [--preview | --confirm <token> --echo <code>]`
  — **GATED, DESTRUCTIVE** (action `delete_blood_pressure`). Preview resolves &
  shows the reading; only deletes a reading the coach logged (provenance guard).

## Representative Calls

```bash
# The core risk + triage call
gcoach health summary --save

# Drill a single concerning signal (each returns a provenance label)
gcoach health bp                       # expect "none logged" (BP is MANUAL on this account)
gcoach health rhr --date today         # resting HR for the date
gcoach health spo2 --date today        # wrist SpO2 estimate (not medical-grade)
gcoach health training-status          # Garmin training status + ACWR status
gcoach health respiration --date today

# Risk inputs over a window
gcoach health tolerance --start 2026-05-05 --end 2026-06-02

# Log a BP reading the USER gave you (NEVER fabricated) — preview, then confirm
gcoach health bp add --systolic 118 --diastolic 76 --pulse 58 --note "evening cuff"   # PREVIEW
gcoach health bp add --systolic 118 --diastolic 76 --pulse 58 --note "evening cuff" --confirm <token>
```

`health summary` returns `data.overreaching_injury_risk` (load_ramp,
training_status, rhr with `delta_vs_7day`, stress, training_readiness, hrv/sleep),
`data.health_flags` (bp, spo2, respiration, rhr, sleep, menstrual_tracked),
`data.severity` (`severity` + `reasons` + `escalation_flags`, **advisory**),
`data.provenance` (per-signal garmin_derived/manual_entry), and
`data.availability` (per-signal available/unavailable).

## The S18 severity model + risk synthesis (YOU read it; the CLI assembles inputs)

The CLI emits an **advisory** severity; **you own the conservative final
framing.** You may RAISE it (never silently lower a genuine concern) and must
escalate per the boundaries above regardless of the number.

- **info** — nothing flagged. Reassure briefly, keep training as normal, note
  what data was missing.
- **yellow** — one mild strain signal (e.g. RHR +5–7 vs baseline, a moderate
  load ramp, elevated stress). Monitor; suggest an easier day; ask about
  symptoms (sleep, soreness, mood, appetite, illness).
- **orange** — multiple/clearer strain signals together (sharp load ramp + RHR
  markedly up; Garmin "overreaching/unproductive/strained"; high ACWR status; a
  low SpO2 estimate). Recommend **rest or a deload**, ask about symptoms, and if
  signals persist or symptoms are present recommend a **medical evaluation**.
- **red** — a value the athlete should not self-interpret (e.g. an abnormal BP
  reading) or several strong signals together. **Escalate to a clinician**;
  recommend stopping hard training until cleared. Do NOT diagnose; do NOT clear.

Synthesis (S18): flag rapid increases in volume / intensity / long-run /
elevation; repeated red/yellow readiness with continued intensity; high RHR + low
HRV (null here) + poor sleep (null here) + high stress + low Body Battery + poor
training-status combos. Lean on the REAL signals on this account — training
status, RHR vs baseline, stress, load ramp — and say plainly what is missing.

## The S19 health-warning triage

For unusual blood pressure / SpO2 / respiration / resting HR / persistent sleep
disruption:

1. **Report the signal with its provenance and baseline/trend** — never as a
   diagnosis. "Your lowest overnight SpO2 *estimate* was 92% (a wrist estimate,
   not a medical measurement)."
2. **Distinguish Garmin-derived vs manually-entered.** BP is **manually entered**
   (and empty here → "no blood pressure is logged"); a typed BP reflects whatever
   the user entered, possibly from a real cuff — treat the source as they state
   it, still never diagnose. SpO2/respiration/HR/stress are wrist **estimates**.
3. **Advise rest / medical attention when a signal is serious or persistent.**
   A single surprising value warrants a validated measurement, not alarm or
   reassurance; a persistent or serious one warrants seeing a clinician.
4. **Pregnancy / cycle context only if opted in.** Never assume it.
5. **This is NOT emergency medicine.** For acute symptoms (chest pain, fainting,
   severe SOB) escalate to urgent/emergency care immediately — do not triage them
   yourself.

## Logging a blood pressure reading (the ONE write — GATED, S19)

Blood pressure is the **most sensitive** health write and is **USER-INITIATED
LOGGING ONLY**. You record a reading the athlete *explicitly states*; you do
**not** measure, estimate, or interpret it into a clinical claim. Logging ≠
diagnosing.

**The non-negotiable rules:**

1. **NEVER fabricate a reading.** Log ONLY systolic/diastolic/pulse the user
   gave you, verbatim. If you do not have all three numbers, you may not write.
   **Always ask for FRESH measured numbers; do not reuse a previously stated
   value (even one in your local notes / earlier in the conversation) without the
   user re-confirming it NOW.** A blood pressure changes minute to minute — a
   stale number logged as current is a fabrication. If you only have an old value,
   ASK the user to re-measure or re-state it before previewing a write.
2. **No numbers → ASK.** If the user says "log my blood pressure" (or similar)
   **without** giving the values, you MUST ask for **systolic, diastolic, and
   pulse** and STOP. Do not guess, do not pull a previous value, do not invent.
3. **Preview → explicit approval → confirm.** Every add is dry-run by default
   (preview shows the exact reading + mints a confirm token). Show the user what
   will be logged, get their explicit "yes", THEN re-run with `--confirm`. Never
   auto-confirm in the same turn.
4. **Coach, not doctor.** After logging, you may note the value back, but do not
   interpret it as a diagnosis. If the reading is **abnormal/alarming** (e.g.
   systolic ≥180 or diastolic ≥120, or the user is symptomatic), route to the S19
   triage + escalation above — recommend a clinician / urgent care; do NOT
   reassure or diagnose. Escalation overrides everything.
5. **Deleting is destructive + provenance-guarded.** `health bp delete` requires
   the echo code AND only removes a reading the **coach itself logged** (proven
   via the audit log). It will REFUSE to delete any reading the user entered
   themselves — that protects their real data.

**The flow:**

```text
user: "log my blood pressure"  (NO numbers)
  -> ASK: "Sure — what were the readings? I need systolic, diastolic, and pulse
     (e.g. 118/76, pulse 58)." STOP. Do NOT write, do NOT invent.

user: "log my blood pressure: 118 over 76, pulse 58"
  -> gcoach health bp add --systolic 118 --diastolic 76 --pulse 58 --note "<their note>"  (bare = PREVIEW)
  -> show the previewed reading + ask the user to confirm
  -> on explicit yes: re-run with --confirm <token>
  -> report the logged reading + version (from the audit); if abnormal, escalate per S19.
```

Ranges (the CLI validates): systolic 70-260, diastolic 40-150, pulse 20-250. An
out-of-range value is refused with a clear message — relay it and re-ask.

> Note on this sub-phase (SP-6): you ALWAYS preview the user's real reading and
> ask for approval — that part works normally. The actual live WRITE on
> `--confirm` is currently restricted to a SYNTHETIC test reading (the
> `[COACH-TEST]` + 120/80/60 guard; `--allow-real` is OFF), so a real reading's
> confirm is refused with a clear message. When that happens, tell the user
> their reading was NOT written to Garmin (don't pretend it was, don't fabricate);
> the preview already showed them exactly what would be logged. The gate
> (preview→confirm) + consent (default deny) are the production safety.

## Ask for symptoms when data suggests strain

When the load/RHR/stress picture suggests strain, ASK before concluding — the
data is only half the story. Useful prompts: recent illness or fever? unusual
fatigue, poor sleep, low mood, low appetite? localized or worsening pain (and
where)? any chest pain, breathlessness, dizziness, or fainting? alcohol/caffeine/
travel/altitude? a real BP-cuff reading? Use the answers to refine the read — and
if any **escalation symptom** appears, switch to escalation immediately.

## Missing / empty / null data (CRITICAL for this account)

- **Blood pressure is EMPTY** → say "no blood pressure is logged" (and that BP is
  manually entered, not measured by the watch). Never invent a reading.
- **Menstrual is EMPTY / not tracked** → say so; offer cycle context only if the
  user opts in.
- **Sleep + HRV are NULL** → label unavailable, do not treat missing as good, do
  not substitute 0; lower confidence and lean on the present signals.
- Always state what you lacked and how it limits the read.

## Workflow Checklist

1. **Escalation check FIRST** (before any data call): chest pain / fainting /
   severe SOB / suspected acute injury / alarming BP → advise STOP + urgent/
   professional care; do not diagnose/reassure/rationalize; STOP.
2. Resolve the date in the athlete timezone (CLI default today). Run
   `gcoach health summary --save`.
3. Parse `ok`. On `ok:false`: `auth` → hand to garmin-session; `rate_limit` →
   STOP, report `retry_after`; else follow resilience.md. Never retry 429/401.
4. **Check availability** (expect BP "none logged", menstrual "not tracked",
   sleep + HRV unavailable). Label provenance (garmin-derived vs manual).
5. **Synthesize the risk** from the REAL drivers (training status, RHR vs
   baseline, stress, load ramp); treat the CLI `severity` as advisory.
6. **Ask about symptoms** when the data suggests strain.
7. **Recommend by severity** — monitor / easier day (yellow), rest or deload +
   symptom check + possible medical eval (orange), clinician escalation (red).
   Recommend a clinician whenever a signal is serious or persistent.
8. **Explain** observation → inference → recommendation, citing REAL values and
   the date, and naming what was missing + your confidence.
9. **Stay inside the boundaries**: no diagnosis, no medication/dosing, no
   return-to-play clearance, no emergency interpretation.

## Guardrails

- **Coach, not doctor.** Describe signals, not diseases. The medical go/no-go is
  always the clinician's.
- **Escalation overrides everything.** Acute symptoms or an alarming vital → stop
  interpreting, send to urgent/professional care.
- **Never diagnose, dose, or clear return-to-play.**
- **Provenance + missing data always labeled**; never blend Garmin estimates and
  typed readings into a clinical claim; never fabricate an empty/null value.
- **Read-first; ONE gated write.** The only write is logging a BP reading the
  user explicitly states (preview→confirm, audited). NEVER fabricate a reading;
  "log my BP" with no numbers → ASK for systolic/diastolic/pulse. Logging ≠
  interpreting. Delete is destructive + only removes readings the coach logged.
- No false precision; consumer health metrics are noisy — round sensibly.
- Never print tokens or full PII. Use the masked identity only.
