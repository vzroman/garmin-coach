# Phase 4 Plan — Raw Endpoint & GraphQL Extension Skill (spec §9 Phase 4, S31)

Status: APPROVED with main-agent decisions §A2 (the final spec phase). Reuses the Phase-1/2/3 substrate (sweep, jsonio envelope, gate, consent, audit, memstore, REGISTRARS) unchanged except the additive points in §1. Scope: **S31** (Raw Endpoint and GraphQL Extension) + the §9 Phase-4 deliverables "expand `typed` wrappers for high-value endpoints" and "add confidence-tested parsers."

## Correction to the record (verified)
Phase-3 sign-off (`docs/PHASE3-SIGNOFF.md` line 47) and earlier lore claim "`gcoach raw GET` exists (read-only) from Phase 1." **FALSE** — verified: no `add_parser("raw"` anywhere; REGISTRARS (24) has no `raw`. Phase 4 builds the raw extension from scratch. SP-5 sign-off amends that note. The library primitives DO exist on the client (`connectapi`/`connectwebproxy`/`download`/`query_garmin_graphql`/`request_reload`, all auth/retry/error-translation-preserving via `@_handle_api_errors`).

---

## A. Planner decisions (open questions)
- **Q1 — raw WRITES enabled in Phase 4? NO.** `gcoach raw` is READ/DRAFT only. The read subcommands map to read-only primitives (connectapi GET-locked, connectwebproxy GET-only, download GET, graphql query-only). S31's `write-after-approval for any raw write` is delivered as a **designed, gated, NON-EXECUTING proposal surface** (Q2), not a live write. Rationale: an arbitrary undocumented write has no safe synthetic-marker convention (`[COACH-TEST]`/far-future/before==after) and no known rollback surface — executing one would break the engagement's core safety invariant.
- **Q2 — "write-after-approval" realization:** a draft artifact + dormant gate action `raw_write` (consent default **deny**, **destructive**); gate `_payload_identity` branch (identity = method+path+body_sha256+rollback_plan_sha256). `gcoach raw propose-write` is preview-only: refuses without `--rollback-plan`, writes a proposal to `memory/garmin/raw/proposals/`, and its **confirm branch is hard-stubbed to refuse** ("raw writes are deferred in Phase 4; designed, not executed"). Unit-tested that no network call is reachable past the stub.
- **Q3 — Confidence model:** every raw read emits `source:"raw"` + `confidence` (default **`"unvalidated"`**). Ladder: `unvalidated` → `validated` (passed a `raw validate` shape check) → `promoted` (a typed wrapper command + unit tests exist). Never higher than `unvalidated` at fetch time; promotion recorded in `memory/garmin/raw/validations/<endpoint-id>.json`.
- **Q4 — Validation harness:** `gcoach raw validate` checks a fetched payload against a **vetted fixture shape spec** (required key-paths/types/bounds), returns matched/missing paths, records the promotion. Pure/offline over the supplied payload.
- **Q5 — "Propose typed wrapper":** a draft document artifact only (`proposals/<id>.md|json`): endpoint→proposed command, raw call, validated shape, parser contract, confidence rubric. **NO autonomous code-gen into the live CLI.** Promotion is a deliberate Developer action in SP-4 with a hand-written, unit-tested parser.
- **Q6 — Path handling:** see §A2-D1 (main-agent revision — denylist + warn, not strict allowlist).
- **Q7 — GraphQL input:** `--query-file` (preferred) or `--query @json`, repeatable `--var k=v`; log only `operationName` + var KEYS (never values). See §A2-D2 (mutation rejection).
- **Q8 — Selectability:** `garmin-raw-extension` is a model-visible selectable skill but its description is engineered as **last-resort/negative-space** — fires only when no typed skill/CLI covers the ask. Hardest disambiguation in the engagement (1 catch-all vs 18 typed + daniels).
- **Q9 — Typed-wrapper demo candidate:** see §A2-D3 (main-agent revision — promote a pure-READ uncovered endpoint, not reload).

