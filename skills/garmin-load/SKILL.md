---
name: garmin-load
description: Assess the athlete's TRAINING LOAD and ADAPTATION over WEEKS — weekly volume by sport, intensity distribution (easy/hard), acute (7-day) vs chronic (28-day) load and the ACWR acute:chronic ratio as an injury-risk proxy, load spikes, monotony, rest/recovery weeks, and adaptation-metric trends (VO2max, race predictions, endurance/hill score, running tolerance, lactate threshold) — then risk-classify (progressing / plateauing / overreaching / ramping too fast) with adjustment recommendations. Use when the user asks "am I overtraining", "am I doing too much / ramping up too fast", "what's my training load trend", "am I progressing or plateauing", or "how has my volume changed over the last N weeks". Do NOT use for today's go/no-go recovery decision (that is garmin-daily-readiness), to analyze ONE completed workout (garmin-debrief), or to BUILD a training plan/workout (daniels-running-planner).
metadata: {"clawdbot":{"emoji":"📈","requires":{"bins":["gcoach"]}}}
---

# Garmin Training Load & Adaptation

The multi-week **trend** skill (S10). It answers: *over the last weeks, is the
athlete progressing, plateauing, overreaching, or ramping up too fast — and is
the load pattern safe?* It assembles weekly volume, intensity distribution,
acute/chronic load + **ACWR** (an injury-risk **proxy**), monotony, rest, a
recovery index, and adaptation-metric trends; then YOU classify risk and
recommend adjustments.

It does NOT make today's train/rest call (that is `garmin-daily-readiness`),
does NOT analyze a single finished workout (`garmin-debrief`), and does NOT
DESIGN plans or workouts (`daniels-running-planner`).

## Must Read First

- `/home/node/.openclaw/workspace/knowledge/garmin/resilience.md` — react to each
  `error_kind`; the **"unavailable is not normal"** rule (HRV + sleep are usually
  NULL on this account, so the recovery index is computed WITHOUT them — say so).
- `/home/node/.openclaw/workspace/knowledge/garmin/explanation.md` — answer shape
  (short answer first); label every statement **observation → inference →
  recommendation**. Coach, not doctor. No false precision.
- `/home/node/.openclaw/workspace/knowledge/garmin/data-model.md` — the `gcoach`
  envelope and the §7.7 `load_state.json` schema; read-before-overwrite.

## When to use

- "Am I overtraining?" / "Am I doing too much?" / "Am I ramping up too fast?"
- "What's my training load trend over the last 6 weeks?"
- "Am I progressing or plateauing?" / "Is my fitness improving?"
- "How has my weekly volume / intensity changed?"

## NOT this skill

