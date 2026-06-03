---
name: garmin-baseline
description: Build a FACTUAL ATHLETE BASELINE / starting profile from Garmin history — recent training volume by sport, longest run/ride/swim, typical weekly duration, consistency (active days / missed-workout patterns), fitness anchors (VO2max, lactate threshold, cycling FTP, race predictions, endurance score, hill score, running tolerance), recovery baselines (resting HR, HRV, sleep, stress, Body Battery, training readiness), body trends (weight, body composition), and device capability — assembled into one report with a data-availability matrix, per-domain confidence, and a conservative training-capacity estimate. Use when the user says "build/establish my baseline", "summarize my current/recent fitness", "what's my current fitness level / starting point", "analyze my training history", or "what can my Garmin tell me about my fitness". Do NOT use for today's go/no-go readiness (garmin-daily-readiness), a multi-week load/overtraining trend (garmin-load), reviewing ONE completed workout (garmin-debrief), capturing/structuring a goal (garmin-goal-intake), units/identity/timezone (garmin-profile), or auth/connection (garmin-session); and do NOT design workouts (daniels-running-planner).
metadata: {"clawdbot":{"emoji":"📊","requires":{"bins":["gcoach"]}}}
---

# Garmin Athlete Baseline Builder

The **starting-profile** skill (S05, folding in S06 device capability). It answers:
*who is this athlete RIGHT NOW, factually, from their Garmin history?* — recent
training volume by sport, longest sessions, consistency, the fitness anchors
(VO2max, lactate threshold, FTP, race predictions, endurance/hill/running
tolerance), recovery baselines, body trends, and what the device can actually
produce. It assembles those facts with a **data-availability matrix** and
**per-domain confidence**, and you turn them into a clear baseline read + a
conservative training-capacity estimate.

It does NOT make today's recovery go/no-go call (`garmin-daily-readiness`), does
NOT judge a multi-week load/overtraining trend (`garmin-load`), does NOT review a
single workout (`garmin-debrief`), does NOT capture a goal (`garmin-goal-intake`),
and does NOT design plans/workouts (`daniels-running-planner`).

## Must Read First

- `/home/node/.openclaw/workspace/knowledge/garmin/explanation.md` — answer shape
  (short answer first); label every statement **observation → inference →
  recommendation**. Coach, not doctor. No false precision (S30).
- `/home/node/.openclaw/workspace/knowledge/garmin/data-model.md` — the `gcoach`
  envelope and the `baseline/<date>.json` schema (§7.3); read-before-overwrite.
- `/home/node/.openclaw/workspace/knowledge/garmin/units.md` — present pace/
  distance/weight in the athlete's own units.
- `/home/node/.openclaw/workspace/knowledge/garmin/resilience.md` — react to each
  `error_kind`; "unavailable is NOT normal/zero" — label absent metrics.

## When to use

- "Build / establish my baseline." / "What's my starting point?"
- "Summarize my current / recent fitness." / "What's my current fitness level?"
- "Analyze my training history."
- "What can my Garmin tell me about my fitness?"
- (Device capability) "Why doesn't my Garmin show HRV?" / "What metrics does my
  device support / record?" → answer via the capability section / `gcoach devices
  capability`.

## NOT this skill

- "How should I train TODAY? / am I recovered?" → **garmin-daily-readiness**.
- "Am I overtraining? / what's my load trend over weeks?" → **garmin-load**.
- "How was my last run?" / "analyze my most recent workout" → **garmin-debrief**.
- "I want to run a marathon in September" (capture/structure a goal) →
  **garmin-goal-intake**.
- "What units / timezone is my Garmin set to?" → **garmin-profile**.
- "Is my Garmin connected? / log me in" → **garmin-session**.
- "Build me a plan / design a workout" → **daniels-running-planner**.

## Routing Pseudocode

```text
if (user asks for a baseline / current-fitness summary / training-history analysis)
    -> run `gcoach baseline build --save`   (ONE call: volume + anchors + recovery
       + body + device capability + availability matrix + per-domain confidence)
       (optional: --weeks N to change the window; default 12 weeks)
    -> READ the availability_matrix + per_domain_confidence; cite REAL anchors
       (VO2max, weekly volume, longest run, race predictions); LABEL absent
       metrics (HRV/sleep here); honor conservative_beginner_planning if set
else if (device capability ONLY, e.g. "why no HRV / what does my device support")
    -> `gcoach devices capability`  (primary device + freshness + observed
       metric matrix + missing capabilities)
