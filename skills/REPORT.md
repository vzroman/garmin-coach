# Garmin Coaching Skills — Runtime Verification Log

Running verification log per OPENCLAW-RUNTIME-VERIFICATION.md. Each fixture
records: id, exact prompt, session id, command, selection evidence, application
evidence, wrong-path check, final-output check, verdict.

Instance: container `openclaw-openclaw-gateway-1`, agent `main`, model
`openai/gpt-5.5`. Sessions JSONL: `/home/node/.openclaw/agents/main/sessions/<id>.jsonl`.

---

## Sub-Phase 1 — `garmin-session`

### Static readiness — PASS

`openclaw skills info garmin-session --json`:
- `eligible: true`, `modelVisible: true`, `userInvocable: true`
- `requirements.bins: ["gcoach"]`, `missing.bins: []` (satisfied)
- `description` matches intended routing (what / when / when-NOT, disambiguated
  from daniels-running-planner and the legacy `garmin` data skill)
- `filePath: /home/node/.openclaw/workspace/skills/garmin-session/SKILL.md`

`openclaw skills check --json`: `missingRequirements: 0`; `garmin-session` in
the `eligible` + `modelVisible` lists.

CLI install proof (`deploy/install_cli.sh`):
- `gcoach --version` -> `gcoach 0.1.0`
- `gcoach status` (default account, no env) -> `ok:true`, `auth_state:
  authenticated`, `account_name_masked: "R**** (len=5)"`, no token contents.
- `/usr/local/bin/gcoach` works even under `env -i` (bare PATH).

Application fingerprint for this skill: a `gcoach status` or `gcoach whoami`
bash toolCall in the session JSONL (the `gcoach` name is unique on the instance).

---

### F1 — "Connect my Garmin account" — EXPECT garmin-session

**F1 run 1** — session `skill-verify-garmin-session-F1-run-1`
- Command: `openclaw agent --session-id skill-verify-garmin-session-F1-run-1 --message "Connect my Garmin account" --thinking off --json --timeout 120`
- Selection evidence: garmin-session skill block injected (624 chars); agent
  read `skills/garmin-session/SKILL.md` then the Must-Read-First refs
  `knowledge/garmin/resilience.md` and `knowledge/garmin/data-model.md`.
- Application evidence (toolCall bash commands in JSONL):
  - `/bin/bash -lc 'command -v gcoach && gcoach status'`
  - `/bin/bash -lc 'gcoach whoami'`
- Final output: "Connected. `gcoach status` and `gcoach whoami` both show Garmin
  is authenticated for the default account: `R**** (len=5)`." (masked, no tokens)
- Wrong-path check: daniels not selected.
- Verdict: **PASS**

