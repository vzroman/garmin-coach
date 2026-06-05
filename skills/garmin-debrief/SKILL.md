---
name: garmin-debrief
description: Analyze ONE completed (or most-recent) activity — assemble the session summary (sport, duration, distance, avg/max HR, pace/power, cadence), splits and split summaries, HR time-in-zone, power time-in-zone (cycling), weather, exercise sets (strength), and gear; compute execution signals (positive/negative split, HR drift first-half-vs-second-half, time-in-zone distribution, cadence/power consistency); attempt a planned-vs-actual match if a scheduled workout exists; then produce a session debrief, an adherence read, and a next-step. Use when the user asks "how was my last run/ride", "analyze my most recent workout", "did I hit my splits/zones/pace", "review my workout from <date>", or "how did that session go". Do NOT use for multi-week load/overtraining trends (garmin-load), for today's readiness/recovery go-no-go (garmin-daily-readiness), or to BUILD a plan/workout (daniels-running-planner).
metadata: {"clawdbot":{"emoji":"🏃","requires":{"bins":["gcoach"]}}}
---

# Garmin Post-Workout Debrief

The **post-workout** skill (S16). It answers: *how did this ONE session go — was
it executed as intended, what do the splits / HR drift / zones say, and what's
the next step?* It assembles the activity inputs, computes execution signals,
attempts a planned-vs-actual comparison if a scheduled workout exists, and you
produce a concise debrief + adherence read + next-step.

It does NOT analyze multi-week load/overtraining trends (`garmin-load`), does
NOT make today's recovery go/no-go call (`garmin-daily-readiness`), and does NOT
DESIGN plans or workouts (`daniels-running-planner`).

## Must Read First

- `/home/node/.openclaw/workspace/knowledge/garmin/resilience.md` — react to each
  `error_kind`; "unavailable is not normal" (some pieces — weather, power zones —
  may legitimately be absent for a given activity; label them).
- `/home/node/.openclaw/workspace/knowledge/garmin/explanation.md` — answer shape
  (short answer first); label every statement **observation → inference →
  recommendation**. Coach, not doctor. No false precision.
- `/home/node/.openclaw/workspace/knowledge/garmin/data-model.md` — the `gcoach`
  envelope and the `debriefs/<id>.json` schema; read-before-overwrite.

## When to use

- "How was my last run / ride?"
- "Analyze my most recent workout." / "Review my workout from <date>."
- "Did I hit my splits / my pace / my zones?"
- "How did that session go?" (a single, identifiable activity)

## NOT this skill

- "Am I overtraining / what's my load trend over weeks?" → **garmin-load**.
- "How should I train TODAY?" / "Am I recovered for intervals?" →
  **garmin-daily-readiness**.
- "Build me a plan / design a workout" → **daniels-running-planner**.
- "Is my Garmin connected / log me in" → **garmin-session**.

## Routing Pseudocode

```text
if (user asks about ONE completed / most-recent activity)
    -> run `gcoach activity debrief last --save`   (one call: summary + splits + zones + weather + signals)
       (use a specific id: `gcoach activity debrief <activity_id> --save`)
    -> if they ask ONLY about splits/zones, also/instead `gcoach activity splits`
       or `gcoach activity hr-zones`
    -> READ the execution signals + planned-vs-actual; DEBRIEF; adherence read; next-step
else if (multi-week load / overtraining)        -> garmin-load
else if (today's readiness / recovered-today)   -> garmin-daily-readiness
else if (DESIGN a plan/workout)                  -> daniels-running-planner
else if (connection/login)                       -> garmin-session

after any gcoach call -> parse `ok`; on ok:false follow resilience.md for error_kind
```

## The S16 analysis — YOU debrief, the CLI computes inputs

`gcoach activity debrief` returns `data.summary` (sport, duration_min,
distance_km, avg/max HR, avg_pace_s_per_km, power, cadence, training effect),
`data.execution_signals`, `data.planned_vs_actual`, plus raw `splits`,
`split_summaries`, `hr_zones`, `power_zones`, `weather`, `exercise_sets`, `gear`.

### Execution signals (each carries `computed:true/false` + a reason)

- **pacing** — first-half vs second-half pace over the splits, split at the
  cumulative **50%-distance boundary** and **distance-weighted** (NOT by lap
  count) → `positive_split` (slowed down), `negative_split` (sped up), or
  `even_split`. Even-to-slightly-negative is usually the well-executed pattern.
- **hr_drift** — second-half avg HR minus first-half avg HR (bpm + %). Prefers
  the activity-details HR time-series (`source:"time_series"`, split at
  50%-elapsed) and falls back to laps (`source:"laps"`, split at the cumulative
  50%-duration boundary, duration-weighted). High drift on a steady effort
  suggests fatigue, heat, or dehydration (cardiac drift).
- **time_in_hr_zone** — % of time per HR zone. Compare against the session's
  intent (easy run should be mostly Z1–Z2; intervals should hit Z4–Z5).
- **cadence_consistency / power_consistency** — coefficient of variation (CV%)
  across splits; lower = steadier. Power consistency only for cycling.

> **CRITICAL — when a signal is `computed:false`, IGNORE it; do NOT cite a
> number.** `hr_drift`, `pacing`, and `*_consistency` are GUARDED: they return
> `computed:false` with a `reason` when there are **too few laps** (< 3) or the
> **laps are too uneven** (max/min lap duration or distance ratio > ~2.5). A
> classic trap is a session with a short **warmup-walk lap** followed by one
> long run lap (e.g. the 2-lap activity): naively splitting by lap count yields
> a bogus "+50 bpm drift" / "huge negative split" that reflects only the
> walk→run transition, NOT cardiac drift or pacing strategy. In that case the
> signal is `computed:false` ("too few/uneven laps") — **say drift/split could
> not be reliably computed** (or rely on the time-series source if present),
> rather than reporting the spurious number. Even when `computed:true`, if the
> session opened with a walk/jog warmup, note that the warmup can still skew a
> lap-based read and prefer the time-series `hr_drift` when available.

