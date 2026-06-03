# Phase 2 Implementation Plan — Plan Authoring & Garmin Calendar (the WRITE phase)

Status: APPROVED with main-agent decisions in §A. Source: spec §9 Phase 2 (S03,S11,S12,S13,S14,S15,S26,S33), §2.2 permission model, §7.3/§7.5, §11, §5.1/§5.4. Builds on `docs/PHASE1-SIGNOFF.md`.

## A. Main-agent decisions on the Planner's open questions
- **Q-A (consent for live write-testing): USER-GATED — see §B.** No Garmin write happens until the user gives explicit go-ahead. Staged consent: one yes before SP-C (template upload/delete), a separate yes before SP-D (first calendar scheduling), destructive ops always need their own approval.
- **Q-B (S15):** FOLD into `garmin-daily-readiness` (it already owns "how should I train today"; adaptation is its write-after-approval extension).
- **Q-C (S26):** STANDALONE `garmin-weekly-review` skill (distinct intent) + CLI `gcoach plan reconcile`.
- **Q-D (destructive human-echo): YES** — destructive ops (`unschedule_workout` of an existing entry, `delete_workout`) require the user to echo a short code shown in the preview, in addition to the confirm token. Cheap, strong safety.
- **Q-E (test conventions):** ACCEPT `[COACH-TEST]` name prefix + `is_test_artifact:true` + far-future test week (default 2035-01-13..19, env `GCOACH_TEST_WEEK`) — pending user OK in §B.
- **Q-F (auto-execute):** NO write-automatic in Phase 2 — `apply-window` and all writes ALWAYS require per-batch/per-action confirm.

## B. User-gated (resolve before SP-C)
Explicit go-ahead to perform live write-testing on the user's real Garmin account under the §3 safety contract (gated, audited, far-future `[COACH-TEST]` artifacts, guaranteed cleanup, never touching real/today/past/user-planned items). Staged per §A Q-A.

## 0. Ground truth (verified)
- Write API in v0.3.4 (`garminconnect/__init__.py`): `get_workouts/get_workout_by_id/download_workout`; `upload_workout(json)`; typed `upload_running/cycling/swimming/walking/hiking_workout` (NO multisport/fitness_equipment method → raw `upload_workout(model.to_dict())`); `schedule_workout(id,"YYYY-MM-DD")`; `get_scheduled_workouts(year,month)` (**month 1-based in, lib subtracts 1; cross-month window = 2 calls**); `get_scheduled_workout_by_id`; `unschedule_workout(scheduledWorkoutId)`; `delete_workout(workoutId)`. **unschedule takes the calendar-entry ID, delete takes the template ID — different IDs (R1).**
- **pydantic NOT installed** in the venv → typed models are no-ops & typed uploads raise ImportError. SP-A must `pip install pydantic` (the `[workout]` extra; v2 wheels fine on 3.11).
- CLI extensible via `commands/__init__` REGISTRARS; `memstore` atomic read-merge-write; `dates.py` resolves today/yesterday in athlete tz (scheduling correctness, R8). `audit/` dir unused so far — Phase 2 owns it. `daniels-running-planner` kept (run paces/structure design brain for S13).

## 1. Architecture
### 1.1 Safety principle
Every Garmin-mutating subcommand is **dry-run by default** and refuses to mutate unless given a valid **single-use confirm token** minted by a `--preview` of the *identical* action AND permitted by the consent matrix. The LLM can only: preview → show user → on explicit yes, re-run with `--confirm <token>` (+ echo code for destructive). Safety lives in deterministic, unit-tested CLI code (`gate.py`), not the LLM.

