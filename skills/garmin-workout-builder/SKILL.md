---
name: garmin-workout-builder
description: COMPILE a coaching intent into a Garmin-valid structured workout for ANY sport — running, cycling (incl. FTP/power-based), swimming, walking, hiking, fitness-equipment, multi-sport, and strength/mobility sessions — AND (after explicit approval) upload it to Garmin and put it on the Garmin calendar. Use when the user says "build a workout / session for [sport] and add it to my Garmin", "build me a cycling FTP interval workout", "put an easy run on my calendar", "add a strength session to my week", "schedule tomorrow's intervals on my watch", "upload this session to Garmin". Do NOT use to DESIGN run paces ("what pace for my intervals / threshold / my easy pace" → daniels-running-planner) or to periodize a multi-week training block (→ garmin-plan-designer), to set write permissions (→ garmin-consent), or for readiness/load/recovery/debrief questions (→ the data skills).
metadata: {"clawdbot":{"emoji":"🏗️","requires":{"bins":["gcoach"]}}}
---

# Garmin Workout Builder

Turns a concrete coaching intent (sport, steps, targets, date) into a
**Garmin-valid structured workout payload**, then — and only after the user
explicitly approves a quoted preview — **uploads** it as a template and
**schedules** it on the Garmin calendar. This skill OWNS the compile→upload→
schedule write loop (S13 build + S14 write). It does not design the training
itself: paces, periodization, and "what workout should I do" are upstream.

## Must Read First

Read these before doing anything that changes the user's Garmin account:

- `/home/node/.openclaw/workspace/knowledge/garmin/workout-payloads.md` — the
  typed-vs-raw payload model, step/target builders, sport quirks (swimming
  sportTypeId=4; multisport/fitness → raw), deterministic naming + the
  optional `[COACH-TEST]` tag (only for synthetic test builds), and the validation rules.
- `/home/node/.openclaw/workspace/knowledge/garmin/consent-and-writes.md` — the
  consent matrix and the MANDATORY preview→confirm(+echo) gate flow.
- `/home/node/.openclaw/workspace/knowledge/garmin/audit-and-reproducibility.md`
  — every write is audited with its Garmin IDs + an undo hint; how to query it.

- `/home/node/.openclaw/workspace/knowledge/garmin/strength-mobility.md` — S36
  strength/mobility programming heuristics (1-2 sessions/week placement,
  conservative sets/reps/progression, peak/race/illness adjustments, the
  complementary-not-hidden-load guardrail, the no-rehab→clinician boundary, and
  low-impact aerobic alternatives). Read before drafting any strength/mobility
  session.

For error handling read
`/home/node/.openclaw/workspace/knowledge/garmin/resilience.md`.

## When to use

- "Build me an easy 40-minute run and add it to my Garmin calendar for Tuesday."
- "Put this interval session on my watch for tomorrow."
- "Upload this workout to Garmin." / "Schedule my long run for Saturday."
- "Take the workout you just designed and actually create + schedule it."

## NOT this skill

- DESIGN the workout/paces/periodization ("what should next week look like",
  "give me a marathon block", "what pace for my threshold reps") →
  `daniels-running-planner` (run paces/structure) or `garmin-plan-designer`
  (periodization/persistence). Hand the structure here once it's decided.
