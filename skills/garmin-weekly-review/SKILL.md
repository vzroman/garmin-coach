---
name: garmin-weekly-review
description: Run a WEEKLY coaching review — compare the past week PLANNED vs COMPLETED (using gcoach plan reconcile, read-only), summarize the wins / misses / reasons with readiness + load context, decide whether next week needs a DELOAD / PROGRESSION / TARGET change, and prepare NEXT week as a draft microcycle (then route any Garmin scheduling to garmin-workout-builder after explicit approval). Use when the user says "review my week", "how did this week go vs plan", "plan my next week", "weekly check-in", or "let's look back at the week and set up the next one". Do NOT use for today's single-day readiness / adapting only today's workout (garmin-daily-readiness), to analyze ONE completed workout (garmin-debrief), for a multi-week load / overtraining trend (garmin-load), or to DESIGN the whole periodized multi-week plan from scratch (garmin-plan-designer).
metadata: {"clawdbot":{"emoji":"📅","requires":{"bins":["gcoach"]}}}
---

# Garmin Weekly Review

The **weekly-loop** skill (S26). It answers: *how did this week go versus the
plan, and what should next week be?* You reconcile the week's PLANNED sessions
against what was actually COMPLETED (and what was on the calendar), summarize the
wins / misses / reasons, decide whether the plan needs a **deload**,
**progression**, or **target change**, and prepare **next week** as a draft.
Putting next week's sessions on the Garmin calendar is a separate, explicitly
approved step handled by `garmin-workout-builder`.

This skill READS Garmin (via `gcoach plan reconcile`) and writes only local
drafts. It performs NO Garmin writes itself.

## Must Read First

- `/home/node/.openclaw/workspace/knowledge/garmin/explanation.md` — the coaching
  model (goal → baseline → plan → workouts → review), the answer shape (short
  answer first), and labeling observation → inference → recommendation.
- `/home/node/.openclaw/workspace/knowledge/garmin/data-model.md` — the `gcoach`
  envelope, the §7.3 Plan / §7.5 Workout objects, the reconcile diff shape, and
  read-before-overwrite.
- For error handling read
  `/home/node/.openclaw/workspace/knowledge/garmin/resilience.md`.

## When to use

- "Review my week." / "How did this week go versus the plan?"
- "Weekly check-in." / "Let's look back at the week."
- "Plan my next week." / "Set up next week based on how this one went."
- "Did I hit my sessions this week, and what should I change for next week?"

## NOT this skill

- **Today's readiness / should I change TODAY's workout** → `garmin-daily-readiness`.
  That is the single-DAY go/no-go + today's adaptation. We own the WHOLE week.
- **Analyze my last run / how was that workout** → `garmin-debrief` (one activity).
- **Am I overtraining / multi-week load trend / ACWR** → `garmin-load`.
- **Build my 12-week / periodized plan from scratch** → `garmin-plan-designer`.
  That DESIGNS the macro block; we review one week of an EXISTING plan and adjust
  the next.
- **Actually put a workout on the Garmin calendar** → `garmin-workout-builder`
  (after the user approves the next-week draft here).

## Routing Pseudocode

```text
if (user wants a WEEKLY review and/or to plan NEXT week)
    -> THIS skill.
    -> 1. Find the active plan: memory/garmin/plans/ (gcoach plan list). If none,
          you can still review completed-vs-nothing, but say there is no plan to
          reconcile against and offer garmin-plan-designer.
    -> 2. RECONCILE the past week (read-only, no write):
          gcoach plan reconcile --plan <id> --start <week_start> --end <week_end>
          -> per-day planned / scheduled / completed / matched / missed + adherence
    -> 3. CONTEXT: pull readiness + load for the week to explain misses/fatigue:
          gcoach readiness today  (recent readiness trend / today)
          gcoach load summary / acwr  (weekly volume, ACWR, ramp)  [garmin-load lens]
    -> 4. SUMMARIZE wins / misses / reasons (observation -> inference).
    -> 5. DECIDE next-week direction: deload / hold / progress / target change,
          honoring conservative progression + the plan's down-week schedule.
    -> 6. PREPARE next week as a DRAFT microcycle: draft each session via
          gcoach workout build --save --plan <id> (NO Garmin write). For run
          paces, the numbers come from daniels-running-planner.
    -> 7. To actually SCHEDULE next week on Garmin, hand to garmin-workout-builder
          (its gated preview -> explicit approval -> confirm). Ask, never apply.

else if (today's readiness / adapt only today)   -> garmin-daily-readiness
else if (one completed workout)                  -> garmin-debrief
else if (multi-week load / overtraining)         -> garmin-load
else if (design the whole plan from scratch)     -> garmin-plan-designer
else if (put a workout on the calendar)          -> garmin-workout-builder

after any gcoach call -> parse `ok`; on ok:false follow resilience.md
```

## The S26 method — weekly review & reconciliation

1. **Planned vs completed (the core).** Run `gcoach plan reconcile --plan <id>
   --start <week_start> --end <week_end>` (READ-ONLY — reads Garmin scheduled +
   completed activities, writes nothing). It returns, per day in the window,
   `planned[] / scheduled[] / completed[] / matched[] / missed[]` plus
   `totals` and `adherence_to_date`. `missed` is only set for PAST days; future
   planned days are upcoming, not missed. Coach-scheduled calendar entries are
   usually absent unless `garmin-workout-builder` previously put them there —
   that is expected; reconcile still scores completed vs planned.
