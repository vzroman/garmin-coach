# Garmin Coaching — Consent & the Write-Safety Flow (S03 / the GATE)

**Every `garmin-*` skill that MUTATES Garmin (uploads a workout, schedules /
unschedules a calendar entry, deletes a template, applies a plan window) MUST
follow the flow in this document.** Writing is never silent and never automatic
in Phase 2. Safety is enforced by deterministic CLI code (`gcoach` + the gate),
not by the model — but the skill is responsible for driving it correctly and
quoting the literal preview to the user.

Read this before doing anything that changes the user's Garmin account.

## The action classes (the consent matrix)

`gcoach consent show` returns the permission for each write-action class:

| action | default | notes |
|---|---|---|
| `schedule_workout` | ask | put a workout on the calendar for a date |
| `unschedule_workout` | ask | **destructive** — removes an existing calendar entry |
| `upload_workout` | ask | create a workout template |
| `delete_workout` | ask | **destructive** — deletes a template (terminal) |
| `apply_window` | ask | batch create/schedule over a plan window |
| `write_data` / `write_gear` / `write_blood_pressure` / `write_weigh_in` | **deny** | the coach has no business here |

Each is one of:

- **`allow`** — permitted, but STILL requires a confirm token. There is no
  silent-write path. (And `automatic_writes_enabled` is `false` in Phase 2.)
- **`ask`** — preview, show the user, then confirm. (Same mechanics as `allow`.)
- **`deny`** — REFUSED even if a valid token is presented. The gate raises a
  `consent` error. Do not try to work around it; tell the user it's denied.

**Destructive actions** (`unschedule_workout`, `delete_workout`) IGNORE `allow`:
they always need explicit per-action approval AND a short human-echo code (see
below). Setting a destructive action to `allow` does NOT skip approval.

`gcoach consent check <action> [--at <iso>]` returns the EFFECTIVE decision
(folding in quiet hours + the destructive rule): `{decision, requires_confirm,
requires_echo, in_quiet_hours, ...}`. This is the primitive to consult before
attempting any write.

## The preview → confirm (+ echo) flow — MANDATORY

```text
1. PREVIEW: run the write subcommand with --preview (this is also the DEFAULT
   when neither --preview nor --confirm is given — a bare write NEVER mutates).
   The CLI returns:
     - a human-readable summary of the EXACT action (name, date, sport,
       duration, target, the resolved Garmin object/ID for destructive ops)
     - a single-use confirm_token (opaque — NEVER print or log it)
     - for a DESTRUCTIVE action, a short echo_code (e.g. 4 chars)

2. SHOW THE USER the literal preview summary. Quote it. For destructive ops,
   show the echo_code and tell them they must repeat it back to approve.

3. WAIT for explicit user approval. Approval of ONE action is NOT approval of
   any future action.

4. CONFIRM: re-run the IDENTICAL action with --confirm <token>
   (+ --echo <code> for destructive). The gate:
     - recomputes the action fingerprint from the CURRENT arguments and
       requires it to match the token — if anything changed (date, id,
       payload), it REFUSES (you must re-preview).
     - requires the pending token to exist and not be expired (~15 min TTL).
     - requires consent to permit the class (deny → refuse).
     - for destructive, requires the echo code to match.
     - consumes the token (SINGLE-USE — a replay is refused).
```

If the user changes their mind or edits the workout, START OVER from preview —
the old token is now invalid by design.

## Quiet hours

`gcoach consent quiet-hours set --tz <IANA> --start HH:MM --end HH:MM` defines a
window (in the athlete's timezone) during which an `allow` is downgraded to
`ask`. `consent check` reports `in_quiet_hours`.

## Guardrails for every write skill

- NEVER mutate without a preview the user saw and approved.
- NEVER print or store the confirm token.
- NEVER grant or assume write-automatic, and NEVER skip approval for a
  destructive action — even if the matrix says `allow`.
- A `deny` is final at the CLI; surface it, don't route around it.
- One approval ≠ standing approval. Re-preview every action.
- Every successful write is audited automatically (see
  `audit-and-reproducibility.md`).
- **Operator note (apply-window REPLACE partial failure):** if an `apply-window`
  REPLACE fails mid-batch, the old coach entry may be left transiently
  unscheduled — run the emitted rollback manifest promptly to restore it.
