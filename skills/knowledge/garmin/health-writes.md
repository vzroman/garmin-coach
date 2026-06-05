# Garmin Coaching — Health / Body / Activity / Gear Write Safety (PRODUCTION)

Phase 3 adds fine-grained write actions beyond workouts/calendar. Every one of
them goes through the SAME deterministic gate (`gcoach` preview → confirm
(+echo)) and the SAME consent matrix as the workout writes. The default consent
for ALL of these coach write actions is **ask**: the agent must PREVIEW the
action, QUOTE the exact resolved object to the user, get explicit per-action
approval, then run `--confirm` (and the human-echo code for destructive ops). A
write is NEVER silent. (`raw_write` stays `deny`.)

Read `consent-and-writes.md` first for the gate flow; this doc is the per-write
PRODUCTION convention every write skill MUST follow.

## The fine-grained write actions (consent matrix keys)

| action | destructive | default | notes |
|---|---|---|---|
| `edit_activity` | no | ask | rename / retype an activity |
| `create_activity` | no | ask | create a manual activity |
| `delete_activity` | **yes** ✦ | ask | delete an activity (terminal) — provenance-guarded (coach-created only) |
| `attach_gear` | no | ask | attach gear to an activity |
| `remove_gear` | **yes** ✦ | ask | detach gear from an activity |
| `set_gear_default` | no | ask | set a gear's default activity type |
| `add_hydration` | no | ask | log a hydration entry |
| `add_weigh_in` | no | ask | add a weigh-in sample |
| `delete_weigh_in` | **yes** ✦ | ask | delete a weigh-in by exact samplePk — provenance-guarded (coach-added only) |
| `add_body_composition` | no | ask | add a body-composition entry |
| `add_blood_pressure` | no | ask | log a BP reading (most sensitive; never fabricated) |
| `delete_blood_pressure` | **yes** ✦ | ask | delete a BP reading by version — provenance-guarded (coach-added only) |
| `import_file` | no | ask | import an activity file (FIT/TCX/GPX) |

✦ destructive → ignores `allow`; always per-action approval + a 4-char echo
code. `gcoach consent check <action>` returns the effective decision.

## The per-write PRODUCTION convention (drive it exactly)

Every write follows the same flow: PREVIEW (never writes; mints a single-use
confirm token; for destructive also an echo code) → QUOTE the literal preview to
the user (the resolved object id + the summary fields the fingerprint is
computed over) → on EXPLICIT user approval run `--confirm <token>` (+ `--echo
<code>` for destructive). The gate recomputes the fingerprint at confirm; any
drift between preview and confirm is refused. Read back and report.

| write | how the coach uses it | live? |
|---|---|---|
| `add_weigh_in` | log the REAL weight the user gave; recent/now ts (Garmin rejects future dates); preview → quote → confirm | LIVE |
| `delete_weigh_in` | only a samplePk the coach ADDED (provenance via audit); a real sample the user logged is REFUSED | LIVE |
| `add_body_composition` | log the REAL entry the user gave; preview → quote → confirm | LIVE |
| `add_hydration` | log the REAL intake; revertible (add the negation to net out) | LIVE |
| `add_blood_pressure` | log the REAL reading the user STATED; the agent NEVER fabricates numbers; preview → quote → confirm | LIVE |
| `delete_blood_pressure` | only a version the coach ADDED (provenance via audit); a real reading is REFUSED | LIVE |
| `set_gear_default` / `attach_gear` / `remove_gear` | real gear writes (gate + consent apply); needs an existing gearUUID (library has no gear-create) | LIVE |
| `edit_activity` | rename/retype a real activity; preview → quote → confirm | LIVE |
| `create_activity` | create a real manual activity; recent/now start; preview → quote → confirm | LIVE |
| `delete_activity` | PROVENANCE-guarded: only an activity the coach CREATED (create_activity/import_file audit); a pre-existing real activity is REFUSED | LIVE |
| `import_file` | import a real FIT/TCX/GPX file the user provided | LIVE |

**Universal invariants (never violate):**
- The agent NEVER fabricates a blood-pressure reading — it logs ONLY the
  systolic/diastolic/pulse the user explicitly stated (the CLI requires them).
- NEVER delete/modify an object the coach did not create. `delete_activity`,
  `delete_weigh_in`, `delete_blood_pressure` are PROVENANCE-guarded (only objects
  with a matching create/add audit record); a pre-existing real object is REFUSED
  even with a valid token + echo.
- A write is never silent: bare invocation defaults to PREVIEW. Always quote the
  literal preview and get explicit approval before `--confirm`.
- Destructive ops (✦) always require the echo code in addition to the token.
- The preview MUST show the resolved object id + summary; the fingerprint is
  computed over exactly those fields (see `gate._payload_identity`).
- Every successful write is audited with `garmin_object_id`, `object_type`,
  `value_digest`, and an `undo` hint. A missing expected audit event is a problem.
- For a readiness/zero-collateral probe you may still create → verify → clean up
  and assert before==after; that is a verification technique, not a requirement
  for normal production writes.
