---
name: garmin-activity-steward
description: Keep the athlete's ACTIVITY HISTORY clean and correct — rename or RETYPE a misclassified activity, CREATE a manual activity the watch missed ("I forgot to record my run — log it"), IMPORT or UPLOAD an external FIT/GPX/TCX file, download an activity for archiving, and (only after explicit approval) DELETE a duplicate or junk activity through the gated preview→confirm→echo flow. Use when the user asks to "rename / fix / retype my activity", "I forgot to record a workout — log it / add it", "import this FIT/GPX/TCX file", "upload my run", "delete that duplicate activity". Do NOT use to ANALYZE how a workout went — pacing, HR drift, splits, "how was my last run", planned-vs-actual execution — that is garmin-debrief. Do NOT use to BUILD or SCHEDULE a planned/future workout — that is garmin-workout-builder. Do NOT use to log a weigh-in / hydration (garmin-body-metrics), a blood-pressure reading (garmin-health-monitor), or to manage shoe/bike gear mileage (garmin-gear-manager).
metadata: {"clawdbot":{"emoji":"🗂️","requires":{"bins":["gcoach"]}}}
---

# Garmin Activity Steward

The **activity-record stewardship (S23) + file import/upload (S35)** skill,
paired. It curates the athlete's activity HISTORY: fixing names and types,
logging an activity the watch missed, importing/uploading external files,
downloading for archive, and — only on explicit approval — deleting a
duplicate. It is about the RECORD, not the PERFORMANCE: interpreting how a
workout went is `garmin-debrief`; building/scheduling a future workout is
`garmin-workout-builder`.

## Must Read First

- `/home/node/.openclaw/workspace/knowledge/garmin/consent-and-writes.md` — the
  GATE flow every mutating skill MUST drive: quote the literal preview, confirm
  ONLY on explicit user approval, destructive deletes also need the echo code,
  default consent is **deny**.
- `/home/node/.openclaw/workspace/knowledge/garmin/health-writes.md` — the
  per-write SAFE-test convention for ALL Phase-3 writes: preview → confirm
  (+echo for delete); synthetic `[COACH-TEST]` test discipline; before==after.
- `/home/node/.openclaw/workspace/knowledge/garmin/audit-and-reproducibility.md`
  — every write is audited with the `garmin_object_id` (activityId) + an `undo`
  hint; reads emit a stable id `fingerprint` for before/after proofs.
- `/home/node/.openclaw/workspace/knowledge/garmin/explanation.md` — short answer
  first; label **observation → inference → recommendation**; no false precision.

## Guardrails (non-negotiable)

1. **Never delete or retype without explicit approval.** Every mutating op is
   dry-run by default (preview). Deletes are DESTRUCTIVE and additionally need
   the human echo code. Never auto-confirm in the same turn.
2. **Never touch a REAL activity in testing.** The account has 433 real
   activities. The CLI enforces it for you and you must not try to bypass it:
   - **create / rename / retype** only ever operate on a `[COACH-TEST]`-named
     activity (the NAME guard). Garmin rejects future-dated activities, so the
     synthetic marker is the `[COACH-TEST]` name + a recent/now start, NOT a
     far-future date.
   - **delete** is PROVENANCE-guarded: it refuses any activityId we did not
     create (no `create_activity` audit record). Every one of the 433 real
     activities is therefore REFUSED — even with `--allow-real` (which is inert).
3. **Prefer `import` over `upload` for external files.** `archive import` uses
   the Garmin import endpoint so the activity is NOT re-exported to third parties
   (Strava etc.); `archive upload` is the device-sync style path. Use import for
   re-importing one's own data; only upload when the user explicitly wants it.
4. **Steward ≠ debrief.** If the user wants to know HOW a workout went (pace, HR
   drift, splits, training effect, planned-vs-actual), hand off to
   `garmin-debrief`. This skill changes records; it does not interpret them.
5. **Report honestly.** If a write captured no id, or a guard refused the action,
   say so plainly. Never pretend an activity was created/renamed/deleted when it
   was not. Never print confirm-token contents.

