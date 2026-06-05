---
name: garmin-raw-extension
description: LAST-RESORT catch-all that reaches Garmin Connect data the typed coaching skills do NOT cover — a raw REST/GraphQL read, a raw file EXPORT (download the original FIT/TCX/GPX of an activity), or a server-side data RELOAD. Use ONLY when NO typed skill and NO existing gcoach command covers the ask. The ONE positive trigger is an athlete asking for a Garmin metric/field/export/reload that nothing else surfaces, e.g. "download/export the original FIT file of my last run", "give me the raw <obscure Garmin field> for <date>", "trigger/force a Garmin data reload for today", "hit this exact Garmin endpoint". Raw data is LOWER confidence (unvalidated) until a shape check passes, and this skill NEVER performs an undocumented write (proposal-only, never executed). Do NOT use for ANY ask a typed skill owns — if ANY typed skill fits, DEFER to it. Do NOT use for: login/connection status (garmin-session); profile/units/timezone (garmin-profile); athlete baseline/fitness summary (garmin-baseline); how-should-I-train-today / readiness / recovered-for-intervals (garmin-daily-readiness); sleep/HRV/recovery lately (garmin-sleep-recovery); overtraining / load / ACWR / ramp (garmin-load); analyze ONE workout / did-I-hit-my-splits (garmin-debrief); months-arc progress / PRs / badges / fitness trend (garmin-progress); race time/prediction/pacing (garmin-race-strategy); injury/health-flag/BP/chest-pain triage (garmin-health-monitor); set a goal / is-it-feasible (garmin-goal-intake); design a periodized plan / blocks (garmin-plan-designer); compile/upload/schedule a workout to the calendar (garmin-workout-builder); weekly planned-vs-completed review (garmin-weekly-review); log/edit weight, hydration, body-comp, BP (garmin-body-metrics); rename/retype/create/delete an activity (garmin-activity-steward); attach/detach/default gear (garmin-gear-manager); what-may-the-coach-do permissions (garmin-consent); DESIGN paces/workouts/training plan (daniels-running-planner). For ANY of those, this skill is the WRONG choice — a typed skill or daniels owns it.
metadata: {"clawdbot":{"emoji":"🧩","requires":{"bins":["gcoach"]}}}
---

# Garmin Raw Endpoint & GraphQL Extension (S31)

The **last-resort catch-all**. It exists for ONE job: reach Garmin data, exports,
or a reload that **no typed coaching skill and no existing `gcoach` command
covers**. It is biased to NOT fire — a false-positive (stealing a typed skill's
ask) is far worse than a false-negative (you simply route to the typed skill).

## FIRST instruction — defer

**If ANY typed skill fits the ask, DEFER to it. Do not select this skill.**
Walk the typed roster below; only if NONE matches AND the ask is genuinely
uncovered Garmin data / a file export / a reload, use `gcoach raw`.

## Must Read First

- `/home/node/.openclaw/workspace/knowledge/garmin/raw-extension.md` — the
  confidence rubric, the validation protocol, the known-useful-uncovered-endpoint
  table, the typed-wrapper proposal format, and the write-guardrail.
- `/home/node/.openclaw/workspace/knowledge/garmin/explanation.md` —
  observation → inference → recommendation; label raw data's confidence.
- `/home/node/.openclaw/workspace/knowledge/garmin/resilience.md` —
  "unavailable is not normal"; a raw read that returns null is reported, not
  invented.

## The ONE positive trigger

Use this skill **only** when the ask is for something genuinely uncovered:

- **Raw data read:** an athlete wants a Garmin metric/field that NO typed skill
  surfaces (`gcoach raw get <path>` / `raw webproxy <path>` / `raw graphql`).
- **File export:** "download / export the **original FIT/TCX/GPX file** of my
  last run / activity X" → `gcoach activity export <id>` (the promoted typed
  wrapper) or `gcoach raw download /download-service/files/activity/<id>`.
- **Data reload:** "force / trigger a Garmin **data reload** for today" →
  `gcoach raw reload <date>` (idempotent server-side recompute; writes no data).

## NOT this skill — DEFER to the owner

Every one of these is owned by a typed skill (or daniels). If the ask matches,
this skill is the WRONG choice:

| Ask | Owner |
|---|---|
| login / "is my Garmin connected" | **garmin-session** |
| profile / units / timezone | **garmin-profile** |
| athlete baseline / current fitness summary | **garmin-baseline** |
| "how should I train today" / readiness / recovered for intervals | **garmin-daily-readiness** |
| "how did I sleep" / HRV / recovery lately | **garmin-sleep-recovery** |
| overtraining / training load / ACWR / ramping too fast | **garmin-load** |
| "analyze my last run" / "did I hit my splits" | **garmin-debrief** |
| months-arc progress / PRs / badges / fitness trend | **garmin-progress** |
| race time / prediction / how to pace a race | **garmin-race-strategy** |
| injury / health flag / blood pressure / chest pain | **garmin-health-monitor** |
| set a goal / is my goal feasible | **garmin-goal-intake** |
| design a periodized plan / training blocks | **garmin-plan-designer** |
| compile / upload / schedule a workout to the calendar | **garmin-workout-builder** |
| weekly planned-vs-completed review | **garmin-weekly-review** |
| log / edit weight, hydration, body composition, BP | **garmin-body-metrics** |
| rename / retype / create / delete an activity | **garmin-activity-steward** |
| attach / detach / set-default gear | **garmin-gear-manager** |
| what may the coach do / permissions | **garmin-consent** |
| design paces / workouts / a training plan | **daniels-running-planner** |

If you are even slightly unsure whether a typed skill covers it, **pick the
typed skill**, not this one.

## Confidence — surface it honestly

Every raw read carries a `confidence` in its envelope `data`:

- `unvalidated` — the DEFAULT for any fresh raw read. Say so: *"this is raw,
  unvalidated Garmin data — treat it as provisional."* Never present an
  unvalidated raw number as an established coaching fact.
- `validated` — only after `gcoach raw validate` passed a vetted shape
  (`validated_against` names it). You may rely on it with the shape's caveats.
- `promoted` — a hand-written, unit-tested typed command exists (e.g.
  `gcoach activity export`). Highest confidence.

NEVER state a confidence the validator did not grant. An unknown path also
yields a `warnings:["undocumented path-root …"]` — relay it.

## Writes — proposal-only, NEVER executed

This skill performs **no** undocumented write. If a user asks to write to an
uncovered endpoint, you may DRAFT a proposal with `gcoach raw propose-write
--method … --path … --rollback-plan …` (which **requires** an explicit rollback
plan, hits consent `raw_write=deny`, and whose confirm branch is **hard-stubbed
to refuse** in this phase). You SHOW the proposal and STOP. You never run a raw
write. A documented endpoint write goes through its typed skill's gated flow
(e.g. body-metrics, activity-steward, workout-builder) — not here.

## Workflow

1. **Defer check** — does a typed skill own this? If yes, STOP and route there.
2. **Reach** — `gcoach raw get|webproxy|download|graphql|reload` for the
   uncovered ask (GET-locked; graphql query-only; download `--out` outside the
   memory tree).
3. **Surface confidence** — report the `confidence` label + any warnings; lead
   with the honest caveat for `unvalidated`.
4. **Validate (optional)** — if the read will inform a coaching decision, run
   `gcoach raw validate` against a vetted shape and re-report.
5. **Propose, don't promote** — if an endpoint becomes important, DRAFT a
   typed-wrapper proposal (`raw proposals`); promotion is a deliberate developer
   action, not an autonomous one.