else if (today's readiness)        -> garmin-daily-readiness
else if (multi-week load trend)    -> garmin-load
else if (one completed workout)    -> garmin-debrief
else if (capture a goal)           -> garmin-goal-intake
else if (units/identity)           -> garmin-profile
else if (connection/login)         -> garmin-session
else if (DESIGN a plan/workout)    -> daniels-running-planner

after any gcoach call -> parse `ok`; on ok:false follow resilience.md for error_kind
```

## The S05 method — YOU read the baseline, the CLI assembles the facts

`gcoach baseline build` returns `data.baseline_report` with five domains, plus a
`data.availability_matrix` (per-domain signal map), `data.per_domain_confidence`,
an overall `data.confidence`, and `data.training_capacity_estimate`.

- **training_volume** — `by_sport` (count/duration/distance), `longest_session_
  by_sport`, `longest_session_overall_min`, and a `consistency` block (active
  days, active-days %, weeks-with-activity, **missed_weeks**, typical weekly
  duration). This is the recent-volume + longest-session + consistency picture.
- **fitness_anchors** — `training_status` (VO2max + status + ACWR status), plus
  `race_predictions`, `endurance_score`, `hill_score`, `running_tolerance`,
  `lactate_threshold`, `cycling_ftp` — each present only if observed.
- **recovery_baselines** — `inputs` (RHR vs 7-day mean, Body Battery, all-day
  stress, training readiness) + a coarse `recovery_score`. **HRV and sleep are
  observed-absent on this account** — they are LABELED `unavailable`, NEVER
  substituted or assumed.
- **body_trends** — latest/earliest weight + delta over the window, weigh-in
  count, latest body-fat % if present (or `null`).
- **device_capability** (S06) — `primary_device`, `freshness` (with a STALE
  flag), the OBSERVED `capability_matrix` (what the device demonstrably produced
  in recent snapshots), and `missing_capabilities` (e.g. HRV/sleep with a
  why-it-matters note).

### Data-availability + per-domain confidence (CRITICAL)

`data.availability_matrix` maps each domain → its signals → `available |
unavailable`. `data.per_domain_confidence` gives each domain a high/medium/low
read of how complete its data is. **Confidence reflects DATA completeness, not
your certainty of advice.** A domain with most signals absent is `low` — say so;
don't present a thin domain as authoritative. The recovery domain is floored
below `high` whenever HRV + sleep are both absent.

### Guardrails — label, don't fabricate

- **Don't present stale or absent metrics as current.** If
  `device_capability.freshness.stale` is true, say the watch hasn't synced
  recently and metrics may be stale. If a metric is `unavailable`, name it as
  absent (e.g. "HRV and sleep are not recorded on this account, so the recovery
  baseline rests on RHR, stress, Body Battery, and training readiness only").
  Never treat an absent metric as 0 or "fine".
- **Sparse history → conservative beginner planning.** If
  `data.conservative_beginner_planning` is true (few activities / few active days
  in the window), explicitly plan from a conservative beginner base and do NOT
  extrapolate a capacity estimate from thin data — say the history is too sparse
  to be confident.
- **VO2max / race predictions are Garmin estimates**, not lab values — present
  them as estimates. No false precision; round consumer metrics sensibly.
- Coach, not doctor. This is a factual baseline, not a medical assessment.

## Canonical Params

- `baseline build [--weeks N] [--end today|YYYY-MM-DD] [--save]` — the core call.
  Default window 12 weeks; `--save` writes `memory/garmin/baseline/<date>.json`.
- `devices capability [--save]` — the standalone S06 device-capability profile
  (primary device + freshness + observed metric matrix + missing capabilities).

## Representative Calls

```bash
# The core baseline build: all five domains + availability matrix + confidence
gcoach baseline build --save

# A different window (e.g. last 8 weeks)
gcoach baseline build --weeks 8 --save

# Device capability only (e.g. "why doesn't my Garmin show HRV?")
gcoach devices capability
```

## Workflow Checklist

1. Run `gcoach baseline build --save` (default 12 weeks; `--weeks N` to adjust).
2. Parse `ok`. On `ok:false`: `auth` → garmin-session; `rate_limit` → STOP, report
   `retry_after` (do NOT retry-storm); `connection` → resilience.md; else label
   the failure.
3. **Read the `availability_matrix` + `per_domain_confidence`.** Note which
   domains are solid vs thin; label any absent signals (HRV/sleep here).
4. Check `device_capability.freshness` — if stale, caveat the recovery/recent
   metrics as possibly out of date.
5. Check `conservative_beginner_planning` — if true, plan conservatively and say
   the history is sparse.
6. Produce the **baseline read**: primary sport + recent weekly volume + longest
   sessions + consistency; the fitness anchors (cite REAL numbers — VO2max,
   race-prediction times, endurance/hill where present); the recovery baseline
   (with HRV/sleep labeled absent); body/weight trend if present; and the
   device-capability summary.
7. Give the **training-capacity estimate** as a conservative, factual read
   (typical weekly duration, longest session, primary sport, VO2max), not a
   prescription — hand goal/plan design to garmin-goal-intake / daniels.
8. **Explain** observation → inference → recommendation with REAL numbers (e.g.
   "VO2max 49; ~3.5 h/week running over 12 weeks, longest run 21 km, active 8/12
   weeks; HRV and sleep not recorded → recovery confidence medium").