### 1.2 New CLI command groups (`gcoach`)
- `consent` (S03): `show | set <action> allow|deny|ask | check <action> [--at] | quiet-hours set|show | reset` → `memory/garmin/consent.json`.
- `workout` (S13 build + S14 write): `build`(draft, no net), `validate`, `list [--prefix]`, `get <id>`, `download <id>`, `schedule list --start --end`, `upload --spec [--preview|--confirm <tok>]`, `schedule add --workout-id --date [--preview|--confirm]`, `schedule remove --scheduled-id [--preview|--confirm] (destructive)`, `delete --workout-id [--preview|--confirm] (destructive)`, `apply-window --plan --start --end [--preview|--confirm]` (batch diff).
- `audit` (S33): write-path logging (always on) + `query [--action|--since|--plan|--garmin-id]` + `undo-hints` → `memory/garmin/audit/<YYYY-MM>.jsonl` (append-only).
- `plan` (S11/S12/S26 persistence): `show|list|version <id>`, `reconcile --plan --start --end` (read-only planned-vs-completed math).
- `gate.py`: fingerprint = hash(action_type, account, normalized_payload); preview mints `confirm_token=<fp>.<nonce>.<exp>` + stores `memory/garmin/pending/<token>.json` (TTL ~15m); confirm recomputes fingerprint from CURRENT args, must match + exist + not expired + consent-allowed; single-use. Mutated action between preview/confirm → mismatch → refuse. Destructive also needs human-echo code (Q-D).

### 1.3 S13 payloads: typed-first (pydantic models + `create_warmup/interval/recovery/cooldown_step`, `create_repeat_group`), raw `upload_workout(dict)` fallback for multisport/fitness-equipment & rich targets. `step_builders.py` produces correct endCondition (time/distance) + target (no-target/HR-zone/pace/power/cadence) dicts from athlete zones (LT HR/pace, FTP from baseline/profile). Deterministic names (`W06 Tue - 4x800m Threshold`; test prefix `[COACH-TEST]`). `validate` = pydantic + structural lint (sport/target/order/duration/name) + conservative defaults when zones missing.
### 1.4 S14 reconcile (`reconcile.py`, pure): desired (plan workouts in rolling window, start=max(start, athlete_today)) vs actual (`get_scheduled_workouts`). Per item: CREATE+SCHEDULE / LEAVE (matched) / REPLACE (coach-authored & changed) / never touch non-coach items. **Provenance (audit/plan record of OUR scheduledWorkoutId) is authoritative for removal; names only prevent duplicate creation.** Idempotent.
### 1.5 consent.json: permissions per action (default all writes `ask`, data/gear/BP/weigh-in `deny`), destructive_actions list, quiet_hours (athlete tz), automatic_writes_enabled=false. `ask`→preview+confirm; `allow`→still needs token; `deny`→refuse even with token; destructive ignores `allow`, always per-action approval.
### 1.6 audit jsonl: ts/actor/action/account/plan_id/agent_workout_id/garmin_workout_id/garmin_scheduled_workout_id/date/sport/name/confirm_token/consent_state/inputs_digest/result/undo{command,reversible}/is_test_artifact.
### 1.7 Memory: `plans/<plan_id>/plan.json` (§7.3 versioned) + `plans/<plan_id>/workouts/<agent_workout_id>.json` (§7.5; garmin ids null until uploaded/scheduled; approval_status).
### 1.8 Skill mapping (8 → 4 new selectable + folds + CLI/refs)
- S03 → CLI `consent*`+gate + selectable **`garmin-consent`** + ref consent-and-writes.md.
- S11 → selectable **`garmin-plan-designer`** + `plan.py`; reuses daniels. S12 → FOLDED into plan-designer (7–14d section).
- S13 → selectable **`garmin-workout-builder`** + `workout build/validate`+step_builders; reuses daniels paces. S14 → FOLDED into workout-builder (write section) via `workout upload/schedule/apply-window`.
- S15 → FOLD into `garmin-daily-readiness` (adaptation write-after-approval section). S26 → selectable **`garmin-weekly-review`** + `plan reconcile`. S33 → cross-cutting CLI `audit*` + ref audit-and-reproducibility.md (not selectable).
New refs: consent-and-writes.md, audit-and-reproducibility.md, workout-payloads.md. Disambiguate: daniels=design paces/structure; workout-builder=compile-to-Garmin+calendar; plan-designer=periodization/persistence.

