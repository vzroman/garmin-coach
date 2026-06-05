# Garmin Coaching — Health / Body / Activity / Gear Write Safety (Phase 3, SP-0)

Phase 3 adds fine-grained write actions beyond workouts/calendar. Every one of
them goes through the SAME deterministic gate (`gcoach` preview → confirm
(+echo)) and the SAME consent matrix as Phase 2. Nothing here relaxes that. The
default consent for ALL of these actions is **deny** — they must be explicitly
enabled (per the staged user consent in plan §B) before any live write.

Read `consent-and-writes.md` first for the gate flow; this doc is the per-write
SAFE-test convention every Phase-3 write skill MUST follow (plan §5).

## The fine-grained write actions (consent matrix keys)

| action | destructive | default | notes |
|---|---|---|---|
| `edit_activity` | no | deny | rename / retype an activity |
| `create_activity` | no | deny | create a manual `[COACH-TEST]` activity |
| `delete_activity` | **yes** ✦ | deny | delete an activity (terminal) — only ever a synthetic one |
| `attach_gear` | no | deny | attach gear to an activity |
| `remove_gear` | **yes** ✦ | deny | detach gear from an activity |
| `set_gear_default` | no | deny | set a gear's default activity type |
| `add_hydration` | no | deny | log a hydration entry |
| `add_weigh_in` | no | deny | add a weigh-in sample |
| `delete_weigh_in` | **yes** ✦ | deny | delete a weigh-in by exact samplePk |
| `add_body_composition` | no | deny | add a body-composition entry (pollutes trend — MOCK) |
| `add_blood_pressure` | no | deny | log a BP reading (most sensitive) |
| `delete_blood_pressure` | **yes** ✦ | deny | delete a BP reading by version |
| `import_file` | no | deny | import an activity file (FIT/TCX/GPX) |

✦ destructive → ignores `allow`; always per-action approval + a 4-char echo
code. `gcoach consent check <action>` returns the effective decision.

## The per-write SAFE test convention (plan §5 — airtight)

Reuse the Phase-2 contract on EVERY new write: `[COACH-TEST]` marker +
`is_test_artifact:true` + far-future (2035) where a date applies + cleanup +
before/after account snapshot + audit `undo` hint. The preview MUST show the
RESOLVED object (id + the summary fields that go into the fingerprint).

| write | SAFE test recipe | live? |
|---|---|---|
| `add_weigh_in` | add 1.0 kg @ 2035 → delete by the exact returned samplePk → list == pre (the real 87 kg weigh-in stays intact) | LIVE |
| `delete_weigh_in` | only ever the synthetic samplePk just created; NEVER a resolved real pk | LIVE (synthetic only) |
| `add_body_composition` | MOCK by default; at most ONE reversible probe (it pollutes the trend) | MOCK (+1 probe) |
| `add_hydration` | net-zero: add then revert so the day's total is unchanged | LIVE |
| `add_blood_pressure` | synthetic 120/80 @ odd far-future time; account is empty → add → delete → empty again; the agent NEVER fabricates a reading | LIVE |
| `delete_blood_pressure` | only the synthetic reading just created (by version) | LIVE (synthetic only) |
| `set_gear_default` / `attach_gear` / `remove_gear` | gear writes are MOCK (the real account has 0 gear) | MOCK |
| `edit_activity` | only on a synthetic manual activity, then revert the field | LIVE (synthetic only) |
| `create_activity` | `[COACH-TEST]` manual activity @ future → delete → list == pre | LIVE |
| `delete_activity` | only a synthetic activity; a REAL activity is REFUSED (never echoed) | LIVE (synthetic only) |
| `import_file` | tiny synthetic file → import → delete | LIVE or mock |

**Universal invariants (never violate):**
- NEVER touch the real 87 kg weigh-in, a real activity, real gear, or a real BP
  reading. Operate only on synthetic objects we just created.
- The preview MUST show the resolved object id + summary; the fingerprint is
  computed over exactly those fields (see `gate._payload_identity`).
- before == after: a byte-diff of the relevant account list must match the
  pre-write snapshot once cleanup completes.
- Destructive ops (✦) always require the echo code; a real object is never
  echoed.
- Every successful write is audited with `garmin_object_id`, `object_type`,
  `value_digest`, and an `undo` hint.