### Adherence read (planned-vs-actual)

`data.planned_vs_actual` attempts to match a scheduled workout for the activity's
date (Phase 1 often has NONE). If `scheduled_workout` is null, the note says
**"no scheduled workout to compare — analyzing execution only"** — then debrief
execution on its own merits (don't invent a target). If a plan IS matched,
compare planned duration/distance/intensity to actual and give a target-hit read.

### Training effect & next step

Use `summary.aerobic_training_effect` / `anaerobic_training_effect` /
`training_effect_label` when present to interpret the session's stimulus, and
recommend a concrete next step (e.g. "easy day tomorrow", "this hit its tempo
intent — repeat in ~7 days").

## Multi-Sport & Golf (S34)

The debrief is sport-aware — it works for runs, rides, swims, walks, hikes, and
strength sessions, not just running. Read the activity's `sport` first and frame
the debrief for that sport:

- **Cycling.** The debrief already pulls power time-in-zones for cycling
  (`data.power_zones`) and computes power consistency. For FTP/power CONTEXT —
  what the athlete's threshold power is and how a ride's power sat relative to
  zones — read `gcoach multisport ftp` (returns `ftp_watts`, the 7 Coggan
  `power_zones`, and an `is_stale` flag). **If FTP is stale, say so** and treat
  power-zone interpretation as approximate; offer a re-test. For a specific ride's
  power distribution use `gcoach multisport power-zones <activity_id>`.
- **Swim / walk / hike / fitness-equipment.** Debrief on the relevant signals
  (pace/HR/duration; swims have stroke/length data) and skip the ones that don't
  apply (e.g. no road pace for a pool swim).
- **Strength.** Read `data.exercise_sets` (or `gcoach activity exercise-sets
  <id>`); summarize sets/reps/load actually logged — never invent sets.
- **Golf — SEPARATE from endurance debrief.** Golf is ROUND/SCORE analysis, not
  pacing/HR. Do NOT run the endurance execution signals on a golf round. Use the
  dedicated reads: `gcoach multisport golf-summary` (recent rounds),
  `gcoach multisport golf-scorecard <id>` (one round's scorecard),
  `gcoach multisport golf-shots <id>` (per-hole shot data). On THIS account golf
  is EMPTY — `golf-summary` returns `available:false, empty:true`; in that case
  say there are no golf rounds to analyze rather than inventing a score.

## Confounders (label, don't over-interpret)

- **Weather** (`data.weather` — temperature, humidity, wind) and **terrain**
  (elevation gain in the summary) are CONFOUNDERS: heat or hills inflate HR and
  slow pace independent of fitness. Name them; don't conclude fitness loss from a
  hot/hilly run.
- **One workout is one data point.** Do not diagnose overtraining or a fitness
  trend from a single session — that's `garmin-load`.

## Canonical Params

- `activity debrief [<id>|last] [--save]` — the core call (default `last`);
  `--save` writes `memory/garmin/debriefs/<activity_id>.json`.
- `activity <last|get|details|splits|typed-splits|split-summaries|weather|
  hr-zones|power-zones|exercise-sets|gear> [<id>]` — thin per-piece accessors
  (default id is `last`).
- `multisport ftp` — cycling FTP + derived Coggan power zones (flags `is_stale`).
- `multisport power-zones <activity_id>` — one ride's power time-in-zones.
- `multisport golf-summary` / `golf-scorecard <id>` / `golf-shots <id>` — golf
  round reads (separate from the endurance debrief; labeled empty when absent).

## Representative Calls

```bash
# The core debrief call: summary + splits + zones + weather + computed signals
gcoach activity debrief last --save

# A specific activity by id
gcoach activity debrief 19876543210 --save

# Targeted pieces
gcoach activity last
gcoach activity splits
gcoach activity hr-zones
gcoach activity weather
```

## Workflow Checklist

1. Resolve the activity: `gcoach activity debrief last --save` (or a specific
   id / the activity for `--date` via `gcoach activity last` first).
2. Parse `ok`. On `ok:false`: `auth` → garmin-session; `rate_limit` → STOP, report
   `retry_after`; `not_found` → say the activity wasn't found; else resilience.md.
3. **Check the availability map.** Note which pieces are present (splits, HR
   zones, weather, etc.); label any that are unavailable.
4. Read the **execution signals** (pacing split, HR drift, time-in-zone,
   consistency) and the **planned_vs_actual** note.
5. Produce the **debrief**: what the session was, how it was executed (cite real
   splits/HR/zones), adherence (vs plan if matched, else execution-only), and the
   training-effect read.
6. Recommend a concrete **next step**. Name weather/terrain confounders.
7. **Explain** observation → inference → recommendation with REAL numbers (e.g.
   "5.0 km in 30:00, avg HR 150; positive split +5.7%; HR drift +11 bpm; 80% in
   Z2"). `--save` already stored the debrief; you add the human-facing read.

## Guardrails

- **Don't over-interpret one workout** — a single session is not a trend (use
  garmin-load for trends). No fitness verdicts from one data point.
- **Label weather and terrain as confounders**, not conclusions.
- Coach, not doctor. No false precision; round consumer metrics sensibly.
- Never treat an unavailable piece as 0 or "fine" — disclose it.
- Don't analyze multi-week load, make today's go/no-go, or design plans here —
  hand off.