2. **Wins / misses / reasons.** From the diff: which key sessions landed (wins),
   which were missed or downgraded (misses), and WHY — cross-reference the week's
   **readiness** (`gcoach readiness`) and **load** (the garmin-load lens: weekly
   volume, ACWR, ramp, monotony) to attribute misses to fatigue, illness, low
   readiness, or life/schedule. Label observation → inference; don't guess a
   reason you can't support from the data.
3. **Next-week direction.** Decide one of: **deload** (high fatigue / overreach /
   the plan's scheduled down week — cut volume ~30-40%, keep a little intensity),
   **hold**, **progress** (only within conservative limits, ~≤10% weekly volume
   jump, and only if adherence + readiness support it), or flag a **target /
   timeline change** (race moved, or progress far off trajectory →
   garmin-plan-designer to re-scaffold + `plan version`).
4. **Prepare next week (DRAFT).** Lay out next week's microcycle as concrete
   sessions honoring the plan's hard constraints + ≥1 rest day + no back-to-back
   quality; draft each via `gcoach workout build --save --plan <id>` (filed as a
   §7.5 draft, garmin ids null, `approval_status:draft`). For run paces, consult
   daniels-running-planner. **No Garmin write here.**
5. **Write-after-approval.** To actually schedule next week onto Garmin, hand to
   `garmin-workout-builder`, which runs the gated preview → QUOTE → explicit
   per-action approval → `--confirm` (+ echo for destructive). You describe the
   intended schedule; the builder owns the write loop and never auto-confirms.

## Canonical Params

- `plan reconcile --plan <id> --start DATE --end DATE` — READ-ONLY planned-vs-
  scheduled-vs-completed-vs-missed diff over the window + `adherence_to_date`.
  Reads Garmin (scheduled workouts + completed activities) under the sweep
  abort/degrade contract; writes nothing local or remote. The core of this skill.
- `plan list` / `plan show <id>` — find / inspect the active plan.
- `plan version <id>` — snapshot before a major re-design (e.g. a target change).
- `readiness today [--date ...]` — readiness context for explaining misses.
- `workout build --save --plan <id> --spec <spec.json>` — draft a next-week
  session under the plan (OFFLINE; no Garmin write).

## Representative Calls

```bash
# 1) Find the active plan
gcoach plan list

# 2) Reconcile the past week (READ-ONLY — no Garmin write)
gcoach plan reconcile --plan plan-run-20260920 --start 2026-05-25 --end 2026-05-31

# 3) Readiness context for the week (explaining misses / fatigue)
gcoach readiness today

# 4) Draft next week's sessions under the plan (OFFLINE; no write)
gcoach workout build --save --plan plan-run-20260920 --spec /tmp/wk_next_long.json

# 5) Snapshot before a major re-design (target/timeline change)
gcoach plan version plan-run-20260920
```

## Workflow Checklist

1. Find the active plan (`gcoach plan list`). If there is none, say so and offer
   `garmin-plan-designer`; you can still summarize completed activities but there
   is nothing to reconcile against.
2. Resolve the week window (athlete tz). `gcoach plan reconcile --plan <id>
   --start <week_start> --end <week_end>`. Parse `ok`; on `ok:false` follow
   resilience.md (`auth` → garmin-session; `rate_limit` → STOP + report).
3. Read `totals`, `adherence_to_date`, and the per-day `matched` / `missed` to
   build the **wins / misses** list. Pull readiness + load context to attribute
   **reasons** — label observation → inference, no false precision.
4. Decide the **next-week direction**: deload / hold / progress / target change,
   honoring conservative progression and the plan's down-week schedule.
5. Prepare **next week** as a DRAFT microcycle via `gcoach workout build --save
   --plan <id>` (no Garmin write). For run paces, consult daniels-running-planner.
6. Present the review (short answer first: did the week go well, what's next) +
   the next-week draft. To SCHEDULE it, hand to `garmin-workout-builder` for the
   gated approval flow. Snapshot with `plan version` before a major re-design.

## Guardrails

- **NO Garmin writes here.** `plan reconcile` only READS; drafting next week
  writes only local plan memory. Scheduling onto Garmin is
  `garmin-workout-builder`'s job after explicit per-action user approval — NEVER
  auto-confirm, and never present a weekly review as standing approval to write.
- **Conservative progression.** Progress next week only within ~≤10% weekly
  volume jump and only when adherence + readiness support it; honor the plan's
  scheduled down weeks and keep ≥1 rest day, no back-to-back quality.
- **Don't fabricate reasons.** Attribute misses only to what the readiness/load
  data supports; otherwise ask the user.
- **Stay in your lane.** Today's readiness/adaptation → garmin-daily-readiness.
  One workout debrief → garmin-debrief. Multi-week load → garmin-load. Designing
  the whole periodized plan → garmin-plan-designer. Putting a workout on the
  calendar → garmin-workout-builder.
- **Coach, not doctor.** No diagnosis from the metrics; surface medical-flag
  patterns (per resilience/medical guardrails) for the user to act on.
- Reproducibility: `plan version` before a major re-design so history is
  recoverable. Never print tokens or full PII.
