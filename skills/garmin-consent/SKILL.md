---
name: garmin-consent
description: Show and manage what the Garmin coach is ALLOWED to do automatically — the write-permission matrix (schedule, upload, unschedule, delete), quiet hours, and the automatic-writes policy. Use when the user asks "what can the coach do automatically", "what is the coach allowed to do", wants to set or change permissions for scheduling/uploading workouts, or wants to turn automatic writes on/off. Do NOT use to actually build, upload, or schedule a workout (→ garmin-workout-builder) or for data/readiness/load/recovery questions (→ the data skills).
metadata: {"clawdbot":{"emoji":"🔒","requires":{"bins":["gcoach"]}}}
---

# Garmin Consent

Owns the **write-permission policy** for the Garmin coach: which mutating
actions the coach may take, whether each needs to ask first, quiet hours, and
the master automatic-writes switch. This skill VIEWS and EDITS the policy — it
does not itself build, upload, schedule, or delete anything.

## Must Read First

Read `/home/node/.openclaw/workspace/knowledge/garmin/consent-and-writes.md` —
it defines the action classes, the allow/ask/deny semantics, the destructive
rule (echo code), and the preview→confirm flow every write skill must follow.
For error handling read
`/home/node/.openclaw/workspace/knowledge/garmin/resilience.md`.

## When to use

- "What is the coach allowed to do automatically?" / "what can you change on my
  Garmin without asking?"
- "Let me set/change permissions for scheduling workouts" / "ask me before
  uploading workouts" / "you can schedule workouts but always confirm first".
- "Turn off automatic writes" / "set quiet hours so you don't change things at
  night".

## NOT this skill

- "Build / schedule / upload / delete a workout" (actually performing the
  write) → `garmin-workout-builder`.
- "How should I train today?" / readiness / recovery / HRV / sleep →
  `garmin-daily-readiness`.
- Training load / ACWR → `garmin-load`. Build a plan → `garmin-plan-designer` /
  `daniels-running-planner`. Connection/login → `garmin-session`.

## Routing Pseudocode

```text
if (user asks what the coach may do automatically / the permission policy)
    -> gcoach consent show ; explain the matrix + that nothing writes silently

else if (user wants to set/change a permission for an action)
    -> gcoach consent set <action> allow|deny|ask
       (actions: schedule_workout | unschedule_workout | upload_workout |
                 delete_workout | apply_window)

else if (user asks "will the coach do X automatically right now")
    -> gcoach consent check <action> [--at <iso>]   (effective decision)

else if (user wants quiet hours)
    -> gcoach consent quiet-hours set --tz <IANA> --start HH:MM --end HH:MM
       (or `quiet-hours show`)

else if (user wants to actually build/schedule/upload/delete a workout)
    -> NOT this skill -> garmin-workout-builder

after any gcoach call -> parse `ok`; on ok:false follow resilience.md
```

## Representative Calls

```bash
# Show the full write-permission matrix (defaults: writes=ask; data/gear/bp/weigh-in=deny)
gcoach consent show

# Ask before scheduling workouts (preview + confirm each time)
gcoach consent set schedule_workout ask

# The effective decision the gate will apply right now (incl. quiet hours + destructive)
gcoach consent check schedule_workout

# Quiet hours in the athlete's timezone (allow downgraded to ask inside the window)
gcoach consent quiet-hours set --tz Asia/Aqtobe --start 22:00 --end 07:00
gcoach consent quiet-hours show

# Back to safe defaults
gcoach consent reset
```

All commands emit the JSON envelope. `consent show`/`check` are `source:
"local"` (no Garmin call).

## Workflow Checklist

1. For "what can you do automatically": run `gcoach consent show`. State plainly
   that **nothing is written silently** — every write needs a preview the user
   approves, destructive actions need an echoed code, and
   `automatic_writes_enabled` is false.
2. For a permission change: confirm the action + target decision with the user,
   then `gcoach consent set <action> <allow|deny|ask>`. Echo back the new state.
3. For "will you do X now": `gcoach consent check <action>` and report
   `decision` / `requires_confirm` / `requires_echo` / `in_quiet_hours`.
4. Give a short direct answer first; detail second.

## Guardrails

- **Never grant write-automatic.** There is no silent-write path; do not imply
  one exists. `allow` still requires a per-action confirm token.
- **Never let `allow` skip approval for a destructive action.** `delete_workout`
  / `unschedule_workout` always need per-action approval + an echo code, no
  matter the matrix.
- Approval of one action is NOT approval of future actions — re-preview each.
- This skill changes POLICY only. To actually perform a write, hand off to
  `garmin-workout-builder`, which drives the preview→confirm gate.
- Never print or store confirm tokens.