- "How should I train TODAY?" / "Am I recovered enough for intervals?" →
  **garmin-daily-readiness** (today's go/no-go; we do the multi-week TREND).
- "How was my last run / most recent workout?" → **garmin-debrief** (ONE session).
- "Build me a plan / design a workout / 8-week block" → **daniels-running-planner**.
- "Is my Garmin connected / log me in" → **garmin-session**.

## Routing Pseudocode

```text
if (user asks about multi-week load / overtraining / ramp rate / progression-or-plateau)
    -> run `gcoach load assess --save`   (one call: ACWR + volume + intensity + recovery + adaptation)
    -> if they ask only about volume/intensity over time, also `gcoach weekly intensity --weeks N`
       or `gcoach load progress --start --end --metric distance`
    -> if they ask about a specific adaptation metric: `gcoach load metric endurance-score|hill-score|running-tolerance`
    -> CLASSIFY risk from ACWR band + spike/monotony/rest flags + recovery index; RECOMMEND; label confidence + missing data
else if (today's readiness / recovered-for-intervals)   -> garmin-daily-readiness
else if (ONE completed workout)                          -> garmin-debrief
else if (DESIGN a plan/workout)                          -> daniels-running-planner
else if (connection/login)                               -> garmin-session

after any gcoach call -> parse `ok`; on ok:false follow resilience.md for error_kind
```

## The S10 analysis method — YOU classify, the CLI computes inputs

`gcoach load assess` returns `data.load` (acute/chronic windows + per_day,
`acwr`, `weekly_volume_by_sport`, `intensity_distribution`, `long_sessions_28d`,
`rest_days_28d`, `monotony`, `daily_load_series`), `data.flags` (`acwr_band` +
`flags[]`), `data.trend_direction`, `data.adaptation_metrics`, and
`data.recovery_index` (RHR-vs-7day / Body Battery / stress / training-readiness
+ a 0–100 score; HRV+sleep labeled unavailable).

### ACWR bands (injury-risk PROXY — not a verdict)

- **0.8–1.3 — optimal "sweet spot."** Load is progressing in proportion to the
  chronic base. Generally safe to continue.
- **1.3–1.5 — elevated / caution.** Acute load is outpacing the base; hold or
  ease the ramp; watch recovery signals.
- **> 1.5 — high.** Markedly elevated injury-risk proxy (sharp spike). Recommend
  backing off / a down week; do NOT add more load.
- **< 0.8 — low.** Detraining / undertraining zone (or a planned taper / time
  off). Fitness may be eroding if unintended.

ACWR is computed from a per-activity load proxy: Garmin's `activityTrainingLoad`
when present, else a documented `duration × intensity` fallback (see
`load_source`). Treat it as ONE input, alongside the flags and recovery index.

> **RECONCILE the proxy ACWR with Garmin's NATIVE ACWR — do NOT lead with the
> proxy verdict.** The CLI's `data.load.acwr` / `acwr_band` is a **fallback
> proxy** for when Garmin's own number is absent. Garmin's native acute:chronic
> status lives in `data.adaptation_metrics.training_status.acwr_status` and in
> `data.recovery_index.inputs.training_readiness.acwr_feedback` (values like
> `OPTIMAL` / `GOOD`). **Always check the native value first.** If the proxy and
> native DISAGREE — e.g. proxy 1.43 "caution" but native `acwr_status:OPTIMAL` —
> say so explicitly and LEAD with the native read, explaining the proxy is a
> coarse duration/TE-based estimate that can diverge (it doesn't see Garmin's
> per-activity training-load model). Only when the native ACWR is missing should
> you rely on the proxy band, and even then flag it as an estimate.

### Other deterministic flags (in `data.flags.flags`)

- `acute_load_spike` — acute per-day > 1.5× chronic per-day (sharp increase).
- `high_monotony` — Foster monotony ≥ 2.0 (too-similar daily load; little
  variation between hard and easy/rest).
- `too_little_easy_low_confidence` — < 50% of classified sessions are easy
  (polarized training wants the majority easy). **LOW CONFIDENCE — hedge, do
  NOT assert as fact.** The easy/hard split is a `training_effect ≥ 3.5` proxy
  (`intensity_distribution.classification_method`, `confidence:"low"`,
  `caveat`), and training effect rises with **duration** — so a long EASY
  aerobic run can be mis-counted as "hard" and inflate this flag. Prefer
  per-activity **HR-zone share** (from `garmin-debrief` `time_in_hr_zone`, or
  `activity hr-zones`) to judge easy/hard when the question matters. When citing
  this flag, phrase it as "the TE-based estimate suggests possibly too little
  easy volume — worth checking HR zones", never "you are doing too little easy."
- `few_rest_days` — ≤ 2 rest days in 28 (insufficient recovery weeks/days).

### Recovery index

Built from the signals that ARE present (RHR vs the Garmin 7-day mean, Body
Battery, all-day stress, training readiness). **HRV and sleep are unavailable on
this account** — the score is computed without them and you MUST say so and lower
confidence accordingly.

## Risk classification + recommendations (you produce these)

Combine the ACWR band, the flags, the recovery index, the trend_direction, and
the adaptation-metric trend into ONE read:

- **Progressing well** — ACWR optimal, recovery adequate, adaptation metrics flat
  or improving. Recommend: continue; progress load gradually (≤ ~10%/week).
- **Ramping too fast / overreaching risk** — ACWR > 1.3 or a spike flag,
  especially with a falling recovery index or elevated RHR. Recommend: hold or
  insert a down week; do not add intensity; re-check readiness daily.
- **Monotonous / under-recovered** — high monotony, few rest days (and *if* the
  low-confidence `too_little_easy_low_confidence` flag is corroborated by HR-zone
  share). Recommend: add easy/recovery sessions and at least one rest day; vary
  load.
- **Plateauing / detraining** — ACWR < 0.8 (unintended) or flat/declining
  adaptation metrics with low volume. Recommend: a structured progressive
  build (hand to daniels-running-planner to DESIGN it).

Be **conservative on increasing load.** When in doubt, recommend holding, not
adding.

## Canonical Params

- `load assess [--end today|YYYY-MM-DD] [--save]` — the core call; `--save`
  writes `memory/garmin/load_state.json` (§7.7: date range, acute/chronic
  windows, ACWR + band, recovery-index inputs + score, trend_direction,
  confidence, missing-signal notes). Window end defaults to today (athlete tz).
- `weekly <steps|stress|intensity> --weeks N` — weekly aggregates (default 6).
- `load progress --start --end [--metric distance|duration|elevationGain|movingDuration]`
  — volume by activity type between dates.
- `load metric <running-tolerance|endurance-score|hill-score> [--start --end]`
  — adaptation-metric accessors. (NOTE: the daily-signal `metric` command is
  owned by garmin-daily-readiness; these three adaptation metrics live under
  `load metric` to avoid a collision.)

## Representative Calls

```bash
# The core load-trend call: ACWR + weekly volume + intensity + recovery + adaptation
gcoach load assess --save

# Weekly intensity-minutes over the last 6 weeks (volume/intensity trend)
gcoach weekly intensity --weeks 6
gcoach weekly steps --weeks 8

# Volume by sport between two dates
gcoach load progress --start 2026-05-01 --end 2026-06-01 --metric distance

# A specific adaptation metric
gcoach load metric endurance-score
gcoach load metric running-tolerance
```

## Workflow Checklist

1. Run `gcoach load assess --save`. (Add `gcoach weekly ...` / `load progress`
   if the user explicitly asks about volume/intensity over time.)
2. Parse `ok`. On `ok:false`: `auth` → hand to garmin-session; `rate_limit` →
   STOP and report `retry_after`; else follow resilience.md. Never retry 429/401.
3. **Check the availability map.** Note which inputs are available (expect HRV +
   sleep unavailable; activities present on this account).
4. Read the **ACWR band**, the **flags**, the **recovery index**, and
   **trend_direction**. Look at the adaptation metrics (VO2max, race predictions,
   endurance/hill, running tolerance) for the progression trend.
5. **Classify risk** (progressing / ramping too fast / monotonous / plateauing)
   and **recommend** adjustments — conservative on adding load.
6. **Explain** observation → inference → recommendation, citing REAL numbers
   (e.g. "ACWR 1.18 (optimal); 28d load 412, acute 7d 105/day vs 14.7/day chronic;
   4 rest days; recovery index 61/100 without HRV or sleep") and the window dates.
7. **Label confidence** and name missing inputs (HRV, sleep). `--save` already
   stored the inputs in `load_state.json`; you add the human-facing classification.

## Guardrails

- **ACWR is an injury-risk PROXY, not a verdict.** Never present a single ratio
  as a diagnosis. Combine it with the flags, recovery, and trend.
- **Be conservative on load increases.** Default to holding/down-weeking when
  signals conflict; never recommend a big jump in volume or intensity.
- **Label missing data.** HRV and sleep are unavailable here — say so and lower
  confidence; never treat missing as 0 or as "fine".
- Coach, not doctor. No false precision; consumer metrics are noisy — round.
- Don't make today's go/no-go call, debrief a single workout, or design plans
  here — hand off.
