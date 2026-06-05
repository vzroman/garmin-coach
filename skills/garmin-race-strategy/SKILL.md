---
name: garmin-race-strategy
description: Turn Garmin's race-time PREDICTIONS plus current fitness into a concrete RACE PLAN for a specific upcoming event — a realistic goal-time RANGE (and a verdict on the user's own goal), an even-to-negative-split pacing plan with segment splits, plus taper, fueling, and race-week guidance scaled to the distance. Use when the user asks "what marathon/half/10k/5k time can I realistically run", "how should I pace my race", "what's a realistic goal for my race", "how should I taper / fuel for race day", or "give me a race plan". Do NOT use to analyze how the PREDICTION has changed over weeks/months or whether fitness is trending up — that prediction-trend / progression read is garmin-load (weeks) or garmin-progress (months). Do NOT use to DESIGN training paces, build a training block, or create the actual race-pace workout — that is daniels-running-planner / garmin-plan-designer / garmin-workout-builder. Predictions are estimates; present the goal as a range, not a guarantee.
metadata: {"clawdbot":{"emoji":"🏁","requires":{"bins":["gcoach"]}}}
---

# Garmin Race Strategy

The **race-planning** skill (S17). It answers: *for THIS event, what time is
realistic, how should I pace it, and how do I taper and fuel?* It anchors on
Garmin's current race prediction, builds a goal-time range and a segment pacing
plan, and adds taper / fueling / race-week notes scaled to the distance. YOU
turn that into the athlete-facing plan and the motivational framing.

It plans ONE event. It does NOT analyze the prediction TREND over time (that is
`garmin-load` for weeks, `garmin-progress` for months) and does NOT DESIGN the
training that gets you there (that is `daniels-running-planner` /
`garmin-plan-designer`, with the actual workout built by
`garmin-workout-builder`).

## Must Read First

- `/home/node/.openclaw/workspace/knowledge/garmin/explanation.md` — short answer
  first; label **observation → inference → recommendation**. No false precision —
  a prediction is an estimate; present the goal as a RANGE.
- `/home/node/.openclaw/workspace/knowledge/garmin/units.md` — pace as `mm:ss`
  per km/mi in the athlete's measurement system; duration `h:mm:ss`.
- `/home/node/.openclaw/workspace/knowledge/garmin/data-model.md` — the `gcoach`
  envelope and the `race_plans/<id>.json` memory shape; read-before-overwrite.

## When to use

- "What marathon / half / 10k / 5k time can I realistically run?"
- "What's a realistic goal for my [event] in [N] weeks?"
- "How should I pace my race?" / "Should I go out fast or even?"
- "How should I taper / fuel / what do I do race week?"
- "Give me a race plan / race strategy for [event]."

## NOT this skill

- "Has my predicted time improved over the last weeks/months?" / "Is my fitness
  trending up?" → **garmin-load** (weeks, prediction trend) or **garmin-progress**
  (months, forecast). We plan the race; we do NOT analyze the trend.
- "What pace should my intervals / tempo / easy runs be?" / "Build me a training
  plan / block to hit this goal" → **daniels-running-planner** /
  **garmin-plan-designer**. We do NOT design training paces or plans.
- "Schedule the race-pace workout on my calendar" → **garmin-workout-builder**
  (gated write). We describe the session; the builder builds + schedules it.
- "How was my last race?" (analyze a completed run) → **garmin-debrief**.
- "Is my Garmin connected / log me in" → **garmin-session**.

## Routing Pseudocode

```text
if (user wants a goal time / pacing / taper / fueling plan for a SPECIFIC event)
    -> `gcoach race-predict`                              (show current predictions)
    -> `gcoach race-strategy --distance <5k|10k|hm|m> [--goal hh:mm:ss] --save`
       (goal range + segment pacing + taper/fueling, anchored on the prediction)
    -> PRESENT the goal as a RANGE; classify the user's goal; explain the pacing; label confidence
    -> if they want the race-pace WORKOUT on the calendar -> hand to garmin-workout-builder
    -> if they want a full TRAINING PLAN to get there      -> daniels-running-planner / garmin-plan-designer
else if (prediction trend over time / fitness progression) -> garmin-load (weeks) / garmin-progress (months)
else if (analyze a completed race)                          -> garmin-debrief
else if (connection/login)                                 -> garmin-session

after any gcoach call -> parse `ok`; on ok:false follow resilience.md for error_kind
```

## Canonical Params

- `race-predict [--date today|YYYY-MM-DD]` — current Garmin race predictions
  (5k / 10k / half / marathon) as `h:mm:ss` + pace.
- `race-strategy --distance <5k|10k|hm|m> [--goal hh:mm:ss] [--date] [--save]` —
  LOCAL compute: a goal-time range anchored on the prediction, a verdict on the
  user's `--goal` (very_ambitious / ambitious / realistic / conservative), an
  even-to-mild-negative-split segment plan, plus taper / fueling / race-week
  notes scaled to the distance. `--save` writes `memory/garmin/race_plans/<id>.json`.

## Representative Calls

```bash
# Current predictions (anchor numbers)
gcoach race-predict

# A marathon plan with the athlete's own goal classified vs the realistic range
gcoach race-strategy --distance m --goal 3:45:00 --save

# A half / 10k / 5k plan (no stated goal -> paced off the prediction)
gcoach race-strategy --distance hm --save
gcoach race-strategy --distance 10k
gcoach race-strategy --distance 5k --goal 21:30
```

`race-strategy` returns `data.strategy`: `prediction_time`, `even_pace_per_km`,
`goal_range` (optimistic..conservative), `goal_assessment` (verdict on `--goal`),
`pacing.segments` (per-segment target pace + split + cue), `taper`, `fueling`,
`race_week`, plus `data.fitness_context` (VO2max, endurance score).

## How to use it (S17) — YOU frame it, the CLI computes the inputs

1. **Anchor on the prediction.** Lead with the realistic goal RANGE (e.g.
   "around 3:48–4:03 for the marathon, with ~3:54 the central estimate"), never
   a single guaranteed time. Garmin predictions assume good conditions and
   race-specific fitness.
2. **Classify the user's goal** (if given) vs the range, using `goal_assessment`:
   realistic / ambitious / very_ambitious / conservative — and say what would
   have to go right for the ambitious end.
3. **Explain the pacing plan**: even-to-mild-negative split. Discourage going out
   fast ("don't bank time"); the segments show controlled early pace and a
   progressive finish. Cite the segment splits.
4. **Taper + fueling + race week**: relay the distance-scaled notes; for the
   marathon emphasise fueling (60–90 g carb/hr, practiced) and the danger of an
   early positive split.
5. **Confidence**: based on whether the prediction (and fitness context) were
   available; widen the range for heat, hills, or thin race-specific training.

## Guardrails

- **A prediction is an ESTIMATE — present a RANGE, not a promise.** Never quote a
  single guaranteed finish time. Widen the band for adverse conditions or limited
  race-specific training.
- **Plan the race; don't design the training.** Goal paces, interval paces, and
  the training block are daniels-running-planner / garmin-plan-designer. The
  actual calendar workout is garmin-workout-builder. Hand those off.
- **Don't analyze the trend here.** "Has my prediction improved?" is garmin-load
  / garmin-progress.
- No false precision; round paces to whole seconds, times sensibly. Use the
  athlete's measurement system (`units.md`).
- Coach, not doctor. Never print tokens or full PII.