## 2. Sub-phases (order A→B→[user go-ahead]→C→D→E→F→G→H; A,B parallelizable)
- **SP-A (M, no net):** pydantic install + `workout build/validate` + step_builders + workout-payloads.md + tests. Exit: typed import works in container, valid run/bike/raw-multisport payloads, lint rejects malformed, nothing written.
- **SP-B (M, no Garmin write):** consent + audit + gate + `garmin-consent` skill + refs. Heavy gate unit tests (replay/mutation/expiry/deny/destructive-echo). Exit: gate enforced; consent show/set/check; audit append/query; garmin-consent selected ≥2× (negative does not).
- **→ USER GO-AHEAD for live write-testing (§B) →**
- **SP-C (M, RISKIEST, first writes):** `workout upload/get/delete` gated+audited. Smallest loop: snapshot template list → upload one `[COACH-TEST]` template (preview→confirm) → get → delete (destructive gate+echo) → assert list == pre-snapshot (zero collateral) + audit complete. Gate refuses tokenless & mutated-confirm.
- **SP-D (M):** `workout schedule add/list/remove` on far-future 2035-01 dates; finish `garmin-workout-builder`. Guard test: remove on today/past/non-coach id REFUSED. Full cleanup; real weeks unchanged. Builder selected+applied ≥2× (negative→daniels).
- **SP-E (M, local only):** `plan.py` + `garmin-plan-designer` (S11/S12) + plan/workout memory objects (versioned). Disambiguate from daniels.
- **SP-F (M/L, most complex):** `reconcile.py` + `apply-window` idempotent batch; dedup; user-item-safety test (in-window non-coach item → LEAVE); partial-failure → rollback manifest. Far-future test dates; full cleanup.
- **SP-G (M):** S15 adaptation folded into daily-readiness (draft-by-default; only far-future test artifacts written under gate; real "today" stays draft+asks); `garmin-weekly-review` + `plan reconcile` (read-only on real recent week).
- **SP-H (S/M):** §5.1/§5.4 end-to-end orchestration on `[COACH-TEST]`/far-future; `docs/PHASE2-SIGNOFF.md`; before==after proof real account unchanged; main-agent re-verify.

## 3. Safe write-testing strategy
`[COACH-TEST]`+hex names + `is_test_artifact:true`; far-future week (2035-01-13..19, env `GCOACH_TEST_WEEK`); every write: preview(show name/date/sport/duration/target/ID)→confirm token (+echo for destructive)→audit w/ Garmin IDs + undo. Mandatory cleanup (unschedule then delete via audited IDs) + verify templates & scheduled lists return to pre-test snapshot, no pre-existing item changed. Never touch today/past/user-planned (gate guard + negative tests). Destructive = explicit per-action approval. Fixtures via `openclaw agent --timeout 540`; watch for Docker-NAT outbound flush (`systemctl restart docker`).

## 4. Key risks (mitigations in plan)
R1 unschedule-ID vs delete-ID confusion (preview resolves & shows the object). R2 modifying real user data (provenance authoritative; non-coach→LEAVE). R3 dedup false match (date+sport+normalized-name; ambiguous→LEAVE+warn). R4 partial-failure orphans (per-item audit, stop+rollback manifest, small window). R5 rollback fidelity (delete terminal/unschedule reversible flagged). R6 consent UX (fingerprint gate + mandate quoting literal preview + echo for destructive). R7 payload rejection (validate + per-sport smoke upload then delete; doc Garmin quirks incl swimming sportTypeId). R8 tz scheduling (athlete-tz dates; clamp start≥today). R9 write rate limits (≤14d window, space, 429-abort). R10 idempotency (LEAVE on match; SP-F test). R11 pydantic (SP-A installs; raw fallback). R12 month-indexing/cross-month (multi-month list + boundary test). R13 selection ambiguity vs daniels/among new skills (sharp descriptions + NOT-this-skill + per-fixture fingerprints).
