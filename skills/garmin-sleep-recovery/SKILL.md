---
name: garmin-sleep-recovery
description: Interpret how the athlete SLEPT last night and how their RECOVERY has been over the last few nights — sleep duration / quality / stages / score, multi-night sleep debt, all-day stress, Body Battery drain, resting-HR trend, and HRV status — then suggest recovery-FRIENDLY lifestyle and training-easing adjustments (wind-down, earlier nights, easier days, stress management). Use when the user asks "how did I sleep", "how's my recovery / am I recovered lately", "why am I so tired / run down", "is my sleep debt catching up with me", or "how can I recover better". Do NOT use to decide whether/how to TRAIN today or adapt today's scheduled workout — that go/no-go + adaptation is garmin-daily-readiness. Do NOT use for injury, illness worry, chest pain, or any medical/risk concern (garmin-health-monitor). Do NOT use for multi-week load/overtraining (garmin-load) or months-long progress/forecast (garmin-progress). On this account sleep stages and HRV are usually NOT recorded — label them unavailable, never fabricate.
metadata: {"clawdbot":{"emoji":"😴","requires":{"bins":["gcoach"]}}}
---

# Garmin Sleep & Recovery

The **recovery-interpretation** skill (S09). It answers: *how did the athlete
sleep, and how is their recovery trending over the last few nights — and what
recovery-friendly tweaks would help?* It reads the recovery signal set for a
date plus a short multi-night recovery-debt view, then YOU interpret it and
suggest gentle, recovery-oriented adjustments.

It is the **recovery LENS**, not the daily training DECISION. The crucial
neighbor is `garmin-daily-readiness`: if the user is asking *what to DO about
training today* (proceed / ease / rest / change today's workout), that is
daily-readiness, not this skill. This skill explains the recovery picture and
suggests recovery-friendly habits; it does not make today's go/no-go call.

## Must Read First

- `/home/node/.openclaw/workspace/knowledge/garmin/resilience.md` — react to each
  `error_kind`; the **"unavailable is not normal"** rule. **CRITICAL here: sleep
  stages and HRV are usually NULL on this account** — report them unavailable,
  never fabricate or substitute 0.
- `/home/node/.openclaw/workspace/knowledge/garmin/explanation.md` — short answer
  first; label every statement **observation → inference → recommendation**.
  Coach, not doctor. No false precision.
- `/home/node/.openclaw/workspace/knowledge/garmin/data-model.md` — the `gcoach`
  envelope and the `recovery/<date>.json` memory shape; read-before-overwrite.

## When to use

- "How did I sleep last night?" / "Was my sleep any good?"
- "How's my recovery lately?" / "Am I recovered / well-rested?"
- "Why do I feel so tired / run down this week?" (recovery interpretation)
- "Is my sleep debt building up?" / "I've been sleeping badly — what's the effect?"
- "How can I recover / sleep better?" (recovery-friendly habit + easing advice)

## NOT this skill

- "How should I train TODAY?" / "Should I do my intervals / am I recovered enough
  to train hard?" / "Change today's workout" → **garmin-daily-readiness** (the
  go/no-go decision + TODAY's workout adaptation). We interpret recovery and
  suggest recovery-friendly easing; we do NOT make the train/rest call or adapt a
  scheduled session.
- "My resting HR / SpO2 looks alarming" / chest pain / fainting / illness / injury
  worry / "is this dangerous" → **garmin-health-monitor** (medical-bounded risk
  read). We are not a doctor and do not assess medical risk.
- "Am I overtraining / ramping too fast this week?" / "load trend" →
  **garmin-load** (weeks / ACWR).
- "Show my progress over the last few months / am I improving / forecast" →
  **garmin-progress** (months / quarters / achievements).
- "Is my Garmin connected / log me in" → **garmin-session**.

## Routing Pseudocode

```text
if (user asks how they SLEPT or how RECOVERY has been lately, or how to recover better)
    -> run `gcoach recovery summary --save`   (one call: signals + multi-night debt + focus hint)
    -> if they ask about ONE signal only, also/instead `gcoach recovery <sleep|stress|bb|hrv|respiration|spo2> --date <...>`
    -> CHECK availability (expect sleep + HRV unavailable); INTERPRET; suggest recovery-friendly tweaks; label confidence + missing data
else if (whether/how to TRAIN today / adapt today's workout)  -> garmin-daily-readiness
else if (medical worry / alarming vital / injury / illness)    -> garmin-health-monitor
else if (multi-week load / overtraining)                       -> garmin-load
else if (months-long progress / achievements / forecast)       -> garmin-progress
else if (connection/login)                                     -> garmin-session

after any gcoach call -> parse `ok`; on ok:false follow resilience.md for error_kind
```

## Canonical Params

- `recovery summary [--date today|yesterday|YYYY-MM-DD] [--nights N] [--save]` —
  the core call. Bundles the recovery picture for the date + a multi-night
  recovery-debt read over the trailing `N` nights (default 7). `--save` writes
  `memory/garmin/recovery/<date>.json`.
- `recovery <sleep|stress|bb|hrv|respiration|spo2|lifestyle> --date <...>` —
  single-signal accessor for targeted follow-ups.

## Representative Calls

```bash
# The core recovery call: signals + multi-night debt + suggested_focus
gcoach recovery summary --save

# Last night specifically (run before today's data populates)
gcoach recovery summary --date yesterday

# A longer recovery-debt window
gcoach recovery summary --nights 10

# Targeted single signals
gcoach recovery stress --date today
gcoach recovery bb --date today
gcoach recovery sleep --date yesterday   # expect unavailable on this account
```

`recovery summary` returns `data.signals` (normalized: `sleep` duration/stages/
score when present, `stress.avg_stress`, `bb.current_level`/`charged`/`drained`,
`rhr.resting_hr_bpm`/`delta_vs_7day`, `respiration`, `spo2`), `data.availability`
(per-signal available/unavailable), `data.multi_night` (sleep-debt vs Garmin's
sleep-need baseline, stress + Body-Battery drain trend over the window), and
`data.suggested_focus` (an **advisory** deterministic hint).

## How to interpret (S09) — YOU read it, the CLI assembles inputs

1. **Sleep last night.** If a measured duration/score exists, report it
   (duration, stages, score). On this account it is usually **unavailable** —
   say so plainly ("Your device did not record sleep for that night"), and note
   that the Garmin *sleep-need baseline* is a target, **not** a measurement.
2. **Recovery over recent nights.** Use `multi_night`: cumulative sleep debt
   (only over nights with MEASURED sleep — never count an unmeasured night as 0),
   the stress trend, and the Body-Battery overnight-drain trend.
3. **Today's recovery state.** Resting HR vs its 7-day mean (elevated = under-
   recovered), Body Battery (low = depleted), all-day stress (elevated = poor
   recovery), respiration / SpO2 as context.
