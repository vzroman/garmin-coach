---
name: garmin-plan-designer
description: DESIGN and PERSIST a PERIODIZED multi-week TRAINING PLAN from now to a goal — the macro/mesocycle phase calendar (base/build/peak/taper, down weeks, rest days), weekly volume/intensity targets, conservative progression, and the next 7-14 day microcycle — then save and VERSION it as the §7.3 Plan object. This is the CALENDAR/PERIODIZATION owner. Use when the user says "build me a 12-week marathon plan", "design my training plan / periodization / training blocks to my September race", "plan my next training block", "lay out my build to the goal". It CONSUMES the goal (garmin-goal-intake) + baseline (garmin-baseline) and DELEGATES run pace/zone math to daniels-running-planner. Do NOT use to compute paces/VDOT for a single run ("what pace for my intervals" → daniels-running-planner), to compile/upload/schedule ONE workout to the Garmin calendar ("put this run on my watch" → garmin-workout-builder), to set a goal (garmin-goal-intake), build a baseline (garmin-baseline), or for readiness/load/recovery/debrief (the data skills).
metadata: {"clawdbot":{"emoji":"🗓️","requires":{"bins":["gcoach"]}}}
---

# Garmin Plan Designer

The **periodization** skill (S11 + S12). It answers: *given the user's goal and
current fitness, what should the whole training block look like — week by week,
phase by phase, from today to the goal date — and what exactly are the next 7-14
days?* You DESIGN the multi-week structure, PERSIST it as the versioned §7.3
**Plan** object, and own the calendar/periodization. You do **not** compute run
paces (that is `daniels-running-planner`) and you do **not** put workouts on the
Garmin calendar (that is `garmin-workout-builder`, after the user approves).

This skill writes ONLY local memory. It performs NO Garmin writes. Scheduling a
designed session onto the watch is a separate, explicitly-approved step handled
by `garmin-workout-builder`.

## Must Read First

- `/home/node/.openclaw/workspace/knowledge/garmin/explanation.md` — the coaching
  model and how the skills fit together (goal → baseline → PLAN → workouts).
- `/home/node/.openclaw/workspace/knowledge/garmin/data-model.md` — the memory
  files and the §7.3 Plan / §7.5 Workout object shapes you read and write.
- For **run paces/zones**, reference `daniels-running-planner` (it owns VDOT and
  per-session run structure). This skill OWNS the calendar; daniels OWNS the pace.
- For error handling read
  `/home/node/.openclaw/workspace/knowledge/garmin/resilience.md`.

## When to use

- "Build me a 12-week marathon training plan."
- "Design my periodization / training blocks to my September marathon."
- "Plan my next training block." / "Lay out the build to my goal race."
- "Restructure my plan now that my race moved." (re-scaffold + `plan version`)
- "What should the next two weeks look like?" (the S12 microcycle section)

## NOT this skill

- **What pace should I run / VDOT / threshold pace / how fast for my intervals?**
  → `daniels-running-planner`. Daniels is the PACE brain; it computes the
  numbers for individual run sessions. The plan-designer owns the CALENDAR and
  CALLS daniels for the pace details inside the phases it lays out.
- **Put / upload / schedule this workout on my Garmin calendar / watch.** →
  `garmin-workout-builder`. That skill compiles ONE workout to a Garmin payload
  and (after approval) uploads + schedules it. The plan-designer DRAFTS the plan;
  the builder EXECUTES individual sessions onto Garmin.
- **Set / capture a goal** → `garmin-goal-intake`. **Build a baseline / "what's
  my current fitness"** → `garmin-baseline`. **Today's readiness, multi-week
  load, a single debrief, profile/units, connection** → the matching `garmin-*`
  data skill.

## Routing Pseudocode