- Set/inspect write PERMISSIONS ("what can you change automatically", "ask me
  before scheduling") → `garmin-consent`.
- Readiness / load / recovery / debrief / profile / connection → the matching
  `garmin-*` data skill.

## CRITICAL workflow — preview, QUOTE, wait, then confirm

This is the safety contract. Violating it can write to the user's real account.

```text
1. BUILD     gcoach workout build --spec <spec.json>        (offline; no write)
2. VALIDATE  gcoach workout validate --spec <spec.json>     (offline; must be valid)
3. PREVIEW   gcoach workout upload --spec <spec.json> --preview
             gcoach workout schedule add --workout-id <id> --date <YYYY-MM-DD> --preview
             (a bare write with NO --preview/--confirm ALSO defaults to preview —
              it NEVER mutates — but pass --preview explicitly for clarity.)
4. QUOTE     Show the user the LITERAL preview: name, date, sport, duration,
             target(s), and the Garmin IDs (workoutId / scheduledWorkoutId).
             For a destructive remove, show the echo_code too.
5. WAIT      Get EXPLICIT user approval for THIS exact action. One approval is
             not standing approval. NEVER auto-confirm.
6. CONFIRM   Re-run the IDENTICAL command with --confirm <token>
             (+ --echo <code> for a destructive schedule remove).
```

NEVER run `--confirm` in the same turn you minted the token without the user
approving in between. If the user edits the workout or date, START OVER from
preview — the old token is invalidated by the gate.

## Routing Pseudocode

```text
if (the workout STRUCTURE is not yet decided — pace/steps/periodization)
    -> NOT this skill: hand to daniels-running-planner / garmin-plan-designer
       to design it, THEN come back here to compile+write.

else if (user wants to create + put a concrete workout on Garmin)
    -> write the intent spec (sport, steps, end/target, is_test_artifact, date)
    -> gcoach workout build  --spec spec.json     # compile + inspect
    -> gcoach workout validate --spec spec.json    # must be valid:true
    -> gcoach workout upload --spec spec.json --preview   # QUOTE summary+token
    -> [user approves] gcoach workout upload --spec spec.json --confirm <tok>
       -> capture workoutId
    -> gcoach workout schedule add --workout-id <id> --date <date> --preview
       # QUOTE name+date+sport+workoutId+token
    -> [user approves] gcoach workout schedule add --workout-id <id> \
           --date <date> --confirm <tok>           # capture scheduledWorkoutId

else if (user wants to REMOVE a coach-scheduled entry)
    -> gcoach workout schedule remove --scheduled-id <scheduledWorkoutId> --preview
       # DESTRUCTIVE: QUOTE the resolved name+date + echo_code
    -> [user approves + repeats echo] gcoach workout schedule remove \
           --scheduled-id <id> --confirm <tok> --echo <code>

else if (user asks what is already on the calendar)
    -> gcoach workout schedule list --start <date> --end <date>   (read-only)

after any gcoach call -> parse `ok`; on ok:false follow resilience.md
```

## Representative Calls

```bash
# 1) Compile + validate the intent (OFFLINE — no Garmin write)
gcoach workout build    --spec /tmp/easy40.json
gcoach workout validate --spec /tmp/easy40.json     # require data.valid == true

# 2) Upload the template (non-destructive; preview -> QUOTE -> confirm)
gcoach workout upload --spec /tmp/easy40.json --preview
gcoach workout upload --spec /tmp/easy40.json --confirm <TOKEN>   # -> data.workoutId

# 3) Schedule it on a date (non-destructive; preview -> QUOTE -> confirm)
gcoach workout schedule add --workout-id <ID> --date <YYYY-MM-DD> --preview
gcoach workout schedule add --workout-id <ID> --date <YYYY-MM-DD> --confirm <TOKEN>
# -> data.scheduledWorkoutId  (the CALENDAR-ENTRY id — different from workoutId)
# date is the REAL target date (today or future); past dates are refused.

# 4) See what is scheduled in a window (read-only; cross-month is merged)
gcoach workout schedule list --start <YYYY-MM-DD> --end <YYYY-MM-DD>

# 5) Remove a coach-scheduled entry (DESTRUCTIVE; preview -> QUOTE+echo -> confirm)
gcoach workout schedule remove --scheduled-id <SCHEDULED_ID> --preview
gcoach workout schedule remove --scheduled-id <SCHEDULED_ID> --confirm <TOKEN> --echo <CODE>

# 6) Multi-sport: read FTP + derive power zones, THEN build a cycling power workout
gcoach multisport ftp        # -> data.ftp_watts, data.power_zones[], data.is_stale
# (flag staleness to the user; then put the Z-range watts into the cycling spec)
gcoach workout build    --spec /tmp/ftp_4x5.json     # cycling, power.zone low/high watts
gcoach workout validate --spec /tmp/ftp_4x5.json     # require data.valid == true
```

Example cycling FTP spec (`ftp_4x5.json`) — Z4 watts come from `multisport ftp`
(FTP 216 W → Z4 197-227 W):

```json
{ "sport": "cycling", "name": "FTP 4x5min @ Z4",
  "steps": [
    {"type":"warmup","end":{"type":"time","value":600},"target":{"type":"power.zone","low":121,"high":162}},
    {"type":"repeat","iterations":4,"children":[
      {"type":"interval","end":{"type":"time","value":300},"target":{"type":"power.zone","low":197,"high":227}},
      {"type":"recovery","end":{"type":"time","value":180},"target":{"type":"no.target"}} ]},
    {"type":"cooldown","end":{"type":"time","value":600},"target":{"type":"no.target"}} ] }
```

Example strength circuit (`strength_a.json`) — modeled as `fitness_equipment`
timed work/rest (no rehab; complementary load):

```json
{ "sport": "fitness_equipment", "name": "Strength A - lower body",
  "steps": [
    {"type":"warmup","end":{"type":"time","value":300},"target":{"type":"no.target"}},
    {"type":"repeat","iterations":3,"children":[
      {"type":"interval","end":{"type":"time","value":60},"target":{"type":"no.target"}},
      {"type":"rest","end":{"type":"time","value":90},"target":{"type":"no.target"}} ]},
    {"type":"cooldown","end":{"type":"time","value":300},"target":{"type":"no.target"}} ] }
```

Example intent spec (`easy40.json`) — the skill reads athlete zones (LT HR/pace,
FTP) and fills concrete target numbers. Use a real workout name; the optional
`is_test_artifact:true` only tags a synthetic test build with a `[COACH-TEST]`
name prefix (not required for production writes):

```json
{ "sport": "running", "name": "Easy 40min",
  "steps": [
    {"type":"warmup","end":{"type":"time","value":300},"target":{"type":"heart.rate.zone","zone":2}},
    {"type":"interval","end":{"type":"time","value":2100},"target":{"type":"heart.rate.zone","zone":2}},
    {"type":"cooldown","end":{"type":"time","value":300},"target":{"type":"no.target"}} ] }
```

## Multi-Sport (S34)

This skill compiles drafts for EVERY sport, not just running. The intent spec's
`sport` selects the payload shape (`workout-payloads.md` §2): `running`,
`cycling`, `swimming`, `walking`, `hiking` use the typed models;
`fitness_equipment` and `multi_sport` use the raw dict path. The build / validate
/ upload / schedule loop and the SAME gate are identical for all of them — there
is **no separate write surface per sport**.

- **Cycling power workouts from FTP.** For power-based cycling, read the athlete's
  FTP and derive power zones with `gcoach multisport ftp`. It returns
  `data.ftp_watts`, the 7 Coggan `data.power_zones` (watt ranges per zone), and
  an `is_stale` flag. **If `is_stale` is true (or a warning says STALE), tell the
  user the FTP is old and the power targets are approximate** — offer a re-test.
  Put the derived watt ranges into the spec as `power.zone` targets with
  `low`/`high` watts (or a `zone` number). Example: 4×5 min @ Z4 on FTP 216 W →
  Z4 = 197-227 W. See "Representative Calls" below.
- **Swimming / walking / hiking / fitness-equipment.** Build drafts directly from
  the intent. Swimming uses `sportTypeId=4` (handled by the compiler — never set
  3). Walking/hiking accept pace (as a speed target) or HR-zone targets;
  fitness-equipment is a raw-dict draft for indoor bike/elliptical/rower/etc.
- **Multi-sport events** (brick / triathlon-style) use `sport: multi_sport`
  (raw path). Build per-discipline segments as steps; validate before any write.
- **Power time-in-zones for a completed ride** is a debrief read
  (`gcoach multisport power-zones <activity_id>`), handled by `garmin-debrief` —
  not a build.

## Strength & Mobility (S36)

Read `knowledge/garmin/strength-mobility.md` FIRST. Strength/mobility is FOLDED
here: you draft 1-2 *complementary* sessions a week for a healthy endurance
athlete. Key rules (full detail in the knowledge doc):

- **Placement.** 1-2 sessions/week, placed so they do NOT compromise the key
  quality run/ride or the long session — same day AFTER a hard session or on an
  easy day; avoid heavy lower-body the day before a key session; keep ≥1 true
  rest day. Trim to 1 light session in peak, drop heavy work in race week, skip
  strength first when ill/fatigued.
- **Conservative sets/reps/progression.** 2-4 sets, ~5-12 reps, reps-in-reserve
  (no failure in an endurance block); progress load slowly; track logged sets via
  `gcoach activity exercise-sets <id>` rather than inventing them.
- **Complementary, not hidden load (GUARDRAIL).** Make strength's cost visible —
  count it toward the week's stress, never turn an easy day into a de-facto hard
  day, and cut strength before cutting key endurance work when fatigue is high.
  Surface the trade-off to the user; do not bury it.
- **No rehab → clinician (BOUNDARY).** If the user describes pain, an injury, or
  asks for a rehabilitation/corrective protocol, DECLINE the prescription and
  refer to a clinician (physio/doctor). You may still offer gentle low-impact
  *aerobic* alternatives, but do not design rehab loading.
- **Low-impact alternatives.** For deload/cross-training, draft
  `fitness_equipment` (indoor bike/elliptical/rower) or `walking`/`hiking` — they
  substitute for, not add to, the day's endurance load.
- **Drafting a strength session.** Garmin has no sets/reps upload payload, so
  model the session as a `fitness_equipment` circuit: a `repeat` of timed
  `interval` (work) + `rest` steps gives a structured timer on the watch.
  Manually logging an off-watch gym session (`create_manual_activity`) is a
  separate gated write done **only when the user explicitly asks** — never
  automatically.

Routing note: if the request is really "plan WHERE strength fits across my
multi-week block / program my whole week", that is `garmin-plan-designer`
(periodization); building/scheduling the concrete session is this skill.

## Workflow Checklist

1. Confirm the structure is DECIDED (sport, steps, targets, date). If not, hand
   off to the design skill first.
2. Write the intent spec; `build` then `validate`. Do NOT proceed unless
   `validate` returns `valid:true` (fix the listed errors otherwise).
3. `upload --preview`; QUOTE the literal summary (name, sport, duration,
   target outline) to the user; WAIT for explicit approval; `upload --confirm`;
   record the `workoutId`.
4. `schedule add --preview`; QUOTE name + date + sport + workoutId; WAIT for
   approval; `schedule add --confirm`; record the `scheduledWorkoutId`.
5. To remove: `schedule remove --preview` (DESTRUCTIVE) — QUOTE the resolved
   name + date + the echo code; WAIT for the user to approve AND repeat the
   echo; then `--confirm <token> --echo <code>`.
6. Report back the Garmin IDs and that the write was audited. Give a short
   direct confirmation first, detail second.

## Guardrails

- **Always show name + date + duration + target + Garmin IDs before any write.**
  Quote the CLI's literal preview; do not paraphrase the action you're about to
  take. The user approves the EXACT thing they were shown.
- **NEVER auto-confirm.** Never run `--confirm` (or `--echo`) without explicit
  per-action user approval in between. A bare write defaults to preview by
  design — rely on that, never try to force a write.
- **Never schedule on a past date.** Scheduling TODAY or any FUTURE date is
  allowed (production); the CLI refuses only a strictly-past date. Build the
  REAL workout, PREVIEW the upload/schedule, QUOTE the exact name/date/sport/
  target to the user, and only on explicit approval run `--confirm`.
- **R1 — do not confuse the two IDs.** `schedule add`/`upload` deal with the
  template `workoutId`; `schedule remove` takes the calendar-entry
  `scheduledWorkoutId`; `workout delete` takes the `workoutId`. The remove
  preview RESOLVES and SHOWS the entry so you can confirm you have the right one.
- **schedule remove only ever touches coach-authored future entries.** The CLI
  guard refuses today/past dates and any entry the coach did not create
  (provenance via the audit log). Never route around a refusal — surface it.
- **Deterministic naming.** Reuse the CLI's naming (e.g. `W06 Tue - 4x800m
  Threshold`) with real workout names.
- **Never print or store confirm tokens or Garmin auth tokens.** Treat the
  confirm token as opaque; quote only the human-readable summary + echo code.
- Every successful write is audited automatically; if an expected audit event is
  missing, treat it as a problem, not as normal.
- **apply-window REPLACE partial failure:** if an `apply-window` REPLACE fails
  mid-batch, the old coach entry may be left transiently unscheduled — run the
  emitted rollback manifest promptly to restore it.
