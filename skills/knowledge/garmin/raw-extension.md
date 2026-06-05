# Raw Endpoint & GraphQL Extension — reference (S31)

The `garmin-raw-extension` skill is the **last-resort catch-all**. This ref is
its Must-Read-First: the confidence rubric, the validation protocol, the
known-useful-uncovered-endpoint table, the typed-wrapper proposal format, the
write-guardrail, and the catch-all selection rule.

## Catch-all selection rule (the one that matters)

The skill is engineered to **NOT fire** unless the ask is genuinely uncovered.
Order of reasoning:

1. Does a typed garmin skill or `gcoach` command own this ask? → route THERE.
2. Is the ask for a Garmin **metric/field** nothing surfaces, a **file export**
   (original FIT/TCX/GPX), or a **data reload**? → only then use `gcoach raw`.
3. Unsure? → pick the typed skill. A false positive (stealing a typed ask) is
   far more costly than a false negative.

The skill description names ALL 18 typed garmin skills + daniels as "Do NOT use"
for their owned asks. Treat that table as authoritative.

## Confidence rubric — how to surface it

Every raw read emits `source:"raw"` and a `confidence` inside `data`:

| confidence | meaning | how to present |
|---|---|---|
| `unvalidated` | default for any fresh raw read | "raw, unvalidated — provisional; do not treat as established fact" |
| `validated` | passed a vetted shape via `raw validate` (`validated_against` names it) | rely on it WITH the shape's caveats |
| `promoted` | a hand-written, unit-tested typed command exists | highest confidence (e.g. `gcoach activity export`) |

The confidence ladder is NEVER higher than `unvalidated` at fetch time;
`validated`/`promoted` are surfaced on RE-fetch only after a real validation /
promotion was recorded in `memory/garmin/raw/validations/<endpoint-id>.json`.
**Never state a confidence the validator did not grant.**

An unknown path-root yields `warnings:["undocumented path-root …; payload
unvalidated"]` — always relay it.

## Validation protocol

1. Fetch the raw payload (`raw get`/`webproxy`/`graphql`).
2. `gcoach raw validate --endpoint-id <id> (--payload-file <p> | --get <path>)
   --shape <shape-id>` checks it against a VETTED fixture shape (required
   key-paths + types + bounds). The shapes are hand-authored from real sanitized
   probes, not free-form input; a trivial shape (< 2 required paths) is REFUSED
   (laundering guard).
3. On PASS it records `validated`; a RE-fetch then surfaces `validated` +
   `validated_against`. On FAIL the endpoint stays `unvalidated` — the validator
   grants nothing it did not earn.

Known shapes: `activity_summary_v1`, `hydration_alldata_v1`,
`activity_export_v1`, `training_readiness_v1`.

## Known-useful-uncovered-endpoint table (verified live on this account)

| Endpoint / op | Kind | Status | Notes |
|---|---|---|---|
| `/download-service/files/activity/<id>` | download | **PROMOTED** → `gcoach activity export` | original FIT/zip export; 94665 bytes proven; no typed command existed |
| `/usersummary-service/usersummary/hydration/allData/<date>` | get | validated (`hydration_alldata_v1`) | richer than the typed `/hydration/daily`: goal/intake/sweat-loss/containers |
| `/wellness-service/wellness/dailyHeartRate/<displayName>?date=<d>` | get | unvalidated | full intraday HR time-series + 7-day avg RHR |
| `/userprofile-service/socialProfile` | get | unvalidated | resolves `displayName` (needed for usersummary paths) |
| GraphQL `query { __typename }` | graphql | reachable | the GraphQL gateway is reachable; HRV/readiness remain **null** over REST/GraphQL on this account (documented, never fabricated) |
| `request_reload(<today>)` | reload | available | idempotent server-side recompute; writes no user data |
| `acclimation` / `maxmet/latest` / `trainingloadbalance` | get | **null on this account** | not produced by this device setup — reported, never invented |

## Typed-wrapper proposal format

A proposal is a DRAFT artifact only (`memory/garmin/raw/proposals/<id>.json`) —
NO autonomous code-gen into the CLI. Fields: `endpoint`, `proposed_command`,
`raw_call`, `validated_shape`, `parser_contract`, `confidence`, `status`,
`note`. Promotion (writing a real typed command + unit tests) is a deliberate
developer action, surfaced via `gcoach raw proposals list|show`.

## Write-guardrail — proposal-only, NEVER executed

`gcoach raw propose-write`:
- **requires** an explicit `--rollback-plan` (refuses without one);
- hits consent `raw_write` = **deny** (a deny beats any token);
- mints a destructive proposal + writes it to `proposals/`, then **STOPS**;
- its `--confirm` branch is **HARD-STUBBED to refuse** ("raw writes are deferred;
  designed, not executed") — no network is reachable past the stub.

An arbitrary undocumented write has no safe synthetic-marker convention and no
known rollback surface, so executing one would break the engagement's core
safety invariant. A documented endpoint write goes through its typed skill's
gated preview→confirm flow (body-metrics / activity-steward / workout-builder),
never through raw.