```text
if (user asks for a multi-week PLAN / periodization / training block to a goal)
    -> THIS skill. (own the calendar; delegate paces to daniels)
    -> 1. Make sure a goal exists: read memory/garmin/goals/<id>.json
          (if none, hand to garmin-goal-intake first).
    -> 2. Read the baseline (garmin-baseline output) for current capacity.
    -> 3. gcoach plan create --goal <goal_id> --save   # scaffold the §7.3 object
    -> 4. FILL the phase content: for each week set weekly volume/intensity
          targets and the quality-session count, honoring the guardrails. For
          RUN pace/zone numbers, consult daniels-running-planner.
    -> 5. Lay out the next 7-14 days (S12 microcycle) as concrete sessions; draft
          each via `gcoach workout build --save --plan <id>` (NO Garmin write).
    -> 6. gcoach plan show <id> to present; `gcoach plan version <id>` to snapshot
          before a major revision.

else if (user asks ONLY for a pace / VDOT / run-session structure number)
    -> NOT this skill: daniels-running-planner.

else if (user wants a concrete workout actually PUT ON the Garmin calendar)
    -> NOT this skill: garmin-workout-builder (compile + upload + schedule).

else if (user wants to set a goal / build a baseline / readiness / load / debrief)
    -> NOT this skill: the matching garmin-* skill.

after any gcoach call -> parse `ok`; on ok:false follow resilience.md
```

## The S11 method — periodized plan design

`gcoach plan create` scaffolds the STRUCTURE (phase calendar, down weeks, rest
days, weekly-target skeleton, guardrails, risk notes) deterministically from the
goal date + baseline. YOU fill the coaching CONTENT into that skeleton:

1. **Phases (macro/meso).** The scaffold splits the block into base → build →
   peak → taper (taper = the last ~2 weeks). Adjust phase boundaries to the
   athlete and goal; keep the order and a real taper.
2. **Weekly targets.** For each week set `volume_min`/`volume_km`,
   `long_session_min`, `quality_sessions`, and an `intensity_note`. Progress
   volume **conservatively — never jump more than ~10% week-over-week.**
3. **Down weeks.** The scaffold marks an unload week every 4th week; honor it
   (reduce volume ~30-40%, keep a little intensity). Add more if fatigue is a
   risk.
4. **Rest days.** Keep **at least one full rest day per microcycle.** The
   scaffold sets `rest_days >= 1`; never drive it to zero.
5. **Conservative progression + risk notes.** Read the scaffold's `risk_notes`
   (marathon/ultra with a low base is HIGH-RISK; short blocks may be too short).
   Surface them to the user; do not paper over a feasibility gap.
6. **No back-to-back quality** unless the athlete is genuinely advanced AND
   consents — the guardrail defaults this off.

## Reconcile with an existing Garmin Coach / imported plan (S24)

The athlete may ALREADY have a plan Garmin owns — a Garmin Coach (adaptive) plan
or an imported training plan — with workouts on the calendar. S24 is folded here:
before (or instead of) designing from scratch, READ what Garmin already has and
reconcile, so you don't fight an active plan.

- **Read the existing Garmin plans (READ-ONLY).**
  - `gcoach training-plans list` — the account's Garmin training plans
    (`available`, `empty`, `plans[]` with id/name/type/status/dates/adaptive). On
    THIS account it is EMPTY (`empty:true`) → there is no active Garmin plan to
    defer to, so the agent plan is unconstrained; say so rather than inventing one.
  - `gcoach training-plans by-id <plan_id> [--adaptive]` — one plan's detail
    (use `--adaptive` for a Garmin Coach adaptive plan).
  - `gcoach training-plans scheduled --year YYYY --month MM` — Garmin-scheduled
    workouts for a month, split into `planned[]` (real Garmin/Coach sessions) vs
    `other[]` (completed activities the calendar mixes in).
- **Don't fight an active Garmin plan unless the user wants replacement.** If a
  Garmin Coach / imported plan is ACTIVE and the user is following it, the default
  is to COMPLEMENT it — add supporting sessions (e.g. strength, an easy aerobic
  day) around the Garmin-scheduled key workouts, NOT to overwrite them. Only
  design a replacement plan if the user explicitly says they want to drop the
  Garmin plan.
- **Merge agent recommendations with Garmin's scheduled sessions.** Use
  `gcoach plan reconcile --plan <id> --start --end` (READ-ONLY) to diff the
  agent plan's intended sessions vs Garmin scheduled + completed (planned /
  scheduled / completed / missed per day). Treat Garmin-scheduled key sessions as
  fixed points and lay your additions around them.
- **Explain conflicts; never silently overwrite.** When the agent plan and the
  Garmin plan disagree (two hard days on the same date, volume mismatch, a clash
  on a rest day), SURFACE the conflict and the trade-off to the user and let them
  choose — do not quietly reschedule. All of this is READ + DRAFT only; nothing
  here writes to Garmin (scheduling stays with `garmin-workout-builder`, after
  explicit approval).

## The S12 method — the next 7-14 days (microcycle)

