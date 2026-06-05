---
name: garmin-progress
description: Tell the long-arc story of the athlete's progress over MONTHS and QUARTERS — celebrate achievements (personal records, earned and in-progress badges, challenges), read multi-week/quarter trends (race-prediction trend, VO2max, endurance/hill score, fitness age, weekly volume/intensity), forecast goal-readiness as a direction, flag plateaus or reversals, and suggest EARLY goal adjustment, with motivating framing. Use when the user asks "show my progress over the last few months", "am I improving / getting fitter long-term", "what are my PRs / personal bests / records", "what badges have I earned / am I close to", "am I on track for my goal / will I hit it", or "am I plateauing". Do NOT use for the WEEKS-scale load/ACWR/overtraining read (garmin-load) or today's recovery/readiness (garmin-daily-readiness, garmin-sleep-recovery). Do NOT use to analyze ONE completed workout (garmin-debrief) or to DESIGN a plan (daniels-running-planner). Celebrate honestly — never distort the data or the plan to manufacture good news.
metadata: {"clawdbot":{"emoji":"🏆","requires":{"bins":["gcoach"]}}}
---

# Garmin Progress & Forecast

The **long-arc** skill (S25 + S27). It answers: *over the last months, is the
athlete improving — what have they achieved, where are the trends and plateaus,
and are they on track for their goal?* It assembles achievements (PRs, badges,
challenges) for motivation and multi-week/quarter trends + a goal-readiness
direction for the forecast. YOU tell the story, celebrate the wins honestly, and
suggest early goal adjustment when the trend warrants it.

This is the **MONTHS/QUARTERS** arc. It is NOT the weeks-scale load/ACWR read
(`garmin-load`), NOT today's recovery/readiness (`garmin-daily-readiness`,
`garmin-sleep-recovery`), NOT a single-workout debrief (`garmin-debrief`).

## Must Read First

- `/home/node/.openclaw/workspace/knowledge/garmin/explanation.md` — short answer
  first; label **observation → inference → recommendation**. Celebrate, but no
  false precision and no manufactured good news.
- `/home/node/.openclaw/workspace/knowledge/garmin/resilience.md` — the
  **"unavailable is not normal"** rule; here **active Garmin goals are empty**,
  so goal-readiness is a fitness-trend DIRECTION, labeled as such.
- `/home/node/.openclaw/workspace/knowledge/garmin/data-model.md` — the `gcoach`
  envelope and the `progress/forecast.json` memory shape; read-before-overwrite.

## When to use

- "Show my progress over the last few months / this quarter."
- "Am I improving / getting fitter over time?" / "Am I plateauing?"
- "What are my PRs / personal bests / records?"
- "What badges have I earned? / What am I close to unlocking?"
- "Am I on track for my goal? / Will I hit my target?" (forecast direction)

## NOT this skill

- "Am I overtraining / ramping too fast / what's my load this WEEK?" / ACWR →
  **garmin-load** (weeks-scale load & injury-risk proxy). We do the MONTHS arc.
- "How should I train today / am I recovered for intervals?" →
  **garmin-daily-readiness**. "How did I sleep / how's my recovery lately?" →
  **garmin-sleep-recovery**.
- "How was my last run / this workout?" → **garmin-debrief** (ONE session).
- "Build me a plan / design a workout to improve" → **daniels-running-planner**.
- "What race time can I run / how to pace my race" → **garmin-race-strategy**.
- "Is my Garmin connected / log me in" → **garmin-session**.

## Routing Pseudocode

```text
if (user asks about MONTHS-long progress / achievements / trends / on-track-for-goal / plateau)
    -> achievements: `gcoach progress badges` and/or `gcoach progress personal-records`
       (also `gcoach progress challenges` if they ask about challenges)
    -> trend/forecast: `gcoach progress forecast --save`
       (race-pred trend + VO2max + endurance/hill + fitness age + intensity volume + goal-readiness direction)
    -> volume trend over time: `gcoach progress weekly --metric <steps|stress|intensity|distance> --weeks N`
    -> CELEBRATE milestones honestly; read the trend; call plateaus/reversals; suggest early goal adjustment; label confidence
else if (weeks-scale load / ACWR / overtraining)        -> garmin-load
else if (today readiness)                               -> garmin-daily-readiness
else if (last night / recent recovery)                  -> garmin-sleep-recovery
else if (ONE completed workout)                         -> garmin-debrief
else if (race plan / goal time / pacing)                -> garmin-race-strategy
else if (DESIGN a plan)                                 -> daniels-running-planner

after any gcoach call -> parse `ok`; on ok:false follow resilience.md for error_kind
```