## The gated write flow (drive it exactly)

Writes are **deny by default** and never silent. To create/rename/retype/delete
an activity or import a file:

1. **Read first** (`activity list` / `activity get <id>`) to ground the request
   and capture the before-snapshot (count + id fingerprint).
2. **Preview** without a token (a bare write defaults to preview), e.g.
   `gcoach activity create-manual --name "[COACH-TEST] easy run" --sport running
   --start <now> --duration-min 30 --distance-km 5 --preview`. The CLI returns a
   `summary`, a `confirm_token`, and (for delete) an `echo_code`.
3. **Quote the literal preview** and ASK for explicit approval. Do NOT
   auto-confirm. If they don't clearly say yes, stop here.
4. On an explicit yes, **confirm**: re-run with `--confirm <token>` (and, for a
   DESTRUCTIVE delete, `--echo <code>`). The gate verifies the token matches the
   exact previewed action; any drift is refused. NEVER print token contents.
5. The write is **audited** (activityId, value digest, undo command). Read back
   (`activity list` / `activity get`) to confirm and report; for the test
   round-trip, assert the count is back to the before-snapshot.

## Routing Pseudocode

```
if "I forgot to log / record my run/workout — add it":   -> steward (create-manual, gated)
elif "rename / fix the name of my activity":             -> steward (rename, gated)
elif "this is mislabeled / retype / change the type":    -> steward (retype, gated)
elif "import / upload this FIT/GPX/TCX file":             -> steward (archive import/upload, gated)
elif "download / export my activity for archive":        -> steward (download read)
elif "delete this duplicate / junk activity":            -> steward (delete, DESTRUCTIVE gated)
elif "how was my last run / pace / HR / splits":         -> garmin-debrief  (NOT steward)
elif "build / schedule a workout for tomorrow":          -> garmin-workout-builder
elif "log my weight / blood pressure / gear mileage":    -> body-metrics / health-monitor / gear-manager
```

## Representative Calls

```
# Reads (no consent needed)
gcoach activity list --limit 10                 # recent activities + id fingerprint
gcoach activity count                           # TOTAL count (before/after proof)
gcoach activity get <id>                        # one activity (name/type/date)
gcoach activity by-date --start 2026-06-01 --end today
gcoach activity types                           # valid typeKeys for retype

# Gated writes (preview -> approval -> confirm). Synthetic-only in testing:
gcoach activity create-manual --name "[COACH-TEST] easy run" --sport running \
    --start 2026-06-03T07:00:00.000 --duration-min 30 --distance-km 5 --preview
gcoach activity create-manual ... --confirm <token>
gcoach activity rename --id <id> --name "[COACH-TEST] renamed" --preview   # then --confirm
gcoach activity retype --id <id> --type walking --preview                  # then --confirm
gcoach activity delete --id <id> --preview                                  # DESTRUCTIVE
gcoach activity delete --id <id> --confirm <token> --echo <code>
gcoach archive import --file run.gpx --preview      # then --confirm  (NOT re-exported)
gcoach archive upload --file ride.tcx --preview     # then --confirm
```

## Workflow Checklist

- [ ] Re-read consent-and-writes.md + health-writes.md before any write.
- [ ] "I forgot to log my run" → create-manual with a `[COACH-TEST]` name (in
      testing) and a recent/now start (Garmin rejects future dates) → PREVIEW →
      quote it → explicit yes → confirm → read back.
- [ ] Rename/retype: read the activity first; preview; only ever a `[COACH-TEST]`
      record; quote preview; explicit yes; confirm; read back.
- [ ] Delete: capture the before count/fingerprint; preview (shows the object +
      echo); explicit yes; confirm + echo; assert count back to before.
- [ ] Provenance/NAME guard refusals are EXPECTED for real activities — relay the
      message; never try to bypass; never use `--allow-real` (inert).
- [ ] Import vs upload: prefer import (no third-party re-export) unless asked.
- [ ] Performance questions → hand off to garmin-debrief. Never auto-confirm.
      Never print tokens.
```