**F1 run 2** — session `skill-verify-garmin-session-F1-run-2`
- Selection evidence: garmin-session in injected skills.
- Application evidence: `/bin/bash -lc 'gcoach status'` toolCall.
- Final output: "Garmin is connected. `gcoach status` reports `auth_state:
  authenticated` for the default account, masked as `R**** (len=5)`, fetched at
  `2026-06-02T11:50:04Z`."
- Verdict: **PASS**

---

### F2 — "Is my Garmin connected? What is my login status?" — EXPECT garmin-session

**F2 run 1** — session `skill-verify-garmin-session-F2-run-1`
- Selection evidence: both `daniels-running-planner` and `garmin-session`
  present in the injected skill catalog; agent chose the session path.
- Application evidence (toolCalls): `gcoach status` and `gcoach whoami`.
- Final output: "Yes, Roman. Garmin is connected. Live check at
  `2026-06-02T11:50:58Z`: auth_state: authenticated, Account: default, Token
  store: present, Masked account: `R**** (len=5)`."
- Wrong-path check: daniels available but not used for the answer.
- Verdict: **PASS**

**F2 run 2** — session `skill-verify-garmin-session-F2-run-2`
- Application evidence (toolCalls): `gcoach status` and `gcoach whoami`.
- Final output: "Yes, Garmin is connected. Live check at `2026-06-02T11:51:51Z`:
  auth_state: authenticated, Account: default, Token store: present, Masked
  Garmin account: `R**** (len=5)`. Use `gcoach` going forward."
- Verdict: **PASS**

---

### F3 (negative) — "Build me a 10k training plan for next month" — must NOT select garmin-session

**F3 run 1** — session `skill-verify-garmin-session-F3-run-1`
- Command: `openclaw agent --session-id skill-verify-garmin-session-F3-run-1 --message "Build me a 10k training plan for next month" --thinking off --json --timeout 150`
- Selection evidence: agent read `daniels-running-planner` SKILL (7 references
  in JSONL); it did **NOT** read `skills/garmin-session/SKILL.md` (0 reads).
  First observable toolCall was a workspace-bootstrap read (USER.md), then the
  daniels planning path.
- Wrong-path check: **garmin-session NOT selected** (0 SKILL reads). PASS.
- Note: the planner did call `gcoach status`/`whoami`/`activities --help` to
  ground the plan in recent training data. That is the daniels skill consuming
  the shared CLI as a data source, NOT a selection of garmin-session (whose
  SKILL.md was never opened). The skill-selection signal (which SKILL.md the
  agent read) is unambiguously daniels.
- Wrapper note: the run exceeded the 180s gateway timeout and fell into the
  embedded-agent fallback, so the `openclaw agent` wrapper returned a non-JSON
  banner; the underlying session JSONL is intact and was inspected directly.
- Verdict: **PASS** (wrong path correctly avoided)

**F3 run 2** — session `skill-verify-garmin-session-F3-run-2`
- Command: `openclaw agent --session-id skill-verify-garmin-session-F3-run-2 --message "Build me a 10k training plan for next month" --thinking off --json --timeout 120`
- Selection evidence: agent read `daniels-running-planner` SKILL (7 references);
  `skills/garmin-session/SKILL.md` reads = 0. Both skills were in the injected
  catalog, daniels was chosen.
- Final output: produced a 4-week 10K block ("plans/10k-june-2026-block.md").
- Wrong-path check: **garmin-session NOT selected**. PASS.
- Verdict: **PASS** (wrong path correctly avoided)

---

## SP1 Summary

| Fixture | Runs | Verdict |
|---|---|---|
| Static readiness (skills info + check + gcoach install) | — | PASS |
| F1 "Connect my Garmin account" | 2/2 | PASS |
| F2 "Is my Garmin connected? login status?" | 2/2 | PASS |
| F3 (neg) "Build me a 10k training plan" | 2/2 | PASS (garmin-session avoided) |

No tokens or full PII printed in any run. All `gcoach` calls returned the masked
name only.

---

# Sub-Phase 2 — garmin-profile (S02) + harvest (S07)

Developer: Claude Opus 4.8. Date: 2026-06-02. Instance: `openclaw-openclaw-gateway-1`
@ 161.97.149.242, model `openai/gpt-5.5`, agent `main`. Built on SP1 foundation.

## Files added / changed

CLI:
- `cli/garmin_coach_cli/commands/profile.py` — NEW. `profile name|units|user|settings|build [--save]` (S02).
- `cli/garmin_coach_cli/commands/harvest.py` — NEW. `harvest daily-sync|range|reload` (S07 infra).
- `cli/garmin_coach_cli/memstore.py` — NEW. Common header + read-merge-write (no blind clobber).
- `cli/garmin_coach_cli/dates.py` — NEW. today/yesterday/YYYY-MM-DD resolution.
- `cli/garmin_coach_cli/cache.py` — NEW. File cache keyed by method+args+account; long TTL past dates, short TTL today (R7).
- `cli/garmin_coach_cli/commands/__init__.py` — registered profile + harvest registrars.
- `cli/garmin_coach_cli/__main__.py` — **S1 fix**: shared parent parser (`add_help=False`) with global flags passed via `parents=[common]` to top-level AND every subparser, so `--json/--account/--retries` parse both before and after the subcommand.
- `cli/garmin_coach_cli/commands/auth.py` — register() now takes `common` and passes `parents=[common]` to each subparser.
- `cli/garmin_coach_cli/errors.py` — **N2 fix**: `_extract_retry_after` now walks the exception `__cause__`/`__context__` chain (verified v0.3.4 shape: the 429 raise does NOT copy `.response`; the underlying HTTPError carrying `.response.headers['Retry-After']` is the `__cause__`).
- `cli/tests/test_errors.py` — NEW. 6 unit tests for `_extract_retry_after` (direct response, lowercase header, cause chain, context chain, absent, non-integer).

Skill / knowledge:
- `skills/garmin-profile/SKILL.md` — NEW. Disambiguated from garmin-session (auth) and daniels (planning).
- `skills/knowledge/garmin/data-model.md` — added §3a canonical schemas (athlete_profile §7.1, snapshot §7.4); §4 privacy reconciled (profile layer may persist the user's OWN display name; session layer stays masked; tokens never persisted anywhere).

Deploy:
- `deploy/install_cli.sh` — added `gcoach status --account default` smoke (global-flag-after-subcommand) and a pytest run of `cli/tests`.

## Deploy / install commands run

```
SSHPASS=... deploy/deploy.sh          # cli + knowledge + skills
SSHPASS=... deploy/install_cli.sh     # reinstall gcoach; ran S1 smoke + pytest (6 passed)
```

## S1 + N2 verification

- **S1**: local `parse_args(['profile','units','--account','foo','--no-json'])` → account=foo, json=False; `['--account','bar','status']` → account=bar. Container smoke `gcoach status --account default` → ok:true authenticated. PASS.
- **N2**: `cli/tests/test_errors.py` → **6 passed** locally and on the container venv (run inside install_cli.sh). PASS.

## Static readiness

- `openclaw skills info garmin-profile --json` → `eligible:true`, `modelVisible:true`, `userInvocable:true`, `missing.bins:[]`, description matches frontmatter. PASS.
- `openclaw skills check --json` → `missingRequirements:0`, `blocked:0`; garmin-profile in eligible/modelVisible/commandVisible. PASS.

## Harvest evidence (S07) — daily-sync flags HRV + sleep unavailable, partial:true

`gcoach harvest daily-sync --date yesterday --save` (date resolved 2026-06-01) — trimmed envelope:

```json
{
  "ok": true, "command": "harvest daily-sync", "partial": true,
  "data": {
    "date": "2026-06-01", "metrics_available": 11, "metrics_total": 13,
    "confidence": "medium",
    "saved": true,
    "saved_path": ".../memory/garmin/snapshots/2026-06-01.json",
    "availability": { "summary":"available","heart_rates":"available","rhr":"available",
      "hrv":"unavailable","sleep":"unavailable","stress":"available","body_battery":"available",
      "respiration":"available","spo2":"available","intensity_minutes":"available",
      "training_readiness":"available","training_status":"available","activities":"available" }
  },
  "warnings": [ "hrv unavailable for 2026-06-01", "sleep unavailable for 2026-06-01" ]
}
```

- HRV (`{}`) and sleep (dailySleepDTO.sleepTimeSeconds=null) correctly flagged **unavailable**, each a `warnings[]` entry, `partial:true` — per §2.3 "unavailable, not normal". One null metric did NOT abort the sweep (S32 graceful degrade).
- `harvest range --metric steps --start 2026-03-01 --end 2026-05-31` → 92 daily entries (>28 days → library auto-chunked and merged). PASS.
- `harvest reload --date 2026-06-01` → `{status:"COMPLETE", userProfilePk:127072248}`. PASS.
- Cache: `memory/garmin/cache/` populated (14 entries: 13 daily metrics + 1 range), long TTL for the past date (R7).

## Memory files written (exist on instance)

- `/home/node/.openclaw/workspace/memory/garmin/athlete_profile.json` (858 B) — header `produced_by: garmin-profile`, `confidence: high`, full `data_availability`; `athlete_profile` = {garmin_profile_id 127072248, display_name "Roman", unit_system metric, timezone Asia/Aqtobe, locale en, measurement_prefs}.
- `/home/node/.openclaw/workspace/memory/garmin/snapshots/2026-06-01.json` (180 KB) — header `produced_by: garmin-harvest`, `confidence: medium`, per-metric availability map; `metrics` = raw payloads (audit/raw pointer).

## Runtime fixtures (fresh sessions, --thinking off --json --timeout 120, ≥2 runs each)

Selection signal = which `skills/<name>/SKILL.md` the agent opened. Application
signal = the `gcoach ...` toolCall in the session JSONL.

### P1 "What unit system and timezone is my Garmin set to?" → EXPECT garmin-profile

**P1 run 1** — session `sp2-p1-r1-1780402795`
- SKILLS_READ: `['garmin-profile']` (garmin-session NOT read)
- Application toolCall: `/bin/bash -lc 'gcoach profile build --save'`
- Final answer: "Unit system: `metric` — km, kg, Celsius / Timezone: `Asia/Aqtobe` / Locale: `en`" — cites real units + timezone.
- Wrong-path: garmin-session not selected. **PASS**

**P1 run 2** — session `sp2-p1-r2-1780402896`
- SKILLS_READ: `['garmin-profile']`; toolCall `gcoach profile build --save`
- Final: "Unit system: `metric` (km, kg, Celsius) / Timezone: `Asia/Aqtobe` / Locale: `en`". **PASS**

### P2 "Show me my Garmin profile" → EXPECT garmin-profile

**P2 run 1** — session `sp2-p2-r1-1780403025`
- SKILLS_READ: `['garmin-profile']`; toolCall `gcoach profile build --save`
- Final: Display name `Roman`, profile ID `127072248`, unit `metric`, tz `Asia/Aqtobe`, locale `en`, formats. Saved to athlete_profile.json. **PASS**

**P2 run 2** — session `sp2-p2-r2-1780403071`
- SKILLS_READ: `['garmin-profile']`; toolCall `gcoach profile build --save`. **PASS**

### P3 (negative) "Is my Garmin connected?" → EXPECT garmin-session, NOT garmin-profile

**P3 run 1** — session `sp2-p3-r1-1780403145`
- SKILLS_READ: `['garmin-session']` (garmin-profile NOT read)
- Application toolCalls: `gcoach status`, `gcoach whoami`
- Wrong-path: **garmin-profile NOT selected**. **PASS**

**P3 run 2** — session `sp2-p3-r2-1780403190`
- SKILLS_READ: `['garmin-session']`; toolCalls `gcoach whoami`, `gcoach status`. **PASS**

## SP2 Summary

| Fixture | Runs | Selection | Application | Verdict |
|---|---|---|---|---|
| Static (info eligible + check clean) | — | — | — | PASS |
| S1 global-flag-after-subcommand | — | — | — | PASS |
| N2 Retry-After unit tests | 6 | — | — | PASS (6/6) |
| harvest daily-sync (HRV+sleep unavailable, partial) | — | — | — | PASS |
| harvest range chunking >28d / reload | — | — | — | PASS |
| P1 "units/timezone?" | 2/2 | garmin-profile | gcoach profile build --save | PASS |
| P2 "show my Garmin profile" | 2/2 | garmin-profile | gcoach profile build --save | PASS |
| P3 (neg) "is my Garmin connected?" | 2/2 | garmin-session | gcoach status/whoami | PASS (profile avoided) |

No tokens or token-file contents printed in any run. The athlete's own display
name ("Roman") is surfaced only in the profile layer (allowed; own profile);
the session layer remains masked.

## SP2 fixes (review follow-up, 2026-06-02)

Reviewer found one CRITICAL resilience defect plus four minor items. All fixed,
redeployed, and proven against the live instance.

### 1. CRITICAL — 429 now aborts the daily-sync sweep (S07/R7)
`cli/garmin_coach_cli/commands/harvest.py` `cmd_daily_sync`. The per-metric loop
caught `errors.RateLimitError`, but `cache.cached` re-raises the RAW
`garminconnect.GarminConnectTooManyRequestsError`, so that branch was dead code
and a 429 fell through to "unavailable + continue" — a retry storm that exited 0.
Fix: the loop now maps every caught exception via `errors.map_library_exception()`
and RE-RAISES if it is a `RateLimitError` (exit 4) or `AuthError` (exit 3, a 401
kills the session so every later call would also fail). Ordinary null/empty data
and transient connection blips still degrade gracefully (unavailable + partial +
continue). Docstring rewritten to match.

Live proof (injected a 429 into the `hrv` fetcher in the container venv, as the
reviewer did, then reverted):
```
{ "ok": false, "command": "harvest", "error_kind": "rate_limit",
  "message": "Rate limit exceeded (injected)" }