## Canonical Params

- `progress badges` — earned (count + points + most-recent) and in-progress
  (nearest-to-completion) badges for milestone celebration.
- `progress personal-records` — personal records (each with a `label_hint`,
  `value_time` for time PRs / `value_distance_m` for distance, and date).
- `progress challenges` — ad-hoc + badge challenges (often empty here).
- `progress weekly --metric <steps|stress|intensity|distance> --weeks N` — a
  weekly aggregate trend for one metric.
- `progress forecast [--weeks N] [--save]` — the trend + forecast assembly:
  `race_prediction_trend`, `vo2max`, `endurance_score`, `hill_score`,
  `fitness_age`, `intensity_volume_trend`, and `goal_readiness` (a direction).
  `--save` writes `memory/garmin/progress/forecast.json`.

## Representative Calls

```bash
# Achievements for celebration
gcoach progress personal-records
gcoach progress badges

# The trend + forecast (goal-readiness direction)
gcoach progress forecast --save

# A specific long-arc volume trend
gcoach progress weekly --metric intensity --weeks 12
gcoach progress weekly --metric distance --weeks 12
```

## How to read it (S25 + S27) — YOU narrate, the CLI assembles inputs

### Achievements (S25 — motivation)

- Lead with a genuine, specific win: a recent PR, a freshly earned badge, total
  badge points, or an in-progress badge that is *almost* there (cite the
  `progress`/`target`). Celebrate **honestly** — name the real numbers and dates.
- **Badge-vs-goal conflict:** a badge or challenge can pull effort away from the
  athlete's actual goal (e.g. a step-streak badge encouraging junk volume during
  a taper). If you spot this, celebrate the badge **and** gently note when chasing
  it would conflict with the training goal — the goal wins; suggest deferring the
  badge. Never distort the plan to bag a badge.

### Trend & forecast (S27)

- Read `race_prediction_trend.direction` (improving / flat / regressing) with the
  per-distance deltas, the adaptation metrics (VO2max, endurance/hill score), the
  `fitness_age` (falling = improving vs `previous_fitness_age`), and
  `intensity_volume_trend`.
- **Goal-readiness is a DIRECTION, not a percentage.** `goal_readiness.direction`
  (trending_up / holding_steady / trending_down) summarises the present trend
  signals. **There are no active Garmin goals on this account**
  (`garmin_goals_present:false`) — say so: this is a fitness direction, not
  progress against a stored target. If the user has a goal in mind, you can read
  the direction against it.
- **Plateaus / reversals:** flat or regressing predictions + flat fitness age +
  falling intensity volume → call a plateau or reversal plainly (observation),
  infer the likely cause cautiously, and recommend.
- **Early goal adjustment:** if the trend is clearly off-track for a stated goal
  with time still to act, suggest adjusting the goal or the approach EARLY rather
  than late — framed constructively. To actually re-design training, hand to
  daniels-running-planner.

## Guardrails

- **Celebrate honestly — never distort the data or the plan to manufacture good
  news.** Real numbers, real dates; a plateau is a plateau.
- **Months arc, not weeks.** The weeks-scale load/ACWR/overtraining read is
  garmin-load; today's recovery is readiness / sleep-recovery — hand those off.
- **Label missing data.** No active Garmin goals here → goal-readiness is a
  fitness-trend direction, said so explicitly; never invent a stored goal or a
  precise % to goal.
- No false precision; round scores/ages sensibly. Predictions are estimates.
- Don't design plans or debrief single workouts here — hand off.
- Coach, not doctor. Never print tokens or full PII.