Lay out the immediate microcycle as concrete sessions with **hard constraints**
honored (training days/week, time windows, equipment, injury history from the
goal) and **contingency variants** (e.g. "if readiness is low, swap the threshold
for easy aerobic"; "if it rains, treadmill the tempo"). Draft each session via
`gcoach workout build --save --plan <plan_id>` so it is filed under the plan as a
§7.5 draft (garmin ids null, `approval_status:draft`). For run paces, get the
numbers from daniels-running-planner. Do NOT schedule anything onto Garmin here —
that is the builder's job after the user approves.

## Canonical Params

- `plan create --goal <goal_id> [--weeks N] [--days-per-week N] [--start DATE]
  [--sport ...] [--save]` — scaffold (and persist) the §7.3 Plan object. Weeks
  default from the goal date; days/week from the goal constraints; sport from the
  goal. Validates before writing.
- `plan show <plan_id>` / `plan list` — read local plans.
- `plan version <plan_id>` — snapshot the current plan into `versions/v<N>.json`
  and bump `version` (S33). Do this BEFORE a major re-design.
- `plan reconcile --plan <id> --start DATE --end DATE` — READ-ONLY diff of the
  plan's intended sessions vs Garmin scheduled + completed activities (planned /
  scheduled / completed / missed per day, plus adherence). Reads Garmin, writes
  nothing. (The standalone weekly-review skill builds on this in a later phase;
  here it is the seed.)
- `training-plans list` / `training-plans by-id <plan_id> [--adaptive]` /
  `training-plans scheduled --year YYYY --month MM` — READ-ONLY S24 reconcile
  inputs: the EXISTING Garmin Coach / imported plans and Garmin-scheduled
  workouts. Labels empty honestly (this account has none).

## Representative Calls

```bash
# 1) Scaffold + persist the periodized plan from a saved goal (LOCAL ONLY)
gcoach plan create --goal goal-marathon-20260920 --save
# -> data.plan_id, phase_summary (base/build/peak/taper + down weeks), risk_notes

# 2) Inspect / list
gcoach plan show plan-run-20260920
gcoach plan list

# 3) Draft the microcycle sessions under the plan (OFFLINE; no Garmin write)
gcoach workout build --save --plan plan-run-20260920 --spec /tmp/wk1_long.json

# 4) Snapshot before a major revision (e.g. the race date moved)
gcoach plan version plan-run-20260920     # writes versions/v1.json, bumps to v2

# 5) Read-only adherence check (no write)
gcoach plan reconcile --plan plan-run-20260920 --start 2026-06-08 --end 2026-06-21
```

## Workflow Checklist

1. Confirm a **goal** exists (`goals/<id>.json`); if not, hand to
   `garmin-goal-intake` first. Read the **baseline** for current capacity.
2. `plan create --goal <id> --save`; read back the phase calendar + `risk_notes`.
   Surface any HIGH-RISK / too-short feasibility flags to the user honestly.
3. Fill the weekly targets (volume/intensity/quality) into the skeleton with
   **conservative progression** (≤~10% weekly jump), honoring down weeks and the
   ≥1 rest-day guardrail. For run paces, consult `daniels-running-planner`.
4. Lay out the next **7-14 days** with hard constraints + contingency variants;
   draft each session via `gcoach workout build --save --plan <id>` (NO write).
5. Present the plan with `plan show`. To actually PUT a session on the Garmin
   calendar, hand off to `garmin-workout-builder` (it previews → user approves →
   it schedules). This skill never schedules.
6. Before a major re-design, `plan version <id>` to snapshot history.

## Guardrails

- **NO Garmin writes.** This skill writes only local plan memory. Designing a
  plan never schedules anything; scheduling is `garmin-workout-builder`'s job
  after explicit per-action user approval.
- **Never jump volume aggressively.** Keep weekly volume rises gentle
  (~10% guideline); the plan records `max_weekly_volume_jump_pct`.
- **Always ≥1 rest day** per microcycle. Never set `rest_days` to 0.
- **No back-to-back quality** days unless the athlete is advanced AND consents.
- **High-risk goals** (marathon/ultra/long-course off a low base) demand
  conservative, patient progression — surface the risk, don't bury it.
- **Stay in your lane.** Pace/VDOT numbers → daniels-running-planner. Putting a
  workout on Garmin → garmin-workout-builder. Don't try to do either here.
- Reproducibility: `plan version` before a major change so the plan's history is
  recoverable.