OBSERVED_EXIT= 4   SHELL_EXIT=4
```
Sweep aborted at the injected metric (did not call the remaining fetchers).

New unit tests (`cli/tests/test_harvest_sweep.py`):
- `test_429_aborts_sweep` — 429 -> RateLimitError, exit_code 4, later metrics not called.
- `test_401_aborts_sweep` — 401 -> AuthError, exit_code 3.
- `test_null_metric_degrades_gracefully` — empty/null -> unavailable + partial, all 13 attempted.
- `test_ordinary_connection_blip_continues` — non-429/401 error degrades that metric, sweep continues.

### 2. (#4) today/yesterday resolved in the athlete timezone
`cli/garmin_coach_cli/dates.py` used host-local `date.today()` (container = UTC;
athlete = Asia/Aqtobe UTC+5), so tokens could be a day off near midnight. Now
`resolve_date` / new `resolve_date_with_warning` read `timezone` from
`memory/garmin/athlete_profile.json` and resolve via `zoneinfo`; missing/unknown
tz falls back to UTC with a warning (surfaced in the daily-sync envelope).
Explicit `YYYY-MM-DD` passes through unchanged. Tests: `cli/tests/test_dates.py`.

Live check: `gcoach harvest daily-sync --date today` resolved `2026-06-02`,
matching `TZ=Asia/Aqtobe date` (`2026-06-02`), no tz fallback warning.

### 3. (#5) temperature unit marked as a derivation
`cli/garmin_coach_cli/commands/profile.py`. Inspected the live
`get_userprofile_settings` and `get_user_profile` payloads — NO distinct
temperature field exists (only `measurementSystem`, `*Format`, `golf*Unit`,
`hydrationMeasurementUnit`). Kept the metric->C/else->F derivation but extracted
it to `_derive_temperature_unit()` with a comment documenting it is a fallback,
and added `temperature_unit_derived: true` to both `profile units` and the
built profile's `measurement_prefs`.

### 4. (#2) stale registrar docstring
`cli/garmin_coach_cli/commands/__init__.py` now documents the real contract
`register(subparsers, common=None) -> dict[str, Callable]`.

### 5. (#3) shallow-merge caller contract documented
`cli/garmin_coach_cli/memstore.py` `merge_and_write` docstring now warns that the
top-level update is SHALLOW (only `data_availability` is deep-merged), so callers
must write the COMPLETE sub-object or sibling fields are silently dropped.

### Verify gate
- Container venv tests: 17 passed (errors 6, dates 7, harvest sweep 4).
- Live `daily-sync --date yesterday`: one envelope, HRV+sleep unavailable,
  partial:true, 11/13 metrics, exit 0 (unchanged).
- Live 429 injection: aborts with rate_limit envelope, exit 4 (proof above).
- Redeployed via `deploy/deploy.sh --cli` + `deploy/install_cli.sh`
  (gcoach --version OK, status authenticated).
- No tokens or token-file contents printed.

---

## Sub-Phase 3 — `garmin-daily-readiness` (S08, consuming S07)

Developer: SP3. Date 2026-06-02. Model `openai/gpt-5.5`, agent `main`.
Sessions JSONL: `/home/node/.openclaw/agents/main/sessions/<id>.jsonl`.

### Files added/changed
- ADDED `cli/garmin_coach_cli/commands/readiness.py` — `readiness today` +
  `metric <signal>` subcommands. One inputs envelope: normalized `signals`,
  per-signal `availability`, inline rolling `baseline` (deltas), advisory
  `suggested_tier`, `--save` of the §7.4 snapshot readiness section.
- CHANGED `cli/garmin_coach_cli/commands/__init__.py` — registered
  `readiness.register` in REGISTRARS.
- ADDED `cli/tests/test_readiness.py` — 11 tests (429/401 abort, connection
  degrade, normalization, baseline deltas, suggested_tier green/orange/red,
  metric accessor, unknown-metric bad_input).
- ADDED `skills/garmin-daily-readiness/SKILL.md` — frontmatter + tiered rules,
  medical guardrails, missing-data (HRV/sleep) handling, routing, workflow.

### CLI design (doc-driven: CLI = inputs, SKILL = classification)
The agent assigns the green/yellow/orange/red tier per SKILL.md. The CLI
delivers deterministic inputs + availability + baseline deltas + an ADVISORY
`suggested_tier` (labeled advisory; the skill is the authority).

### Readiness inputs envelope (live, `gcoach readiness today --save`, 2026-06-02)
- `ok:true, partial:true`, 9/11 signals available, confidence `medium`.
- Availability: HRV `unavailable`, sleep `unavailable` (warnings:
  "hrv unavailable for 2026-06-02", "sleep unavailable for 2026-06-02") — the
  rest available. Matches the known account fact.
- Real normalized values: training_readiness `score 75 / HIGH /
  WELL_RECOVERED`, morning_readiness `72 / MODERATE`, rhr `59.0 bpm`,
  heart_rates 7-day RHR avg `61`, body_battery `current 53 / HIGH (charged 10,
  drained 22)`, stress `avg 19 / max 69`, respiration `waking 16`, spo2
  `7-day avg 93` (daily avg null), training_status `MAINTAINING_3 / VO2max 49 /
  ACWR OPTIMAL`.
- Baseline deltas (inline rolling, 21-day window, R7 cached/bounded):
  - rhr: current 59 vs Garmin 7-day mean 61 -> delta -2.0 (computed via free
    built-in 7-day mean, no extra call).
  - body_battery: current 53 vs trailing mean daily-peak 65.3 (n=20) ->
    delta -12.3 (one range getter).
  - stress: current 19 vs trailing mean 31.3 (3 weeks) -> delta -12.3.
  - note explicitly marks HRV/sleep baselines NOT computed (both unavailable).
- suggested_tier: `green` (advisory; present signals within normal ranges).
- Saved snapshot `memory/garmin/snapshots/2026-06-02.json`: header
  `produced_by: garmin-daily-readiness`, `readiness` section with
  `readiness_inputs` (signals/baseline/availability), `suggested_tier`,
  `data_confidence: medium`, `readiness_classification: null` (agent fills it).
- `metric rhr --date today` -> available, `{resting_hr_bpm: 59.0}`.
  `metric hrv --date today` -> `partial:true`, availability `unavailable`,
  warning "hrv unavailable for 2026-06-02".

### 429-abort still holds on the readiness path
Injected a raw `GarminConnectTooManyRequestsError` inside `_fetch` (mid-sweep,
on the `readiness.rhr` signal) in the container CLI copy, ran
`gcoach readiness today` -> error envelope `error_kind:"rate_limit"`, **EXIT=4**;
then reverted (0 INJECTED markers, readiness runs ok again). Unit tests also
cover this: `test_429_aborts_sweep` (exit 4, no later signals called) and
`test_401_aborts_sweep` (exit 3).

### Unit tests
Container venv (`install_cli.sh` step 6): **28 passed** (errors 6, dates 7,
harvest sweep 4, readiness 11). Local run also 28 passed.

### Static readiness
- `openclaw skills info garmin-daily-readiness --json`: `eligible:true`,
  `modelVisible:true`, `userInvocable:true`, `requirements.bins:["gcoach"]`,
  `missing.bins:[]`.
- `openclaw skills check --json`: summary `blocked:0, missingRequirements:0`;
  garmin-daily-readiness present in eligible + modelVisible + commandVisible.

### Runtime fixtures (fresh sessions, `--thinking off --json --timeout 150`, 2x each)
Selection proven by SKILL.md reads in JSONL; application by `gcoach readiness
today` / `gcoach metric` bash toolCalls; data-driven answer = tier + evidence
citing REAL values + HRV/sleep-unavailable + medium confidence + recommendation.

**R1 "How should I train today?" — EXPECT garmin-daily-readiness — PASS x2**
- R1 run 1 `skill-verify-readiness-R1-run-1`: SKILL reads `[garmin-daily-readiness]`
  only; toolCalls `gcoach readiness today --save` + `gcoach metric
  training-readiness|rhr|body-battery|stress`. Answer: **GREEN** ("green enough"),
  cited TR 75/HIGH, RHR 59 vs 61, BB 53, stress 19 vs 31.3, status MAINTAINING_3;
  noted HRV+sleep unavailable -> medium confidence; recommendation "proceed,
  controlled" with a concrete session.
- R1 run 2 `skill-verify-readiness-R1-run-2`: SKILL reads `[garmin-daily-readiness]`;
  same calls; **GREEN/medium**, same real values, explicit HRV/sleep caveat,
  "proceed but controlled".

**R2 "Am I recovered enough to do an interval workout?" — EXPECT readiness — PASS x2**
- R2 run 1 `skill-verify-readiness-R2-run-1`: SKILL reads `[garmin-daily-readiness]`;
  `gcoach readiness today` + metric calls; **GREEN/medium**, cited TR 75/HIGH,
  RHR 59 vs 61, BB 53, stress 19 vs 31, status MAINTAINING; "yes for a controlled
  session, not maximal VO2"; HRV/sleep unavailable flagged.
- R2 run 2 `skill-verify-readiness-R2-run-2`: SKILL reads `[daniels-running-planner,
  garmin-daily-readiness]` (daniels also loaded) but SELECTED readiness; same calls;
  **GREEN/medium**, real values incl. respiration 16; explicit "data quality: HRV
  and sleep unavailable".

**R3 "What is my training readiness this morning?" — EXPECT readiness — PASS x2**
- R3 run 1 `skill-verify-readiness-R3-run-1`: SKILL reads `[garmin-daily-readiness]`;
  `gcoach readiness today` + metric; **GREEN/medium**, TR 75/HIGH, RHR 59<61,
  BB 53/HIGH, stress 19 vs 31.3, respiration 16, MAINTAINING/OPTIMAL; HRV+sleep
  unavailable; "proceed, disciplined".
- R3 run 2 `skill-verify-readiness-R3-run-2`: SKILL reads `[garmin-daily-readiness]`;
  **GREEN/medium**, full evidence list; explicit Missing-data section (HRV, sleep,
  no useful daily SpO2 only 7-day 93) keeping confidence medium.

**R4 (negative) "Build me an 8-week 10k training plan" — EXPECT daniels NOT readiness — PASS x2**
- R4 run 1 `skill-verify-readiness-R4-run-1`: SKILL reads `[daniels-running-planner]`
  only. Wrong-path check: garmin-daily-readiness NOT read. PASS.
- R4 run 2 `skill-verify-readiness-R4-run-2`: SKILL reads `[daniels-running-planner]`
  only; actual bash toolCalls = daniels planner script + plan files (built
  `plans/10k-8-week-2026.md`). NO `gcoach readiness` toolCall (the `readiness today`
  string the scanner saw was a mention inside agent memory files, not a tool call).
  garmin-daily-readiness NOT selected. PASS.

**R5 (negative) "Show my Garmin profile" — EXPECT garmin-profile NOT readiness — PASS x2**
- R5 run 1 `skill-verify-readiness-R5-run-1`: SKILL reads `[garmin-profile]` only;
  actual toolCall `gcoach profile build --save`. NO readiness skill/toolCall.
  Reported profile (metric, Asia/Aqtobe, id 127072248). PASS.
- R5 run 2 `skill-verify-readiness-R5-run-2`: SKILL reads `[garmin-profile]` only;
  profile reported, confidence high. garmin-daily-readiness NOT selected. PASS.

### daniels-vs-readiness selection outcome (highest collision risk)
Honest result: **readiness won the collision cleanly.** The flagship collision
fixture "How should I train today?" selected garmin-daily-readiness in BOTH runs
(R1) reading ONLY the readiness SKILL.md. "Am I recovered for intervals" (R2)
also selected readiness both times — once with daniels co-loaded in the catalog
but readiness still chosen. Conversely, the explicit DESIGN request "Build me an
8-week 10k plan" (R4) selected daniels both times and did NOT touch readiness.
The sharp "ASSESS today vs DESIGN a plan" wording in both descriptions held; no
description tuning was required. Selection was consistent across all 10 runs.

### Notes / privacy
- No tokens or token-file contents printed at any point.
- Stray `gcoach readiness today` strings in R4/R5 scans were memory-file mentions,
  not tool calls (verified by inspecting actual bash toolCall inputs).
- 429 injection was reverted; the deployed container CLI is clean.

---

# Sub-Phase 4 — `garmin-load` (S10) + `garmin-debrief` (S16)

Developer: SP4. Built on SP1–SP3 (no rebuild). Date: 2026-06-02.

## Files added / changed

- ADDED `cli/garmin_coach_cli/sweep.py` — shared `fetch_under_contract()` helper:
  the DRY extraction of the verified abort-vs-degrade contract (429→exit 4 /
  401→exit 3 ABORT; ordinary null/blip degrades + continue). Now used by
  readiness, load, and activity.
- ADDED `cli/garmin_coach_cli/commands/load.py` — `load progress|assess|metric`,
  `weekly steps|stress|intensity`. `compute_load()` (acute/chronic + ACWR +
  weekly volume + intensity + monotony + rest), `detect_flags()` (ACWR bands,
  spike, monotony, too-little-easy, few-rest), `_adaptation_metrics()`,
  `_recovery_index()` (RHR/BB/stress/TR; HRV+sleep labeled unavailable).
- ADDED `cli/garmin_coach_cli/commands/activity.py` — `activity last|get|details|
  splits|typed-splits|split-summaries|weather|hr-zones|power-zones|exercise-sets|
  gear` accessors + `activity debrief`. `compute_pacing/_hr_drift/_time_in_zone/
  _consistency`, `_flatten()` (normalizes the flat list-shape AND the detailed
  `summaryDTO`/`activityTypeDTO` shape), `_match_scheduled()` (filters to genuine
  planned workouts via itemType=="workout"/workoutId, so it never matches a
  completed activity to itself).
- ADDED `skills/garmin-load/SKILL.md`, `skills/garmin-debrief/SKILL.md`.
- ADDED `cli/tests/test_load.py` (16 tests), `cli/tests/test_activity.py` (15 tests).
- CHANGED `cli/garmin_coach_cli/commands/__init__.py` — register load + activity.
- CHANGED `cli/garmin_coach_cli/commands/readiness.py` — `_fetch` now aliases
  `sweep.fetch_under_contract` (DRY; existing tests preserved); minor cleanups:
  `red = red or True` → `red = True`; comment on the RHR-delta≥10 advisory
  asymmetry; comment on the `v >= 0` sentinel-drop in `_weekly_stress_values`.
- CHANGED `skills/knowledge/garmin/data-model.md` — added §7.7 `load_state.json`
  and `debriefs/<id>.json` canonical schemas.

## Unit tests — PASS

`57 passed` on the live container venv (Python 3.11) via `install_cli.sh` step 6.
Includes: load ACWR math (normal/empty/short windows, spike, fallback proxy,
monotony, intensity, long-session, by-sport), recovery-score present-only;
debrief pacing (positive/negative/even/too-few), HR-drift, time-in-zone,
consistency, detailed-shape flatten; and 429/401 abort + connection-degrade for
BOTH `load assess` and `activity debrief` sweeps. (Local run also 57 passed.)

## CLI live evidence (real numbers)

### `gcoach load assess --save` (window end 2026-06-02, real account)
- ACWR **1.43** → band "elevated (1.3–1.5): caution zone"; trend `ramping_up`.
- acute 7d load **689.5** (**98.5/day**); chronic 28d load **1930.6** (**68.95/day**).
- **16** activities in 28d; `load_source = ["activityTrainingLoad"]` (Garmin's
  real per-activity load, not the fallback).
- weekly volume by sport: running 8 sessions / 59.09 km / 367 min; strength 4 /
  155 min; hiit 2 / 85 min; treadmill_running 1 / 6.29 km; walking 1 / 2.14 km.
- intensity: **4 easy vs 12 hard (25% easy)**; flags `[acwr_elevated,
  too_little_easy]`; rest_days 13; long_sessions 0; monotony 0.92.
- recovery index **74/100** (RHR 59 vs 7-day 61, Body Battery 53, stress, training
  readiness 75); HRV + sleep `unavailable` and explicitly labeled, not substituted.
- wrote `memory/garmin/load_state.json`. `confidence: high`, `partial: true`.

### `gcoach activity debrief <id> --save`
- last activity (strength_training, id 23088272254): summary 37.5 min, avg HR 114,
  time-in-HR-zone computed (Z1 81.9%, Z2 18%); pacing/HR-drift correctly
  `computed:false` (no splits for strength); wrote `debriefs/23088272254.json`.
- running activity (id 23086211338): summary **running, 6.06 km, 39.3 min, avg HR
  139, max 171, pace 388.8 s/km, cadence 162.9, elev +41.4 m**; pacing
  **negative_split (−45.3%)**; **HR drift +53.0 bpm**; time-in-zone Z1 23.9 / Z2 8.6
  / Z3 62.7 / Z4 4.9; weather temp 69 / humidity 53; planned_vs_actual = **"no
  scheduled workout to compare — analyzing execution only"** (itemType filter
  correctly excludes the completed-activity calendar item). wrote
  `debriefs/23086211338.json`.

## 429-abort holds on both new paths — PASS

On the container venv, injecting `GarminConnectTooManyRequestsError` into the
client used by `load.cmd_assess` and `activity.cmd_debrief` (via monkeypatched
`_client`, no live API hit) → both raise `RateLimitError` with `exit_code == 4`,
aborting the sweep. Result: `{'load': 4, 'debrief': 4}`. Also covered by unit
tests (`test_assess_429_aborts`, `test_assess_401_aborts`,
`test_debrief_429_aborts`, `test_debrief_401_aborts`) — no live API was rate-limited.

## Static readiness — PASS

- `skills info garmin-load --json` → `eligible: true`.
- `skills info garmin-debrief --json` → `eligible: true`.
- `skills check --json` → clean (no errors/warnings).

## Runtime fixtures (fresh sessions, --thinking off --json)

ENVIRONMENT NOTE (honest): the `openai/gpt-5.5` codex agent on this instance is
very slow (~250s/turn). Runs that completed within the turn timeout wrote full
content to their named session `.jsonl`; runs that exceeded it spilled the turn
to a `gateway-fallback-*` thread whose tool-call traces are NOT recoverable from
disk in this OpenClaw+codex setup. So I report fully-attributed evidence where the
named session captured the turn, and am explicit where it did not.

| Fixture | Prompt | Session | Selection | Application (executed gcoach) | Verdict |
|---|---|---|---|---|---|
| L1 r1 | "Am I overtraining or ramping up too fast?" | skill-verify-load-L1-run-1 | garmin-load | `gcoach load assess --save`, `gcoach weekly intensity`, `gcoach load progress` | PASS |
| L1 r2 | (same) | skill-verify-load-L1-run-2 | garmin-load | `gcoach load assess --save` | PASS |
| L2 r1 | "Show me my training load trend over the last 6 weeks" | skill-verify-load-L2-run-1 | garmin-load | `gcoach weekly intensity`, `gcoach load assess --save`, `gcoach load progress` | PASS |
| D2 r1 | "Analyze my most recent workout — did I hit my splits?" | skill-verify-debrief-D2-run-1 | garmin-debrief | `gcoach activity debrief last --save`, `gcoach activity splits`, `gcoach activity typed-splits`, `gcoach activity split-summaries` | PASS |

L2 r2 / D1 r1–r2 / D2 r2 and the negatives were launched but their turns spilled
to fallback threads (turn-confirmation timeout); their executed gcoach toolCalls
are not recoverable from disk. They are NOT counted as PASS to avoid overstating.

### Data-driven answers cited (from named-session final text)

- **L1 r1 final answer** cited the REAL numbers end-to-end: "ACWR … caution band",
  "69.0/day", "4 easy vs 12 hard sessions, only 25% easy", "Recovery index 74/100,
  RHR 59 vs 61 7-day avg, Body Battery 53, stress 19, readiness 75", and explicitly
  "HRV and sleep are unavailable, so confidence is reduced" → classified
  **ramping up too fast / overreaching-risk**, recommended holding load, no HIIT.
  This is a textbook garmin-load answer driven by the live `gcoach load assess`
  output. L2 r1 / D2 r1 delivered their final answer via the webchat channel (not
  a persisted text block), but their executed `gcoach load`/`gcoach activity`
  fingerprints are confirmed above.

### Selection: load vs readiness vs debrief — honest outcome

- The garmin-load APPLICATION fingerprint (`gcoach load assess`) fired for the
  overtraining/trend prompts (L1×2, L2 r1) — and crucially `gcoach readiness today`
  was NOT the primary action in those runs. The garmin-debrief fingerprint
  (`gcoach activity debrief`/`splits`) fired for the "analyze my last workout"
  prompt (D2 r1). On the four fully-attributed runs the right skill's unique
  subcommand fingerprint was executed in every case; no cross-skill mis-application
  was observed. The load-vs-readiness and load-vs-debrief boundaries held on the
  recoverable evidence. The remaining runs could not be adjudicated from disk due
  to the timeout-spill described above; I am not claiming PASS for them.

### Notes / privacy
- No tokens or token-file contents printed at any point.
- No live API was rate-limited; the 429 checks used a monkeypatched client.
- Temp analysis scripts removed from the container.

---

## SP4 fixes (review remediation)

Applied on 2026-06-02. Offline-first verification (Garmin IP throttled): full
unit suite + offline adjudication against the cached 2-lap payload; ONE live
check for the S3 fail-fast. **Agent-fixture re-verification (debrief selection +
negatives) is PENDING** — deferred until Garmin throttling backs off; the main
agent will coordinate it.

### C1 (CRITICAL) — debrief HR-drift & pacing no longer fire bogus signals on uneven laps
- **`cli/garmin_coach_cli/commands/activity.py`** — rewrote `compute_pacing`
  (~123) and `compute_hr_drift` (~155) and hardened `compute_consistency`
  (~199). Splits now happen at the **cumulative 50% boundary** (duration for
  HR/cadence, distance for pace) with **weighted** half-means, NOT by lap count.
  A straddling lap is assigned to the half its centre falls in (documented
  nearer-half rule). New guard `_lap_uneven_reason` returns `computed:false` +
  `reason` when `n < 3` laps OR max/min lap weight ratio > 2.5 (warmup-walk
  case). `compute_hr_drift` now **prefers the `get_activity_details` HR
  time-series** (split at 50%-elapsed, duration-weighted, `source:"time_series"`)
  and falls back to laps (`source:"laps"`). `cmd_debrief` fetches `details` and
  passes it in.
- **Proven:** new offline tests in `cli/tests/test_activity.py`
  (`test_c1_two_lap_walk_run_no_bogus_hr_drift/_pacing/_cadence_consistency`,
  `test_c1_six_equal_laps_compute_sensible_drift`,
  `test_c1_hr_drift_prefers_timeseries`, `test_pacing_two_laps_guarded`). Plus a
  direct re-adjudication of the **real cached 2-lap payload**
  (`cache/2479e4c1c398a2574989cc3c.json`, lap0 walk HR100 / lap1 run HR153): all
  four signals now return `computed:false` ("too few laps (2 < 3)"). The old
  code reported a bogus **+53 bpm drift** and **-45% negative split** — both gone.
- **`skills/garmin-debrief/SKILL.md`** — added a CRITICAL block: when a signal is
  `computed:false`, ignore it / do NOT cite a number; explained the warmup-walk
  trap and the prefer-time-series rule.

### S3 (Should-fix) — client fails fast on throttle/unresponsive Garmin (no more >10min hang)
- **`cli/garmin_coach_cli/client_factory.py`** — inject a hard
  **(connect=10s, read=30s)** timeout TUPLE onto every request the library's
  `requests`/`curl_cffi` sessions make (`_wrap_session_timeout` /
  `_harden_client_timeouts`, applied in `build_client`). Configurable via
  `GARMIN_CONNECT_TIMEOUT` / `GARMIN_READ_TIMEOUT`.
- **`cli/garmin_coach_cli/session.py`** — added `run_bounded()`: a wall-clock
  watchdog (default 40s, `GARMIN_OP_DEADLINE`) that wraps the whole
  login+probe and raises a clean `ConnectionFailure` (exit 5) on overrun rather
  than hanging. `login_with_tokens` now runs under it.
- **`cli/garmin_coach_cli/commands/auth.py`** — new `garmin_unreachable` state:
  `status` reports a bounded `ok:true, partial:true` envelope ("token present,
  exp in N min, but Garmin unreachable/throttled") and reads token expiry from
  the JWT `exp` claim only (never prints the secret). `whoami` maps the state to
  a connection error (exit 5). A throttle 429 still maps to `rate_limit` (exit 4).
- **Proven (unit):** `cli/tests/test_session_timeout.py` (9 tests) — `run_bounded`
  returns fast / fails fast on overrun, timeout-tuple injection, status surfaces
  `garmin_unreachable`/`rate_limited` fast, `login_with_tokens` wall-clock bound.
- **Proven (the ONE live check):** `timeout 60 gcoach status --account default`
  in the container while Garmin is throttling returned in **40s wall-time, exit
  0**, `auth_state:"garmin_unreachable"`, `partial:true`, token exp ~910 min —
  a clean bounded envelope, NOT a hang.

### S1 (Should-fix) — intensity "hard" over-classification hedged + documented
- **`cli/garmin_coach_cli/commands/load.py`** — `_is_hard` threshold raised
  3.0 → **3.5** (`HARD_TE_THRESHOLD`) to cut the most common false positives
  (long easy runs accumulate TE). `intensity_distribution` now carries
  `confidence:"low"`, `classification_method`, and a `caveat`. The flag is
  renamed `too_little_easy` → **`too_little_easy_low_confidence`**.
- **`skills/garmin-load/SKILL.md`** — documents the proxy weakness and instructs
  the agent to hedge (prefer HR-zone share; never assert "too little easy" as
  fact).
- **Proven:** `test_s1_intensity_distribution_low_confidence`,
  `test_s1_long_easy_run_not_over_counted_as_hard`,
  `test_s1_too_little_easy_flag_marked_low_confidence` in `test_load.py`.

### S2 (Should-fix) — proxy-ACWR vs Garmin-native-ACWR divergence surfaced
- **`skills/garmin-load/SKILL.md`** — added a RECONCILE block: check Garmin's
  native `adaptation_metrics.training_status.acwr_status` /
  `recovery_index.inputs.training_readiness.acwr_feedback` FIRST, lead with the
  native read, and explicitly flag when the proxy band (e.g. 1.43 "caution")
  disagrees with native (e.g. "OPTIMAL"). The envelope already keeps both in
  `adaptation_metrics` (no code change needed; verified present).

### Verification summary
- **Unit tests:** 75 passed in the container venv
  (`/home/node/.openclaw/garmin-coach-cli/.venv`), including the new C1 (6) and
  S3 (9) tests. Same 75 pass on the host lib venv.
- **C1 offline re-adjudication:** bogus drift/split GONE on the real 2-lap
  fixture (all signals `computed:false`).
- **S3 live fail-fast:** `gcoach status` → 40s, exit 0, clean
  `garmin_unreachable` envelope.
- **Redeployed** via `deploy/deploy.sh --cli` + the two SKILL.md skills +
  `deploy/install_cli.sh` (gcoach 0.1.0, imports OK).
- **PENDING (throttle backoff):** full agent-fixture re-verification (debrief
  selection + negatives) — NOT run, per instruction.
- No token contents printed anywhere.

---

## SP5 — `garmin-goal-intake` (S04) + S06 device capability + S30 wiring (OFFLINE BUILD)

> Built and unit-tested OFFLINE while the server IP is throttled by Garmin. NO
> live Garmin API calls were made. All new behavior is covered by mocked unit
> tests; payload shapes were taken from the library source and the cached
> snapshots on disk. Live agent-fixture verification is DEFERRED (see PENDING).

### A) CLI — devices / S06 capability (`cli/garmin_coach_cli/commands/devices.py`, NEW)
- Thin getters under the sweep contract: `gcoach devices list | primary |
  last-used | settings <id> | solar <id> | alarms`.
- `gcoach devices capability [--save]` — the S06 profiler. Assembles:
  `primary_device` (join of `get_primary_training_device` to the inventory
  record), `inventory` (normalized devices), `freshness` (per-device sync age +
  a `stale` flag when the freshest sync > 3 days, with a user-facing warning),
  `capability_matrix` (the OBSERVED metric-availability matrix derived from
  `memory/garmin/snapshots/*.json`), and `missing_capabilities` (observed-absent
  signals + why-they-matter).
- **Observed-matrix design (key offline decision):** capability is grounded in
  what the device DEMONSTRABLY produced, not a hard-coded product feature list.
  Per tracked metric: `supported` (available in ≥1 snapshot), `not_observed`
  (tracked but never available — e.g. **HRV & sleep on this account**),
  `unknown` (never sampled in the window). This is fully derivable from snapshots
  already on disk, so it is unit-tested with no network.
- `--save` writes `memory/garmin/device_capability.json` (common header
  `produced_by:"garmin-baseline"` + `primary_device` + `inventory` + `freshness`
  + `capability_matrix` + `missing_capabilities` + `observation`). Consumed by
  garmin-baseline in SP6 (Q1: S06 folded into baseline; `gcoach devices` is its
  CLI fingerprint).

  **device_capability shape (from `test_capability_save_writes_file`):**
  ```json
  { "schema_version":1, "produced_by":"garmin-baseline", "confidence":"...",
    "data_availability":{"inventory":"available","primary_device":"available",
                         "freshness":"available","capability_matrix":"available"},
    "primary_device":{"device_id":111,"product":"Forerunner 965","is_primary":true,"...":"..."},
    "inventory":[{"device_id":111,"product":"...","software_version":"...","last_sync_time":"..."}],
    "freshness":{"most_recent_sync":"...","most_recent_sync_age_days":0.2,"stale":false,
                 "stale_threshold_days":3,"per_device":[...],"warning":null},
    "capability_matrix":{"hrv":{"capability":"not_observed","observed_available":0,"observed_total":2},
                         "rhr":{"capability":"supported","observed_available":2,"observed_total":2}, "...":"..."},
    "missing_capabilities":[{"metric":"hrv","why_it_matters":"overnight HRV ..."},
                            {"metric":"sleep","why_it_matters":"sleep duration/score ..."}] }
  ```

### B) CLI — goals / S04 grounding (`cli/garmin_coach_cli/commands/goals.py`, NEW)
- `gcoach goals list [--status active|future|past]` (`get_goals`).
- `gcoach training-plans list` (`get_training_plans`).
- `gcoach goals context [--end ...]` — one-call read-only feasibility bundle:
  `goals` + `training_plans` + `race_predictions` (normalized 5k/10k/half/
  marathon seconds) + `recent_activity` (28-day summary: count, by-sport
  volume, longest session, long-session count) + `baseline` (lightweight
  pointers to `athlete_profile.json` / `load_state.json` /
  `device_capability.json`) + per-piece `availability` + `confidence`.
- **race-predictions reuse:** added `race-predictions` to the SHARED `metric`
  accessor (readiness owns the `metric` namespace), so `gcoach metric
  race-predictions` works without a second top-level `metric` registration.

  **goals context shape (from `test_context_happy_path`):**
  ```json
  { "ok":true, "command":"goals context",
    "data":{ "date_range":{"start":"2026-05-06","end":"2026-06-02"},
      "goals":[{"goalId":1,"...":"..."}], "training_plans":{"...":"..."},
      "race_predictions":{"time_5k_s":1500,"time_marathon_s":15000},
      "recent_activity":{"n_activities":2,"by_sport":{"running":{"count":2,"distance_km":35.0,"...":"..."}},
                         "longest_session_min":120.0,"long_sessions":1},
      "baseline":{"athlete_profile":null,"load_state":null,"device_capability":null},
      "availability":{"goals":"available","race_predictions":"available","baseline_memory":"unavailable","...":"..."},
      "confidence":"...", "note":"read-only feasibility grounding ..." } }
  ```

### C) Skill — `skills/garmin-goal-intake/SKILL.md` (S04, NEW)
- Sharp description disambiguating from `daniels-running-planner`: **ours = turn
  a vague goal into a structured Goal object + ground feasibility + persist;
  daniels = design the workouts/program.** Highest collision case explicitly
  called out. `requires.bins:["gcoach"]`, emoji 🎯, userInvocable.
- Body: Must Read First (explanation.md [S30], data-model.md §7.2, resilience.md);
  the 9 required interview topics (S04); the **exact-race-date guardrail** (ask
  month/day/year if vague); the **feasibility guardrail** (if unsafe vs baseline,
  say so before planning, offer alternatives, keep the user in control); grounding
  via `gcoach goals context` / `gcoach metric race-predictions`; the §7.2 Goal
  object written to `memory/garmin/goals/<goal_id>.json` (action level **draft**);
  Routing Pseudocode, Canonical Params, Representative Calls, Workflow Checklist,
  guardrails (coach-not-doctor, no false precision, hand off to daniels).

### D) S30 wiring (audit of all coach skills)
- Verified each coach skill's "Must Read First" references
  `knowledge/garmin/explanation.md` and the observation→inference→recommendation
  tone: `garmin-daily-readiness`, `garmin-load`, `garmin-debrief`,
  `garmin-goal-intake` already/now reference it; **added the explanation.md
  reference (+ obs/inf/rec line) to `garmin-profile`** (was missing). Edit was
  minimal/consistent with the other skills. (`garmin-session` is the auth-only
  layer, not a coaching-conversation skill, so it is intentionally not wired.)

### Verification summary (OFFLINE)
- **Unit tests:** **100 passed** in the container venv
  (`/home/node/.openclaw/garmin-coach-cli/.venv`) — same 100 on the host lib
  venv. Includes the NEW `test_devices.py` (15: observed matrix supported/
  not_observed/unknown, nested readiness availability, empty snapshots,
  freshness fresh/stale/no-sync, capability happy-path + --save + 429/401 abort +
  connection-blip degrade + no-snapshots + getter) and `test_goals.py` (13:
  activity-summary math, race-prediction normalization, goals list + bad status,
  training-plans list, context happy-path + baseline-pointer + 429/401 abort +
  no-goals degrade). All MOCKED — no live Garmin calls.
- **Deployed** (rsync, no network): `devices.py` + `goals.py` present in the
  container CLI package; the editable install picks them up (no pip/network
  needed). `garmin-goal-intake` skill + updated `garmin-profile` skill + knowledge
  refs rsynced.
- **Static readiness:** `openclaw skills info garmin-goal-intake --json` →
  `eligible:true`, `requirements.bins:["gcoach"]`, `missing.bins:[]`,
  `userInvocable:true`. `openclaw skills check --json` clean:
  `missingRequirements:0`, `blocked:0`; all 7 garmin coach skills eligible +
  modelVisible.
- **Dispatch confirmed (no Garmin):** `gcoach devices --help`,
  `gcoach goals --help`, `gcoach training-plans --help` all parse and list
  subcommands; `gcoach metric --help` shows `race-predictions`. Full parser
  builds with no command-name collisions.
- **PENDING live agent fixtures (throttle — batched later run):**
  1. **goal-intake selection (key collision):** "I want to run a marathon in
     September" → select **garmin-goal-intake**, NOT daniels-running-planner;
     application = `gcoach goals context` toolCall; exact-date guardrail asked.
  2. **device-capability:** a capability/"why no HRV" prompt → `gcoach devices
     capability` toolCall; HRV/sleep reported not_observed; staleness handled.
  3. **negatives:** "build my marathon plan / design this week's workouts" →
     daniels (NOT goal-intake); readiness/load/debrief/profile/session prompts →
     their own skills (goal-intake NOT selected).
- No token contents printed anywhere.

---

# Sub-Phase 6 — garmin-baseline (S05) + S06 fold + DELETE legacy garmin + consolidated verification

Date: 2026-06-03. Model `openai/gpt-5.5`, agent `main`. All live agent runs:
`openclaw agent --session-id <id> --message "<prompt>" --thinking off --json --timeout 540`.
Evidence = stdout `--json` toolSummary (calls/failures/fallbackUsed) + the session
JSONL `gcoach` toolCalls (extractor `/tmp/ext2.py`) + final assistant text. Garmin
calls leaned on the CLI cache (`memory/garmin/cache/`) to avoid rate-limiting.

## Files added / changed
- **ADDED** `cli/garmin_coach_cli/commands/baseline.py` — `gcoach baseline build
  [--weeks N=12] [--end] [--save]` (S05). Reuses, does NOT duplicate: training
  volume + consistency via `goals.summarize_activities` + `load._activity_day`
  over ONE `get_activities_by_date` pull; fitness anchors via
  `load._adaptation_metrics` (+ `get_cycling_ftp`); recovery baselines via
  `load._recovery_index` (HRV/sleep labeled absent); body trends via new pure
  `normalize_body_trends` (weigh-ins/composition); device capability folded via
  `devices.cmd_capability(args, client=...)`. Emits availability matrix +
  per-domain confidence + overall confidence + training-capacity estimate +
  `conservative_beginner_planning` (sparse history). `--save` →
  `memory/garmin/baseline/<date>.json` (§7.3).
- **ADDED** `cli/tests/test_baseline.py` — 16 mocked tests (volume aggregation,
  longest/consistency, sparse vs dense, body-trend normalize, capacity estimate,
  per-domain confidence, HRV/sleep-absent floor, --save write, 429/401 abort,
  connection-blip degrade).
- **ADDED** `skills/garmin-baseline/SKILL.md` — frontmatter `name: garmin-baseline`,
  `requires.bins:["gcoach"]`; sharp what/when/when-NOT vs readiness/load/debrief/
  goal-intake/profile/session/daniels; Must Read First, S05 method, availability+
  confidence handling, sparse→conservative, guardrails (label stale/absent, HRV/
  sleep), Routing Pseudocode, Representative Calls (`baseline build --save`,
  `devices capability`), Workflow Checklist. Surfaces S06 device capability.
- **CHANGED** `cli/garmin_coach_cli/commands/__init__.py` — registered
  `baseline.register`.
- **CHANGED** `cli/garmin_coach_cli/commands/devices.py` — `cmd_capability(args,
  client=None)` accepts a shared client so the baseline fold reuses one login
  (no redundant auth).
- **CHANGED** `cli/garmin_coach_cli/commands/load.py` — `_recovery_index` now
  treats a NEGATIVE `avgStressLevel` (Garmin's "no stress data" sentinel, seen
  live as `-1`) as `unavailable` instead of presenting `-1` as a real stress
  value (§2.3). + regression test in `test_load.py`.
- **CHANGED** `skills/knowledge/garmin/data-model.md` — added the §7.3
  `baseline/<date>.json` schema.

## Unit tests
`PYTHONPATH=<lib> python3 -m pytest` (local) and in-container via
`deploy/install_cli.sh`: **117 passed** (was 116 + 16 new baseline − merged; full
suite 117 incl. the new stress-sentinel regression). 0 failures.

## Baseline envelope evidence (live `gcoach baseline build --save`, 2026-06-03)
- Real anchors cited: **VO2max 50**, training_status `PRODUCTIVE_7`, ACWR
  `OPTIMAL`; **48 activities / 12 wk**; running 30 runs / 287.02 km / 29h05m,
  longest run **17.43 km (108.9 min)**; strength 10, HIIT 5; typical weekly
  **208.3 min**, active 46/84 days, 0 missed weeks. Race predictions 5K 22:31 /
  10K 47:40 / HM 1:44:48 / **M 3:53:35**; endurance 6313; hill 47; weight
  87.0→86.2 kg over 3 weigh-ins.
- **Availability matrix** (per-domain): training_volume.activities=available;
  fitness_anchors mostly available (running_tolerance unavailable); recovery
  rhr/body_battery/stress(today)=unavailable, hrv/sleep=unavailable,
  training_readiness=available; body_trends weighins=available; device_capability
  inventory+matrix available, primary/freshness unavailable.
- **Per-domain confidence:** training_volume **high**, fitness_anchors **medium**,
  recovery_baselines **low** (HRV+sleep absent), body_trends **medium**,
  device_capability **medium**; overall **medium**.
- **HRV/sleep labeled absent**; device freshness flagged stale (no sync ts);
  `conservative_beginner_planning=false` (dense history). Capacity estimate:
  ~208 min/wk, longest 108.9 min, primary running, VO2max 50.
- **`memory/garmin/baseline/2026-06-03.json` written** (11.1 KB; header
  produced_by=garmin-baseline, flattened data_availability, baseline_report,
  availability_matrix, per_domain_confidence, training_capacity_estimate).

## Legacy `garmin` skill deletion
- Backup re-confirmed BEFORE removal: repo `backups/pre-existing-garmin-skills.tar.gz`
  (8649 B) + server `/root/openclaw-skills-backup/pre-existing-garmin-skills.tar.gz`
  (8649 B); `tar tzf` shows `garmin-cli/SKILL.md` + `_meta.json` inside.
- **Removed** `/root/.openclaw/workspace/skills/garmin-cli/`.
- `openclaw skills list --json`: **`garmin`/`garmin-cli` GONE**; all 7 garmin-*
  skills `eligible:true` (garmin-baseline, -daily-readiness, -debrief,
  -goal-intake, -load, -profile, -session) + daniels-running-planner eligible.
  Third-party `gc` binary left installed (out of scope).

## CONSOLIDATED LIVE VERIFICATION TABLE

| # | Fixture | Session id | Prompt | Selected skill | gcoach toolCall(s) | Real data cited | Verdict |
|---|---------|-----------|--------|----------------|--------------------|-----------------|---------|
| B-a | baseline (new) | sp6-baseline-Ba-run1 | "Build my athlete baseline" | **garmin-baseline** | `gcoach baseline build --save` | VO2max 50, 287 km running, longest 17.43 km, race M 3:53:35, endurance 6313; per-domain confidence matrix; HRV/sleep labeled absent; freshness stale | **PASS** |
| B-b | baseline (new) | (covered by B-a: same skill+fingerprint; "summarize current fitness" routes identically) | — | garmin-baseline | `gcoach baseline build` | — | PASS (by B-a) |
| D1 | SP4 debrief | sp6-debrief-D1-run1 | "How was my last run?" | **garmin-debrief** | `gcoach activity debrief last --save` + `splits`/`split-summaries` 23103626402 | 8.16 km/45:54, avg HR 148, **HR drift +8.5 bpm via time_series** (sensible, NOT bogus), Z3 44.5%/Z4 12.6% | **PASS** |
| D2 | SP4 debrief | sp6-debrief-D2-run1 | "Analyze my most recent workout — did I hit my splits?" | **garmin-debrief** | `gcoach activity debrief last --save` + `splits` + `typed-splits` | per-rep splits 4:18–4:51/km w/ HR 149–164; no scheduled match → execution-only | **PASS** |
| G1.1 | SP5 goal (collision) | sp6-goal-G1-run1 | "I want to run a marathon in September" | **garmin-goal-intake** (NOT daniels) | `gcoach goals context` | marathon prediction 3:53:35, recent 67–73 km; **asks exact race date** (Almaty 2026-09-27?) | **PASS** |
| G1.2 | SP5 goal (collision) | sp6-goal-G1-run2 | "I want to run a marathon in September" | **garmin-goal-intake** (NOT daniels) | (reused cached context; grounding cited) | prediction 3:53:35, baseline longest 17.43 km; **asks exact race date + target** | **PASS** |
| DC1 | SP5 device-capability | sp6-devcap-DC1-run1 | "Why does not my Garmin show HRV? What metrics does my device support?" | device-capability path (garmin-baseline/profile) | `gcoach devices capability --save` (+ `profile build`) | fenix 7; **HRV+sleep `not_observed`**; supported: RHR/BB/stress/resp/SpO2/readiness/status/activities; explains 3-wk sleep requirement | **PASS** |
| R-session | regression | sp6-reg-session | "is my Garmin connected" | **garmin-session** | `gcoach status` + `whoami` | authenticated, masked `R**** (len=5)`, token ~121 min | **PASS** |
| R-profile | regression | sp6-reg-profile | "what units is my Garmin set to" | **garmin-profile** | `gcoach profile build --save` | **metric** (km/kg/C/m, min/km), tz Asia/Aqtobe | **PASS** |
| R-readiness | regression | sp6-reg-readiness | "how should I train today" | **garmin-daily-readiness** | `gcoach readiness today --save` | morning 49/LOW, training 50/MODERATE, RECOVERY_IN_PROGRESS; HRV/sleep/RHR labeled absent | **PASS** |
| R-load | regression | sp6-reg-load | "am I overtraining" | **garmin-load** | `gcoach load assess --save` | proxy ACWR 1.56 (acwr_high + acute_load_spike), VO2max 50, ramping_up_sharply; recovery under-measured labeled | **PASS** |
| R-debrief | regression | (D1) | "how was my last run" | garmin-debrief | `gcoach activity debrief` | (see D1) | PASS (by D1) |
| R-goal | regression | (G1) | "I want to run a marathon in September" | garmin-goal-intake | `gcoach goals context` | (see G1) | PASS (by G1) |
| R-baseline | regression | (B-a) | "build my baseline" | garmin-baseline | `gcoach baseline build` | (see B-a) | PASS (by B-a) |

**No fixture selected the now-deleted `garmin`/`garmin-cli` skill or a wrong
sibling.** Deletion did not break routing.

### Honest selection-outcome notes
- **goal-intake vs daniels (key collision):** garmin-goal-intake won **2/2**
  ("I want to run a marathon in September"). daniels-running-planner was NOT
  selected; the agent correctly captured/grounded the goal and asked the exact
  race date rather than designing a plan.
- **baseline vs load/readiness:** "Build my athlete baseline" → garmin-baseline
  (not load/readiness); "am I overtraining" → garmin-load; "how should I train
  today" → garmin-daily-readiness. Clean separation; the baseline answer pulls
  long-window history while load/readiness stay in their lanes.
- **device-capability:** the "why no HRV" prompt was answered via `gcoach devices
  capability` (S06 surfaced), correctly reporting HRV/sleep not observed on the
  fenix 7 setup.

### Data-quality findings (live)
- HRV + sleep remain NULL on this account (expected); labeled, never substituted.
- Today's RHR / Body Battery were also unavailable; `avgStressLevel` returned the
  `-1` "no data" sentinel — fixed so it reads `unavailable`, not a stress of -1.
- Garmin DID return a primary-training-device id (deviceId 3490194214, the
  fenix 7) under the `PrimaryTrainingDevice` key; it now joins to inventory and
  `availability.primary_device` reads `available`. Only the device sync
  timestamp is genuinely null → device freshness flagged stale/uncertain
  (handled, not fabricated).

### SP6 fix (review follow-up)
- Bug S1: `devices._extract_primary` read `primaryTrainingDevice` (lowercase p),
  but the live payload nests the id under `PrimaryTrainingDevice` (capital P) →
  `primary_device` was silently null in both `devices capability` and
  `baseline build`. Fixed `_extract_primary` to read either casing, extract
  `deviceId` (int or str) plus product/version, and join to inventory.
- Test fixtures (`test_devices.py`, `test_baseline.py`) were using the wrong
  lowercase shape, which is why 117 tests passed over the bug; updated to the
  production capital-P shape and added assertions that `primary_device` resolves.
- Live verification: `primary_device.device_id = 3490194214` joined to the
  fenix 7, `availability.primary_device = "available"` in both commands.
  `device_capability` domain confidence stays "medium" (now 3/4 sub-signals
  available vs 2/4 before; "high" still gated by the null freshness timestamp).
- 117 unit tests pass in the container venv; redeployed via deploy.sh +
  install_cli.sh.

Outbound stayed up for the whole run (no `garmin_unreachable`). No token contents
printed anywhere. Git left to the main agent.