## A2. Main-agent decisions (override/refine the above)
- **D1 (Q6) — Path validation = denylist + warn, NOT strict allowlist.** connectapi paths are Connect-relative, so SSRF surface is limited. **Reject** only: empty, `..`/traversal, an absolute URL whose host is not a Garmin host. **Warn** (don't reject) on any unknown path → `warnings:["undocumented path; payload unvalidated"]`. A known-good Garmin path-root list only *suppresses* the warning; it never gates access. A strict allowlist would cripple the catch-all's reason to exist (reaching uncovered endpoints).
- **D2 (Q7) — GraphQL is read-only: REJECT mutations.** `raw graphql` parses the query body and refuses any operation that is a `mutation` (only `query` ops allowed in Phase 4). Guards against an undocumented write sneaking in via GraphQL.
- **D3 (Q9) — The typed-wrapper promotion demo targets a genuinely UNCOVERED, pure-READ endpoint discovered in SP-1, with a confidence-tested parser — NOT `request_reload`.** reload has no parseable payload and touches server state, so it is a poor fit for the "confidence-tested parser" deliverable. Preferred promotion candidate: an activity raw/FIT export (`download`) surfaced as `gcoach activity export`, OR an uncovered wellness/usersummary read endpoint found live. `raw reload` remains a subcommand + a documented proposal, not the promotion demo.
- **D4 — `raw reload` is the single non-pure-read live op.** Test it only against TODAY (Garmin recomputes the current day continuously → a practical no-op). Label it "server-side recompute; creates/modifies no user data." SP-5's before==after snapshot explicitly covers stored user data (weigh-in count/values, activity count, gear, BP, templates) to prove reload altered nothing.
- **D5 — `raw propose-write` stays minimal + confirm-stubbed (accept Q1/Q2).** The SP-5 sign-off frames deferred raw-write as a deliberate, documented decision that satisfies S31's intent via a gated non-executing approval surface — explicitly not an omission.
- **D6 — SP-1 must produce ≥1 genuinely-uncovered, account-available data item** to anchor the SP-3 positive selection fixture. If none is found among data endpoints, the positive case falls back to activity raw/FIT **export/download** (definitely uncovered) + "trigger a data reload" — both legitimate raw-only triggers.
- No new live writes are introduced in Phase 4 (all live ops are reads + idempotent today-reload), so **no new user consent is required**; the dormant `raw_write` class (deny) never executes. Proceeding without a new consent gate.

---

## 0. Ground-truth probes (Developer, SP-1, real account, read-only — inherently safe)
Record each in `skills/REPORT.md`:
- `connectapi` on a KNOWN-covered path → confirm raw layer returns data equivalent to the existing typed command (validation baseline).
- `connectapi`/`connectwebproxy` on 2–3 UNCOVERED documented paths → find a real "library lacks a helper" case (D6 anchor).
- `query_garmin_graphql` with a minimal op (from library `example.py`) → confirm reachability + whether HRV/readiness differs from REST (Phase-3 found null over REST; label honestly if still null — never fabricate).
- `request_reload(today)` → confirm idempotent success envelope (D4).
- `download` of one own activity → confirm bytes + size, no parse (candidate for the export promotion).

---

## 1. Substrate facts (verified; reuse, do not rebuild)
- **Envelope** (`jsonio.success_envelope`): pass `source="raw"`; `confidence` rides inside `data`; `warnings[]` carries unvalidated/undocumented notes; `partial` for per-signal degrade. Error envelope + exit codes 0/2/3/4/5/6 unchanged.
- **Sweep** (`sweep.fetch_under_contract`): wrap every raw network call → 429→exit4, 401→exit3 abort; ordinary failure/404/null degrades to `data:null` + warning. Raw layer inherits resilience for free.
- **Client** (`client_factory.login_with_tokens`): exposes the five primitives. Obtain via the module-local `_client(args)` pattern (`activity.py:45`).
- **Gate** (`gate.py:95` `_payload_identity`): add a `raw_write` branch (verified per-action extensible); `is_destructive` (313) reads the destructive set → add `raw_write`.
- **Consent** (`consent.py`): `WRITE_ACTIONS` (39) += `raw_write:"deny"`; `DESTRUCTIVE_ACTIONS` (76) += `raw_write`. `load_consent` (110) auto-unions new destructive built-ins into existing `consent.json` (line 133) — old files auto-gain it. Verified.
- **Audit** (`audit.py`): `WRITE_ACTIONS` (52) += `raw_write` → `cmd_log` (202) auto-REFUSES a manually-forged `raw_write` event (the SP-7 hardening, line 218). `EVENT_FIELDS` has `garmin_object_id`/`object_type`/`value_digest` — reuse (`object_type:"raw_endpoint"`). Reads are not audited. Verified.
- **Memstore**: new namespace `memory/garmin/raw/{validations/,proposals/}` via `memory_path`/`merge_and_write` (atomic).
- **REGISTRARS** (`commands/__init__.py:44`): append `raw.register` (25th). Module exposes `register(subparsers, common) -> {"raw": _dispatch}` + `cmd_*` returning envelopes.
- **Patterns to mirror:** `commands/activity.py` read handlers (sweep + availability/partial/warnings + `--save`); `activity.cmd_rename` preview branch (mint token, write artifact, preview-only envelope) for `propose-write`.

---

## 2. CLI — `gcoach raw` (new `cli/garmin_coach_cli/commands/raw.py`)
All reads run under `sweep.fetch_under_contract`, emit `source="raw"` + `confidence` + `warnings`.

**Read/draft (live, safe):**
- `raw get <path> [--params k=v ...] [--save]` → `connectapi(path, params=...)`. GET-locked (no `--method`). Path validated per D1.
- `raw webproxy <path> [--save]` → `connectwebproxy(path)`.
- `raw download <path> --out <file>` → `download(path)`; bytes to `--out`. `--out` MUST be outside `memory/garmin` (refuse traversal/overwrite-into-memory); envelope reports size + sha256 only, not content.
- `raw graphql (--query-file <p> | --query @<json>) [--var k=v ...] [--save]` → `query_garmin_graphql({query,variables,operationName})`. **Rejects mutation ops (D2).** Logs op + var keys only.
- `raw reload <date>` → `request_reload(cdate)`; idempotent recompute of the user's own day (D4).
- `raw validate --endpoint-id <id> (--payload-file <p> | --refetch <get-args>) --shape <shape-id>` → offline shape check; on pass writes `validations/<id>.json` (unvalidated→validated) + matched/missing paths.
- `raw proposals list|show <id>` → read `memory/garmin/raw/proposals/`.

**Deferred write (designed, non-executing):**
- `raw propose-write --method <M> --path <p> [--body @<json>] --rollback-plan <text> [--preview|--confirm <token>]`: refuses without `--rollback-plan`; `preview` hits consent `raw_write`=deny → refuse unless explicitly enabled (kept deny), else mints destructive token + echo + writes proposal; `confirm` → **hard-stub refusal, no network reachable** (unit-tested).

Raw read `data` shape: `{source_endpoint, confidence, validated_against, payload, ...}` + envelope `source:"raw"`.

---

## 3. Writes via raw — READ/DRAFT only (restates Q1/D5)
Any undocumented write is consent-gated (`raw_write` deny, destructive), requires an explicit user rollback plan in preview, routed through gate token + echo, and **stubbed to not execute** (proposal artifact only). NOT live-tested. No safe synthetic convention exists for arbitrary endpoints → executing one breaks the safety invariant held every prior phase.

---

## 4. Selectable skill `garmin-raw-extension` (S31) + ref
`skills/garmin-raw-extension/SKILL.md` (frontmatter `requires.bins:["gcoach"]`, emoji 🧩). **Negative-space description** dominated by "Do NOT use" exclusions naming all 18 typed skills + daniels, with the single positive trigger: an athlete asks for Garmin data/a metric/an export/a reload that NO typed skill or `gcoach` command covers; raw data is LOWER-confidence until validated; never performs an undocumented write (proposal-only). First instruction: "if ANY typed skill fits, defer to it."

Ref `skills/knowledge/garmin/raw-extension.md`: confidence rubric + how to surface it; validation protocol; known-useful-uncovered-endpoints table (filled from SP-1); typed-wrapper proposal format; write-guardrail (proposal-only, rollback-required, never executed); catch-all selection rule. Add reciprocal "Do NOT use garmin-raw-extension for X" pointers into the 2–3 nearest typed skills ONLY if SP-3 shows over-capture.

---

## 5. Typed-wrapper expansion + confidence-tested parsers (§9 deliverable)
Demonstrate the full loop **raw fetch → validate → propose → promote (×1)** on a genuinely UNCOVERED pure-READ endpoint (D3):
- **Promote (committed):** the SP-1-chosen uncovered read endpoint (preferred: `gcoach activity export` via `download`, or an uncovered wellness/usersummary read) → a hand-written, unit-tested typed command labeled `confidence:"promoted"`.
- **Confidence-tested parsers:** small PURE parser functions + unit tests for representative payloads (the spec names activity details / workout targets / readiness). Each: assert validated shape, extract coaching fields, return `confidence` per rubric, and **fail-closed** (return `unvalidated`/null + warning, never fabricate) on shape mismatch. At least ONE parser serves the newly-promoted endpoint; fixtures sanitized from real probes.
- **Document (not promoted):** GraphQL-metric proposal + (if export isn't the promoted one) activity-export proposal as `proposals/` artifacts.

Tests (Phase-3 ended at 493): add `test_raw.py` (routing, path denylist, GET-lock, source/confidence labeling, `--out` outside memory, graphql mutation-reject), `test_raw_validate.py` (shape pass/fail, promotion record, laundering guard), `test_raw_propose_write.py` (rollback required, consent deny, confirm-stub never networks), `test_raw_parsers.py` (parsers incl. fail-closed). Target ≥530 green.

---

## 6. Sub-phases (sequential on the single instance; Developer self-test + independent Reviewer; full adversarial review on SP-3 selection + SP-5 write-stub)
- **SP-0 — Substrate (offline).** consent/gate/audit `raw_write` (deny+destructive); unit tests. **Exit:** 493 + new tests green; no existing-command behavior change; `consent show` lists `raw_write:deny`.
- **SP-1 — Live read probes + raw read CLI.** Implement `raw get/webproxy/download/graphql/reload`; run §0 probes; capture sanitized fixtures; pick the D3/D6 promotion candidate + the positive selection anchor. **Exit:** each subcommand returns a valid `source:"raw"`, `confidence:"unvalidated"` envelope; probes in REPORT.md; resilience verified (bad path → data:null+warning; 401 sim → exit3; graphql mutation → refused).
- **SP-2 — Validation harness + confidence ladder.** `raw validate`, shape fixtures, `validations/` records, promotion surfaced on re-fetch; `proposals list/show`. **Exit:** validated endpoint re-fetch shows `validated`+`validated_against`; laundering guard tested (trivial shape rejected).
- **SP-3 — Skill + ref + SELECTION verification (hard part).** Author skill + ref; deploy. **Live:** (a) POSITIVE — an uncovered-data ask selects `garmin-raw-extension` (selection proof = reads its SKILL.md; application proof = unique `gcoach raw <subcmd>` toolCall fingerprint in session JSONL; data-driven answer with confidence surfaced); (b) CROSS-NEGATIVES — ≥6 asks each covered by a typed skill (sleep, readiness, load, body-metrics, activity-edit, progress, race) do NOT select the catch-all. **Exit:** positive + all cross-negatives pass (session ids in REPORT.md); on over-capture, tighten description + reciprocal negatives + re-run.
- **SP-4 — Typed-wrapper promotion (×1) + confidence-tested parsers.** Hand-written typed command for the chosen uncovered read endpoint; 3 fail-closed parsers + tests; write the documented proposals. **Exit:** promoted command works live (read-only), `confidence:"promoted"`; parsers fail-closed; full suite ≥530 green; proposals present.
- **SP-5 — `raw propose-write` (non-executing) + sign-off.** Implement deferred-write surface; verify confirm NEVER networks. `docs/PHASE4-SIGNOFF.md`: amend the Phase-3 false "raw exists" note; before==after full-account snapshot proving Phase 4 wrote NOTHING (all live ops reads/today-reload, D4); 18→**19 selectable skills** + daniels; final test count. **Exit:** account byte-identical to pre-Phase-4 baseline; raw_write confirmed non-executing; engagement complete.

Order: SP-0 → SP-1 → SP-2 → SP-3 → SP-4 → SP-5 (sequential, no deploy/registry races).

---

## 7. Risks + mitigations
1. **Catch-all selection over-capture** (primary risk) — negative-space description (§4), reciprocal "Do NOT use" in neighbors, mandatory SP-3 cross-negatives (≥6), tighten/re-run loop; skill biased toward NOT firing (a false-negative is far cheaper than a false-positive steal).
2. **Confidence laundering** — shape specs are vetted fixtures (not free-form LLM input); `validate` requires non-trivial required-paths; `promoted` needs a real typed command + tests (agent-unreachable); ref forbids stating confidence the validator didn't grant.
3. **Raw endpoint instability / schema drift** — sweep degrade; parsers fail-closed; re-validate (twice) before any promotion; dated known-endpoints table.
4. **GraphQL PII leakage / mutation** — log op + var keys only; `--query-file` preferred; reject mutation ops (D2).
5. **Undocumented-write temptation** — read subcommands can't mutate (GET-lock/proxy-GET/mutation-reject); only write surface is `propose-write` = consent-deny + rollback-required + confirm-stubbed; audit refuses forged `raw_write`.
6. **`--out` abuse** — must be outside `memory/garmin`; refuse traversal; report sha256+size only.
7. **Path SSRF / non-Garmin host** — reject absolute non-Garmin URLs + `..`; warn on unknown.
8. **Docker NAT outbound flush** — remedy `systemctl restart docker` (carried from prior phases).

## 8. Disambiguation hazards (1 catch-all vs 18 + daniels)
Failure mode = over-selection. Hardest: "show me my X" where X is typed (HR→health-monitor, sleep→sleep-recovery, VO2max→load, badges→progress) — raw must DEFER. The ONE legitimate positive: "Garmin has a metric/export the coach doesn't surface" / "trigger a reload." Every SP-3 fixture set = positive + ≥6 cross-negatives; ships only if all pass.

### Critical files
- `cli/garmin_coach_cli/commands/raw.py` (NEW), `commands/__init__.py` (+`raw.register`), `gate.py` (+`raw_write` branch+destructive), `commands/consent.py` (+`raw_write`), `commands/audit.py` (+`raw_write` in WRITE_ACTIONS), `skills/garmin-raw-extension/SKILL.md` + `skills/knowledge/garmin/raw-extension.md` (NEW). Reuse unchanged: `sweep.py`, `jsonio.py`, `memstore.py`, `client_factory.py`; pattern ref `commands/activity.py`.
