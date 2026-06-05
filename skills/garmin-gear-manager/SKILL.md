---
name: garmin-gear-manager
description: Track SHOE and BIKE gear mileage and retirement as a coach — read how many km/mi are on each pair of shoes or bike, warn when gear approaches its retirement distance, detect activities that are missing their gear, suggest and (only after explicit approval) SET a default gear per activity type, and ATTACH or DETACH gear on an activity through the gated preview→confirm flow. Use when the user asks "track my shoe mileage", "how many miles are on my shoes / bike", "are my running shoes worn out / should I retire them", "set my default running shoes", "what gear do I have". Do NOT use to BUILD or SCHEDULE a workout (garmin-workout-builder), to ANALYZE how a workout went (garmin-debrief), to rename/retype/delete or import an ACTIVITY record (garmin-activity-steward), or to log weight/blood-pressure (garmin-body-metrics / garmin-health-monitor). NOTE: this account currently has NO gear registered, so the reads will say "no gear registered".
metadata: {"clawdbot":{"emoji":"👟","requires":{"bins":["gcoach"]}}}
---

# Garmin Gear Manager

The **gear tracking (S22)** skill: shoe/bike mileage, retirement warnings,
missing-gear detection, default-gear suggestions, and gated attach/detach. It is
a coach for EQUIPMENT, not for workouts (that is `garmin-workout-builder`),
performance (`garmin-debrief`), or activity records (`garmin-activity-steward`).

> **This account has NO gear registered.** Every read honestly returns "no gear
> registered" / "no gear defaults set". Do NOT fabricate shoes, bikes, or
> mileage. If the user wants tracking, explain they must first add the gear in
> Garmin Connect (the app/web) — there is no API to create gear — and then this
> skill can track mileage and manage defaults.

## Must Read First

- `/home/node/.openclaw/workspace/knowledge/garmin/consent-and-writes.md` — the
  GATE flow every mutating skill MUST drive: quote the literal preview, confirm
  ONLY on explicit user approval, destructive removes also need the echo code,
  default consent is **deny**.
- `/home/node/.openclaw/workspace/knowledge/garmin/health-writes.md` — the
  per-write SAFE-test convention: preview → confirm (+echo for destructive).
- `/home/node/.openclaw/workspace/knowledge/garmin/audit-and-reproducibility.md`
  — every write is audited with the `garmin_object_id` (gearUUID) + an `undo`
  hint; reads emit a stable `uuids` fingerprint.
- `/home/node/.openclaw/workspace/knowledge/garmin/explanation.md` — short answer
  first; label **observation → inference → recommendation**; no false precision.

## Guardrails (non-negotiable)

1. **No gear → say so, never fabricate.** With an empty gear list, the honest
   answer is "no gear is registered on your account." Do not invent mileage,
   models, or retirement status.
2. **Writes need an existing gearUUID + explicit approval.** Every write
   (`set-default`, `attach`, `remove`) is dry-run by default (preview); `remove`
   is DESTRUCTIVE and additionally needs the echo code. Never auto-confirm.
3. **No live gear-write probe in this sub-phase (MOCK-tested).** The library has
   NO gear-CREATE method and we will NOT create real gear on the account, so the
   gear write PATHS were proven by MOCK unit tests, not a live probe. If a real
   gearUUID exists, the gated flow operates on it normally — but during testing
   no gear write is performed live.
4. **Retirement is advisory.** Compare `totalDistance` to `maximumMeters` and
   flag when shoes near/exceed their limit, framed as a coach suggestion, not a
   command. Worn-out shoes ≈ higher injury risk — note it, don't diagnose.
5. **Stay in lane.** Workout building → `garmin-workout-builder`; performance →
   `garmin-debrief`; activity records (rename/retype/delete/import) →
   `garmin-activity-steward`. Never print confirm-token contents.

## The gated write flow (drive it exactly)

1. **Read first** (`gear list` / `gear defaults`) to ground the request. If the
   list is empty, stop and report "no gear registered" (no write is possible).
2. **Preview** without a token (bare write = preview), e.g.
   `gcoach gear set-default --uuid <uuid> --activity-type running --preview`.
   The CLI returns a `summary`, a `confirm_token`, and (for remove) an
   `echo_code`.
3. **Quote the literal preview** and ASK for explicit approval. Do NOT
   auto-confirm.
4. On an explicit yes, **confirm**: re-run with `--confirm <token>` (and, for the
   DESTRUCTIVE remove, `--echo <code>`). NEVER print token contents.
5. The write is **audited** (gearUUID, undo command). Read back and report.

## Routing Pseudocode

```
if "what gear do I have / list my shoes/bikes":          -> gear list (honest empty here)
elif "how many km/mi on my shoes / bike mileage":        -> gear stats (per uuid)
elif "are my shoes worn out / should I retire them":     -> gear stats vs maximumMeters (advisory)
elif "what are my default shoes / gear defaults":        -> gear defaults
elif "set my default running shoes":                     -> gear set-default (gated)
elif "attach / add my shoes to this activity":           -> gear attach (gated)
elif "remove / detach gear from this activity":          -> gear remove (DESTRUCTIVE gated)
elif "build/schedule a workout":                         -> garmin-workout-builder
elif "how was my run":                                   -> garmin-debrief
elif "rename/delete/import an activity":                 -> garmin-activity-steward
```

## Representative Calls

```
# Reads (no consent needed) — empty on this account
gcoach gear list                                  # all gear + uuids fingerprint
gcoach gear defaults                              # default gear per activity type
gcoach gear stats --uuid <uuid>                  # mileage / retirement vs max
gcoach gear activities --uuid <uuid>             # activities a gear was used on

# Gated writes (preview -> approval -> confirm). Need an existing gearUUID.
gcoach gear set-default --uuid <uuid> --activity-type running --preview   # then --confirm
gcoach gear attach --uuid <uuid> --activity-id <id> --preview            # then --confirm
gcoach gear remove --uuid <uuid> --activity-id <id> --preview            # DESTRUCTIVE
gcoach gear remove --uuid <uuid> --activity-id <id> --confirm <token> --echo <code>
```

## Workflow Checklist

- [ ] Re-read consent-and-writes.md before any write.
- [ ] Read `gear list` first — if empty, report "no gear registered" and STOP
      (explain gear must be added in Garmin Connect first; no API to create it).
- [ ] Mileage/retirement: compare totalDistance to maximumMeters; advise, don't
      diagnose; never fabricate numbers.
- [ ] To set-default / attach / remove: read → preview → quote literal preview →
      explicit yes → confirm (+echo for remove) → read back → report.
- [ ] Never auto-confirm. Never print tokens. Stay out of workout/debrief/record
      lanes.
```