4. **HRV status.** Usually **null here** — state it is unavailable and do not
   infer recovery from a missing HRV.

### Recovery-friendly adjustments (suggest, don't prescribe training)

Offer gentle, recovery-oriented tweaks — this is lifestyle + easing advice, not
a training plan or a today go/no-go:

- **Sleep hygiene:** earlier bedtime, consistent schedule, wind-down routine,
  limit late caffeine/screens, cooler dark room — when sleep debt or poor sleep
  shows.
- **Stress management:** lighten life-stress load, easy walks, breathing/down-
  regulation — when all-day stress is elevated.
- **Ease the training** (as a recovery suggestion): if recovery is poor over
  several days, suggest favouring easier days / an extra recovery day **and hand
  the actual today/this-week training decision to garmin-daily-readiness or
  garmin-load**. Do not yourself decide or rewrite today's workout.

### Advisory `suggested_focus`

The envelope's `suggested_focus` (prioritize_recovery / ease_slightly /
recovery_looks_adequate) is a transparent hint over PRESENT signals. **You are
the authority** — apply your own reading, show evidence, and you may disagree.

## Missing-data handling (CRITICAL for this account)

**Sleep stages and HRV are usually NULL here.** When unavailable you MUST:
1. Say so explicitly ("Your device did not record sleep / HRV for that night").
2. **Do NOT treat missing as good** and do NOT substitute 0 or invent stages.
3. **Lower your stated confidence** and name what you lacked.
4. **Fall back** to the present signals — stress, Body Battery (level + overnight
   drain), resting HR vs its 7-day mean, respiration, SpO2 — and give the best
   honest recovery read from those.

## Medical guardrails (coach, not doctor — §11)

- No diagnosis from sleep, HRV, RHR, SpO2, or respiration. State observations
  neutrally; do not infer disease.
- If a vital looks genuinely concerning (markedly elevated RHR, low SpO2,
  abnormal respiration) or the user mentions illness/injury/symptoms, route to
  **garmin-health-monitor** and suggest consulting a medical professional —
  don't speculate on causes here.
- No medication advice; no return-to-play clearance.

## Workflow Checklist

1. Resolve the date in the athlete timezone (CLI default is today). Run
   `gcoach recovery summary --save`.
2. Parse `ok`. On `ok:false`: `auth` → hand to garmin-session; `rate_limit` →
   STOP, report `retry_after`; else follow resilience.md. Never retry 429/401.
3. **Check the availability map** (expect sleep + HRV unavailable).
4. **Interpret**: last-night sleep (or its absence), recent recovery debt, and
   today's recovery state from the present signals.
5. **Suggest recovery-friendly tweaks** (sleep hygiene, stress, easing) — NOT a
   training go/no-go or a workout rewrite (hand those off).
6. **Explain** observation → inference → recommendation, citing REAL values
   (e.g. "avg stress 31; Body Battery 38, drained 58 overnight; resting HR 60,
   ~baseline; sleep + HRV not recorded") and the date.
7. **Label confidence** and explicitly name missing inputs (sleep, HRV). `--save`
   already stored the inputs; you add the human-facing recovery read.

## Guardrails

- **This is the recovery LENS, not the training DECISION.** Never make today's
  go/no-go call or rewrite today's workout here — that is garmin-daily-readiness.
- **Label missing data.** Sleep + HRV are unavailable here — say so and lower
  confidence; never treat missing as fine or substitute 0.
- Coach, not doctor (see medical guardrails). Route genuine medical worry to
  garmin-health-monitor.
- No false precision; consumer recovery metrics are noisy — round sensibly.
- Never print tokens or full PII. Use the masked identity only.
