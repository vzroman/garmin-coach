# Garmin Coaching — Audit & Reproducibility (S33)

Every Garmin WRITE the coach performs is recorded as one append-only event in
`memory/garmin/audit/<YYYY-MM>.jsonl` (one JSON object per line, partitioned by
month). This is the reproducibility + rollback substrate: what was done, with
which inputs, the Garmin IDs produced, and how to undo it. Writing the event is
automatic on the write path; skills mainly QUERY it.

## Event schema (§1.7)

| field | meaning |
|---|---|
| `ts` | UTC ISO-8601 timestamp (auto-filled) |
| `actor` | who acted (default `garmin-coach`) |
| `action` | `upload_workout` / `schedule_workout` / `unschedule_workout` / `delete_workout` / `apply_window` |
| `account` | token-store account |
| `plan_id`, `agent_workout_id` | links to the coach's plan/workout memory |
| `garmin_workout_id` | template id Garmin assigned |
| `garmin_scheduled_workout_id` | calendar-entry id Garmin assigned |
| `date`, `sport`, `name` | the scheduled date, sport, workout name |
| `confirm_token_ref` | SHORT non-replayable reference (fingerprint segment only — the full token is NEVER stored) |
| `consent_state` | the effective decision at write time |
| `inputs_digest` | digest of the inputs (reproducibility) |
| `result` | `ok` / an error marker |
| `undo` | `{command, reversible}` — the reverse command and whether it can be undone |
| `is_test_artifact` | true only for synthetic `[COACH-TEST]` probe artifacts (informational) |

## Querying

```bash
gcoach audit query --action delete_workout
gcoach audit query --since 2026-06-01T00:00:00Z --until 2026-07-01T00:00:00Z
gcoach audit query --plan <plan_id>
gcoach audit query --garmin-id <workout-or-scheduled-id>
```

Returns `{count, events:[...]}` (matched events, oldest first). Time filters are
inclusive and lexicographic over the Z/second-precision ISO format we emit.

## Undo hints

```bash
gcoach audit undo-hints [--since <iso>]
```

Returns, most-recent-first, each write's reverse `undo_command` and whether it
is `reversible`:

- `schedule_workout` → reversible via `unschedule_workout` (its scheduled id).
- `unschedule_workout` → reversible via re-`schedule_workout`.
- `upload_workout` → reversible via `delete_workout` (its template id).
- `delete_workout` → **terminal** (`reversible:false`) — cannot be undone.

Use undo-hints to reverse a write (unschedule first, then delete the template)
and — for a readiness probe you intend to clean up — to verify the account
returned to its pre-probe snapshot.

## Guardrails

- The audit log is append-only — never rewrite or delete past lines.
- Never write a full confirm token to the log (the CLI stores only a short ref).
- A write that wasn't audited didn't safely happen — treat a missing event as a
  problem, not as normal.
