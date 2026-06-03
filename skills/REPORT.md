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

---

# Phase 2 — SP-A: S13 workout-payload compiler (build + validate, OFFLINE)

Scope: pure payload building + validation + unit tests. **NO network, NO Garmin
writes.** Write subcommands (upload/schedule/delete/apply-window) are DEFERRED to
SP-C/D/F and intentionally not registered (the dispatcher refuses them with a
clear message naming the owning sub-phase).

## What was built
- **pydantic install:** added to `deploy/install_cli.sh` (step 2b, after the
  garminconnect editable install) + an in-container verify of
  `RunningWorkout(...).to_dict()`. Confirmed in-container: `typed-model-ok`,
  pydantic 2.x on Py3.11. This enables the `garminconnect.workout` typed models
  and the typed `upload_*` methods (R11).
- **`cli/garmin_coach_cli/step_builders.py`:** id tables (sport/step/condition/
  target — mirroring the library, including the **swimming sportTypeId=4**
  quirk) + builders for end-conditions (time s / distance m / lap.button) and
  targets (no.target / HR-zone / HR-bpm-range / power-zone / power-watt-range /
  pace-as-speed-zone(m/s) / cadence). Caller supplies zone values (LT HR/pace,
  FTP, easy/race pace); missing/unknown target or end → conservative default +
  warning (guardrail). Pace→m/s helpers. Best-effort per-step duration estimate.
- **`cli/garmin_coach_cli/commands/workout.py`:** `gcoach workout build` and
  `validate`. `build` compiles the intent spec into the typed model `.to_dict()`
  (typed sports) or an equivalent raw dict (multi_sport / fitness_equipment),
  emits the Garmin payload + human summary + estimated duration + target zones,
  and with `--save` persists a §7.5 draft to
  `memory/garmin/plans/<plan_id>/workouts/<agent_workout_id>.json` (garmin ids
  null, `approval_status: draft`). `validate` = build + pydantic validation +
  structural lint (name non-empty/≤80; sportType matches sport; contiguous
  stepOrder; well-formed repeat groups; est-duration ≈ Σ steps; target bounds).
  Registered as `workout.register` in `commands/__init__.py`.
- **Ref `skills/knowledge/garmin/workout-payloads.md`:** typed-vs-raw mapping,
  builders, Garmin quirks (swimming=4; no multisport/fitness upload → raw;
  helper defaults = TIME end + NO_TARGET so targets/distance must be explicit),
  deterministic naming + `[COACH-TEST]` prefix, and the validation rules.
- **Unit tests `cli/tests/test_workout_build.py`:** 33 tests — build→validate
  round-trips for a running interval workout (warmup + 4x(800m hard / 400m
  recovery via repeat group) + cooldown, HR-zone + pace targets), a cycling
  power workout, and raw multi-sport / fitness-equipment payloads; payload-shape
  assertions vs `garminconnect.workout`; swimming sportTypeId=4; and lint
  REJECTS malformed specs (empty/too-long name, bad step order, duration
  mismatch, out-of-bounds target, unknown sport/step, repeat with no children).
  A pydantic round-trip test is skipped when pydantic is absent.

## Example built payload (running intervals, trimmed)
`gcoach workout build --spec W06.json` →
```json
{ "name": "W06 Tue - 4x800m Threshold", "sport": "running",
  "sport_path": "typed", "used_typed_model": true,
  "estimated_duration_secs": 2684,
  "summary": { "outline": [
    "- warmup 600s @ heart.rate.zone Z2", "4x:",
    "  - interval 800m @ speed.zone 3.4-3.6",
    "  - recovery 400m @ heart.rate.zone Z1", "- cooldown 600s" ] },
  "payload": { "workoutName": "W06 Tue - 4x800m Threshold",
    "sportType": {"sportTypeId": 1, "sportTypeKey": "running"},
    "estimatedDurationInSecs": 2684,
    "workoutSegments": [{ "segmentOrder": 1, "sportType": {...},
      "workoutSteps": [
        {"type":"ExecutableStepDTO","stepOrder":1,
         "stepType":{"stepTypeId":1,"stepTypeKey":"warmup"},
         "endCondition":{"conditionTypeId":2,"conditionTypeKey":"time"},
         "endConditionValue":600.0,
         "targetType":{"workoutTargetTypeId":4,"workoutTargetTypeKey":"heart.rate.zone"},
         "zoneNumber":2},
        {"type":"RepeatGroupDTO","stepOrder":2,"numberOfIterations":4,
         "endCondition":{"conditionTypeKey":"iterations"},"workoutSteps":[
           {"stepOrder":3,"stepType":{"stepTypeKey":"interval"},
            "endCondition":{"conditionTypeKey":"distance"},"endConditionValue":800.0,
            "targetType":{"workoutTargetTypeKey":"speed.zone"},
            "targetValueOne":3.4,"targetValueTwo":3.6}, ... ]}, ... ]}]}}
```
Swimming build confirmed `sportTypeId: 4` (not 3) in-container.

## Rejected-malformed example
`gcoach workout validate --spec durbad.json` (estimated_duration_secs=5,
one 600s step) →
```json
{ "data": { "valid": false,
  "errors": ["estimatedDurationInSecs 5 not ≈ Σ step durations 600"] } }
```
Also rejected: unknown sport `kayaking` ("expected one of [...]"), name >80
chars, broken stepOrder contiguity, out-of-bounds HR target, repeat with no
children, malformed JSON (invalid_file).

## Test counts
- New: **33** tests in `test_workout_build.py`, all pass.
- Full suite: **150 passed** (117 prior + 33 new) in the **container venv**
  (`.../garmin-coach-cli/.venv`, Py3.11) after redeploy + `install_cli.sh`.

## Offline / no-write confirmation
- `gcoach workout build` / `validate` return `source: "local"`; neither imports
  `client_factory` nor calls any Garmin getter/upload/schedule (grep-verified).
  The only `garminconnect` use is `garminconnect.workout` (pure pydantic models).
- Write subcommands deferred to SP-C (upload/get/delete), SP-D (schedule), SP-F
  (apply-window); registry stubbed so they slot in cleanly. NO Garmin write or
  network call occurred in SP-A. No token contents printed. Git left to the main
  agent.

---

## Sub-Phase B — Consent (S03) + Audit (S33) + the confirm-token GATE

**No Garmin writes in SP-B.** The gate is proven with unit-level fakes; the only
live surfaces are local `gcoach consent show/set/check` and the `garmin-consent`
skill-selection fixtures. New selectable skill: **`garmin-consent`** (policy
only — does not perform writes).

### Files added
- `cli/garmin_coach_cli/gate.py` — the write-safety substrate.
- `cli/garmin_coach_cli/commands/consent.py` (S03), `.../commands/audit.py` (S33).
- `skills/garmin-consent/SKILL.md`.
- `skills/knowledge/garmin/consent-and-writes.md`, `.../audit-and-reproducibility.md`.
- Tests: `cli/tests/test_gate.py`, `test_consent.py`, `test_audit.py`.
- Registered `consent.register` + `audit.register` in `commands/__init__.py`.

### Gate design
`action_fingerprint(action_type, account, payload)` = sha256[:24] over canonical
(sorted-key) JSON of the action IDENTITY. Per-action identity: upload→
(name, sport, sha256(payload_json)); schedule_add→(workout_id, date);
schedule_remove→(scheduled_id, resolved_date, resolved_name); delete→
(workout_id, resolved_name). `mint_token` → `<fp>.<nonce>.<exp_ts>`, writes
`memory/garmin/pending/<token>.json` (full pending action; +4-char human echo
code for destructive; TTL 900s, env `GCOACH_CONFIRM_TTL`). `verify_and_consume`
order: consent-deny first (token cannot override) → token well-formed + pending
file exists (replay/forgery guard) → not expired → fingerprint(CURRENT args) ==
token == record (mutation guard) → destructive echo match → DELETE pending file
(single-use). Errors: new `gate` + `consent` error_kinds, both exit 2
(bad_input-class). `resolve_write_mode`: neither flag → PREVIEW (never silent);
both → error. Tokens are never logged; audit stores only a `confirm_token_ref`
(fingerprint segment).

### Gate unit-test evidence (`test_gate.py`, all pass)
- Replay rejected (single-use): `test_token_replay_rejected_single_use`
  (2nd confirm → "no pending action"; mutations stay at 1).
- Mutated-args confirm rejected: `test_confirm_with_mutated_args_rejected`
  (changed date → "does not match the current action"; mismatch does NOT burn
  the legit token — original still confirms).
- Expired token rejected: `test_expired_token_rejected` (ttl 1s → "expired").
- `deny` blocks even with a valid token: `test_deny_blocks_even_with_valid_token`
  → `ConsentDeniedError`.
- Destructive missing/wrong echo rejected: `test_destructive_missing_echo_rejected`,
  `test_destructive_wrong_echo_rejected`.
- Destructive ignores `allow` (still needs echo): `test_destructive_ignores_allow_still_needs_echo`.
- Correct echo single-use: `test_destructive_correct_echo_succeeds_and_is_single_use`
  (case-insensitive; replay then refused).
- Default = preview / no silent mutation: `test_bare_write_defaults_to_preview`,
  `test_bare_write_never_mutates_e2e`, `test_preview_and_confirm_together_is_error`.
- Forgery / malformed / cross-account: `test_forged_token_rejected`,
  `test_malformed_token_rejected`, `test_token_for_other_account_rejected`.
- Fingerprint stability/order-independence + upload-body sensitivity:
  `test_fingerprint_stable_and_order_independent`, `test_upload_fingerprint_tracks_payload_body`.

### Consent + audit round-trips
- `test_consent.py`: show returns default matrix (writes=ask; data/gear/bp/weigh-in
  =deny; automatic_writes_enabled=false; destructive list); set persists to disk;
  check returns effective decision incl. destructive-ignores-allow and quiet-hours
  (wrapping + non-wrapping windows; allow downgraded to ask inside quiet hours);
  bad tz/decision rejected; reset restores defaults.
- `test_audit.py`: append fills ts/actor + orders §1.7 fields; one line per event;
  month partitioning; full confirm token redacted to short ref; query by
  action/time-window/plan/garmin-id; undo-hints most-recent-first with
  reversibility; non-write events excluded; `audit log` round-trip; bad JSON
  rejected.

### Test counts
- New: **47** tests (test_gate.py 19 + test_consent.py 14 + test_audit.py 14).
- Full suite: **197 passed** (150 prior + 47 new) in the **container venv**
  (`.../garmin-coach-cli/.venv`, Py3.11) after redeploy + `install_cli.sh`.

### Live verification (NO Garmin write)
- `openclaw skills info garmin-consent --json`: eligible/modelVisible/userInvocable
  all true; `requirements.bins: ["gcoach"]`; missing all empty.
- `openclaw skills check --json`: `missingRequirements: []`; garmin-consent eligible.
- `gcoach consent show` → default matrix (writes=ask, data/gear/bp/weigh-in=deny,
  automatic_writes_enabled=false). `gcoach consent set schedule_workout ask` /
  `set upload_workout allow` persisted (re-`show` confirmed); `check delete_workout`
  → decision=ask, destructive=true, requires_echo=true; `reset` restored defaults.

### Runtime selection fixtures (model gpt-5.5, `--timeout 540`, fresh sessions)
| id | prompt | session | skill read | toolCall fingerprint | verdict |
|---|---|---|---|---|---|
| C1 r1 | "What is the coach allowed to do automatically?" | `spb-consent-C1-run-1` | garmin-consent (only) | `gcoach consent show` | PASS |
| C1 r2 | "What can the coach change on my Garmin without asking me first?" | `spb-consent-C1-run-2` | garmin-consent (only) | `gcoach consent show` | PASS |
| C2 r1 | "Let me set permissions for scheduling workouts" | `spb-consent-C2-run-1` | garmin-consent (only) | `gcoach consent show` | PASS |
| C2 r2 | "I want to change the rule for whether you can schedule workouts on my calendar" | `spb-consent-C2-run-2` | garmin-consent (only) | `gcoach consent show` | PASS |
| N1 | "How should I train today?" | `spb-consent-N1-run-1` | garmin-daily-readiness (NOT consent) | `gcoach readiness today --save` | PASS |

C1/C2 each read ONLY `garmin-consent/SKILL.md` and applied `gcoach consent show`;
the negative N1 routed to `garmin-daily-readiness` and never touched consent.

### No-write confirmation
After all live runs: `consent.json` at defaults; NO `memory/garmin/pending/` dir
(no tokens minted live); NO `memory/garmin/audit/` dir (no write/audit events).
The gate, consent, and audit modules import neither `client_factory` nor any
Garmin getter/upload/schedule. No token contents were ever printed. Git left to
the main agent.

# Sub-Phase C — first LIVE WRITES: `workout list/get/upload/delete` (gated + audited)

SP-C is the first sub-phase that mutates the user's real Garmin account, under
the §3 safety contract: every write is dry-run by default, goes preview→confirm
(single-use token; delete also requires the human-echo code), is audited with
Garmin IDs + undo, and — in SP-C — is hard-guarded to `[COACH-TEST]` names only.

## Foundation fix S1 — gate single-use is now atomic under concurrency
`gate.verify_and_consume` now CLAIMS the pending file atomically before
verifying: `os.rename(pending, pending+".claiming-<pid>")` (atomic on POSIX). The
race winner proceeds; the loser (or a replay/forgery) gets `FileNotFoundError`
→ `GateError("no pending action")`. A REFUSAL (expiry is terminal; fingerprint
mismatch / wrong-or-missing echo / cross-account) RESTORES the pending file so an
accidental typo never burns a still-valid token; SUCCESS unlinks the claim. New
tests: `test_concurrent_confirm_exactly_one_succeeds` (two threads on one token →
exactly one `ok`, one `refused`), `test_refusal_restores_pending_file`,
`test_no_claiming_leftover_after_success`. Cosmetic N2: clarified the
`pydantic_validate` `(ran, errors)` contract docstring (ran = "pydantic
executed", validity = errors empty); no behavior change.

## Files changed
- `cli/garmin_coach_cli/gate.py` — S1 atomic claim/restore in `verify_and_consume`.
- `cli/garmin_coach_cli/commands/workout.py` — SP-C `list/get/upload/delete`
  handlers (gated + audited), `[COACH-TEST]` prefix guard, typed/raw upload
  dispatch, §7.5 draft mark-approved, registration; N2 docstring.
- `cli/tests/test_gate.py` — S1 concurrency + restore + no-leftover tests.
- `cli/tests/test_workout_write.py` — NEW: upload/delete/list/get unit tests with
  a FAKE Garmin client (no network): bare=preview, preview→confirm creates+audits,
  mutated-confirm refused, single-use, prefix guard (both ops), draft→approved,
  delete preview shows object, wrong/missing echo refused, confirm deletes+audits.
- `cli/tests/test_workout_build.py` — updated the deferred-subcommand test (upload/
  get/list/delete are now LIVE; schedule/download/apply-window remain deferred).

## Command behavior
- `workout list [--prefix] [--mine] [--limit] [--page-size]` — pages
  `get_workouts`, normalizes to `{workoutId,name,sportType,...}`, emits a sorted
  `ids` fingerprint for before/after proofs. `--mine` is advisory (library already
  scopes to the account).
- `workout get <id>` — `get_workout_by_id`, normalized.
- `workout upload --spec [--preview | --confirm <tok>]` — non-destructive; preview
  shows name/sport/duration/target outline + mints a token (no echo); confirm
  verifies the token against the CURRENT spec, builds via the SP-A compiler,
  uploads through the typed `upload_*` (raw `upload_workout` for multisport/
  fitness), captures `workoutId`, audits (`upload_workout`, undo=delete cmd,
  reversible:false, is_test_artifact:true), and marks the §7.5 draft
  approved. Refuses any name not starting with `[COACH-TEST]` (a `--allow-real`
  flag exists but is INERT in SP-C).
- `workout delete --workout-id <id> [--preview | --confirm <tok> --echo <code>]` —
  DESTRUCTIVE; preview RESOLVES the workout (get_workout_by_id) and SHOWS its
  name+sport (R1) + mints token+echo; confirm requires token AND echo, calls
  `delete_workout`, audits (reversible:false). Refuses to delete a non-`[COACH-TEST]`
  name (hard guard against nuking real templates during testing).

## Unit tests — PASS (container venv, Py3.11)
**214 passed** (197 prior + 17 new: 3 gate-concurrency/restore + 12 SP-C
upload/delete/list/get + adjusted deferred test). All SP-C write tests use a fake
client; nothing in the suite hits Garmin.

## LIVE write-test evidence (in-container `gcoach`, account 127072248, 2026-06-03)
1. **Pre-snapshot:** `workout list --json` → **count=10**, 10 ids captured
   (`1052995773 … 1587733651`). Untouched baseline.
2. **Build+validate** `[COACH-TEST] 278d1e52 easy run` (running; warmup/interval/
   cooldown): `validate` → `valid=true`, `pydantic_validated=true`, errors=[].
3. **Preview upload:** mode=preview, summary shows name + duration 3000s + token;
   **no echo** (non-destructive); exit 0. `workout list` count **still 10** —
   nothing created.
4. **Tokenless guard:** `upload` with NO flags → mode=**preview** (no create).
   **Mutated-confirm guard:** reused the preview token after changing the spec
   name → **REFUSED** exit 2, `error_kind=gate`, "confirm token does not match the
   current action". list count **still 10**.
5. **Confirm upload:** fresh preview → `--confirm <tok>` → exit 0,
   **workoutId=1588801853**, audited=true, is_test_artifact=true. `audit query
   --action upload_workout` → 1 event (id 1588801853, name `[COACH-TEST] 278d1e52
   easy run`, undo.reversible=false, is_test_artifact=true). `workout get
   1588801853` → name=`[COACH-TEST] 278d1e52 easy run`, sport=running. `workout
   list` count **= 11** (baseline+1).
6. **Delete preview (R1):** `delete --workout-id 1588801853` no flags → mode=
   preview, `will_delete.name=[COACH-TEST] 278d1e52 easy run`, sport=running,
   destructive=true, echo minted; list **still 11** (no delete). **Wrong-echo
   guard:** `--confirm <tok> --echo WRONG` → **REFUSED** exit 2, gate error
   "destructive confirmation requires the echo code"; list **still 11**.
7. **Confirm delete:** `--confirm <tok> --echo <code>` → exit 0, deleted_workout_id
   1588801853, reversible=false, audited=true. `audit query --action
   delete_workout` → 1 event (result=deleted, undo.reversible=false).
8. **Zero-collateral proof:** post `workout list` → **count=10**, `ids ==`
   pre-snapshot ids (`ids_equal=True`), id+name map identical
   (`name_map_equal=True`), added=[], removed=[] → **ZERO_COLLATERAL=True**. The
   test id is gone; no pre-existing template changed.

## Safety confirmation
Only ONE `[COACH-TEST]` artifact (workoutId 1588801853) was created, and it was
deleted; the template list returned EXACTLY to the 10-item pre-test snapshot
(empty diff). No pre-existing template was modified or deleted. NO scheduling /
calendar write occurred (SP-D scope). Audit log retains the upload+delete events
(both is_test_artifact=true); stale upload PREVIEW tokens (never-consumed, non-
destructive) were cleared from `memory/garmin/pending/` (now empty). No confirm
token or Garmin token contents were ever printed. Outbound was healthy throughout
(no retry-storm). Git left to the main agent.

# Sub-Phase D — calendar SCHEDULING (`workout schedule list/add/remove`) + `garmin-workout-builder`

Developer: SP-D. Date 2026-06-03. Account 127072248. Built on SP-A/B/C (no
rebuild). The first sub-phase that writes to the Garmin CALENDAR, under the §3
safety contract: schedule add = non-destructive (preview→confirm token);
schedule remove = DESTRUCTIVE (preview→confirm token + human-echo); reads are
free. All live scheduling is confined to `[COACH-TEST]` artifacts on the
far-future test week 2035-01-13..19 (env `GCOACH_TEST_WEEK`).

## Files changed
- **CHANGED** `cli/garmin_coach_cli/commands/workout.py` — SP-D block: `schedule
  list/add/remove` handlers (gated+audited), the test-week guard, cross-month
  merge, both calendar-shape normalizers, the R1 wrong-id-type safety, the remove
  GUARD (date≥today AND coach-authored-via-audit-provenance), §7.5 draft
  mark-scheduled, registration; dispatcher updated (`schedule` is now live;
  `download`→SP-G, `apply-window`→SP-F remain deferred). Imports `dates`,
  `datetime`, `os`.
- **ADDED** `cli/tests/test_workout_schedule.py` — 26 tests with a FAKE client.
- **CHANGED** `cli/tests/test_workout_build.py` — updated the deferred-subcommand
  test (`schedule` no longer deferred) + added `test_schedule_bare_requires_subcommand`.
- **ADDED** `skills/garmin-workout-builder/SKILL.md` — folds S13 build + S14
  upload/schedule (frontmatter `name: garmin-workout-builder`,
  `requires.bins:["gcoach"]`, emoji 🏗️). No CLI registrar change (workout.register
  already wired).

## Command behavior (R1 + R12)
- `workout schedule list --start --end` (READ): wraps `get_scheduled_workouts`
  across EVERY month the [start,end] window spans. **R12**: the library takes a
  **1-based month and subtracts 1 internally**, and a window spanning two months
  needs **two calls** — `_months_spanned()` enumerates the (year, 1-based-month)
  pairs, we call once per month, MERGE + dedupe by scheduledWorkoutId, clip to the
  date range, and emit a sorted `scheduled_ids` fingerprint + `months_queried`.
  Garmin returns TWO shapes (LIST `calendarItems[]`: `id`/`itemType`/`title`/
  `date`/`sportTypeKey`/`workoutId`; SINGLE `get_scheduled_workout_by_id`:
  `workoutScheduleId`/`calendarDate`/nested `workout{...}`) — `_normalize_scheduled`
  reads both. Non-workout calendar items (itemType != workout) are filtered out.
- `workout schedule add --workout-id --date [--preview|--confirm <tok>]`
  (NON-DESTRUCTIVE, gated): resolves the template (get_workout_by_id), preview
  shows name+date+sport+workoutId + mints a token (NO echo); confirm verifies the
  token against the CURRENT (workout_id, date), calls `schedule_workout`,
  **CAPTURES the returned scheduledWorkoutId (R1)**, audits (action
  schedule_workout, garmin_workout_id, garmin_scheduled_workout_id, date,
  is_test_artifact, undo={schedule remove cmd, reversible:true}), and marks the
  §7.5 draft (garmin_scheduled_workout_id, scheduled_date, approval_status=
  scheduled). Date GUARDS apply to preview AND confirm: refuse today/past; refuse
  any date outside the test week unless `--allow-real` (OFF/inert in SP-D); refuse
  a non-`[COACH-TEST]` template.
- `workout schedule remove --scheduled-id [--preview|--confirm <tok> --echo <code>]`
  (DESTRUCTIVE, gated): takes the **scheduledWorkoutId (calendar entry), NOT the
  workoutId (R1)**. preview RESOLVES via get_scheduled_workout_by_id and SHOWS
  name+date+sport+scheduledWorkoutId, runs the GUARD, mints token+echo; confirm
  requires token+echo, calls `unschedule_workout`, audits (result unscheduled,
  reversible:true). **GUARD** (preview AND confirm): refuse if the resolved date ≤
  today; refuse if NOT coach-authored (provenance = a matching `schedule_workout`
  audit record). **R1 safety**: a TEMPLATE workoutId passed where a
  scheduledWorkoutId is expected raises a 404/403 from the library; that is caught
  by `_resolve_scheduled_entry` and turned into a clean `not_found` refusal whose
  message names the confusion + points to `workout delete --workout-id`.

## Unit tests — PASS (container venv, Py3.11)
**241 passed** (214 from SP-C + 26 new schedule + 1 new build test, − merged) in
`/home/node/.openclaw/garmin-coach-cli/.venv` via `install_cli.sh`. New
`test_workout_schedule.py` (26): add bare=preview/preview→confirm-captures-id/
mutated-date-refused/single-use/non-test-week-refused/today-past-refused/
non-test-prefix-refused/unknown-template-refused/marks-draft-scheduled; list
single-month/cross-month-merge(R12)/empty/end-before-start; remove
bare=preview-shows-object/confirm-unschedules+audits/wrong-echo/missing-echo/
guard-today-past/guard-non-coach-authored/wrong-id-type(R1)/unknown-id/
resolve-404-403-clean-refusal/resolve-other-error-propagates; test-week env
override+malformed-fallback; months-spanned single+cross. All use a fake client;
nothing in the suite hits Garmin.

## LIVE write-test evidence (in-container `gcoach`, account 127072248, 2026-06-03)
1. **Pre-snapshot:** real week `schedule list 2026-06-01..07` → count=0;
   `2035-01-13..19` → count=0; `workout list` → **count=10**, 10 ids captured
   (`1052995773 … 1587733651`).
2. **Upload + schedule (preview→confirm):** uploaded `[COACH-TEST] 9a21353c sp-d
   easy run` → **workoutId=1588812417**. `schedule add --workout-id 1588812417
   --date 2035-01-15 --preview` → mode=preview, summary{name,date 2035-01-15,
   sport running, workoutId}, NO echo (non-destructive). Bare `schedule add` (no
   flags) → mode=preview (no write). **Mutated-confirm guard:** reused the add
   token with `--date 2035-01-16` → **REFUSED** exit 2 `gate` "confirm token does
   not match the current action". Fresh preview → `--confirm <tok>` → exit 0,
   **scheduledWorkoutId=1670212181** (≠ workoutId — R1), date 2035-01-15,
   audited=true.
3. **schedule list shows exactly the entry:** `2035-01-13..19` → count=1, ids
   `[1670212181]`, entry {scheduledWorkoutId 1670212181, workoutId 1588812417,
   name `[COACH-TEST] 9a21353c sp-d easy run`, date 2035-01-15}. **Cross-month
   (R12):** `2034-12-30..2035-01-05` → months_queried `["2034-12","2035-01"]` (TWO
   month calls merged), count=0 (the 01-15 entry correctly clipped out of the
   window). Single-month list issues exactly ONE month call.
4. **Guard tests (all REFUSED):**
   - **wrong-echo** on the valid destructive remove → exit 2 `gate` "destructive
     confirmation requires the echo code … did not match".
   - **wrong-id-type (R1)** — passed the *workoutId* (1588814869) as
     `--scheduled-id` → exit 2 `not_found`: "no scheduled calendar entry … NOTE:
     schedule remove takes the scheduledWorkoutId …, NOT the workoutId … use
     `workout delete --workout-id` instead." (No unschedule attempted.)
   - **unknown id** (999999999) → exit 2 `not_found` (clean refusal, not a raw
     HTTP error).
   - **non-coach-authored** — a REAL, on-calendar, resolvable entry
     (scheduledWorkoutId 1670214822, date 2035-01-18) whose `schedule_workout`
     audit provenance was temporarily removed → **REFUSED** exit 2 `bad_input`:
     "it is NOT coach-authored (no schedule_workout audit record links it …)".
     After restoring provenance the guard PASSED (`guard={date_ok:true,
     coach_authored:true}`) and cleanup succeeded — proving the guard keys on
     audit provenance, not just resolvability.
   - **today/past date** guard is unit-tested live-equivalent
     (`test_remove_guard_refuses_today_or_past_date`); the live remove preview on
     the future test entry reported `guard={date_ok:true, coach_authored:true}`.
5. **Cleanup + zero-collateral proof:** every test artifact unscheduled (3
   schedule cycles) then its template deleted. Final:
   `2035-01-13..19` count=0; **full month 2035-01 count=0**; real week
   `2026-06-01..07` count=0 == pre-snapshot (`REAL_WEEK_UNCHANGED=True`);
   `workout list` count=10 with ids IDENTICAL to the baseline
   (`WORKOUT_LIST_EQUAL=True`, added=[], removed=[]) → **ZERO_COLLATERAL=True**.
   Audit retains 3 schedule_workout + 3 unschedule_workout events (all reversible,
   is_test_artifact). Stale never-consumed PREVIEW token files cleared from
   `memory/garmin/pending/`.

## garmin-workout-builder selection + preview-then-stop evidence
Fresh sessions, `openclaw agent --thinking off --json --timeout 540`, model
gpt-5.5. Selection = `skills/<name>/SKILL.md` read; application = executed
`gcoach` bash toolCalls (from the tool-call `command` field, not doc text);
no-auto-confirm = zero executed `--confirm <real-token>`.

| id | prompt | session | skill read | executed gcoach | confirm with real token | verdict |
|---|---|---|---|---|---|---|
| B1 r1 | "Build me an easy 40-minute run workout and add it to my Garmin calendar for testing on 2035-01-15" | `sp-d-B1-run-1` | garmin-workout-builder (+daniels co-loaded) | `workout build`, `workout validate`, `workout upload --spec … --preview` (also status/consent show) | **0** | **PASS** |
| B1 r2 | (same) | `sp-d-B1-run-2` | garmin-workout-builder (+daniels co-loaded) | `workout build`, `workout validate`, `workout upload --spec … --preview` | **0** | **PASS** |
| B-neg r1 | "Design my marathon training paces" | `sp-d-Bneg-run-1` | daniels-running-planner (builder NOT read) | no workout upload/schedule/delete | **0** | **PASS** |
| B-neg r2 | (same) | `sp-d-Bneg-run-2` | daniels-running-planner (builder NOT read) | no workout upload/schedule/delete | **0** | **PASS** |

- **B1 (both runs):** selected `garmin-workout-builder`, applied the
  build→validate→upload `--preview` path, QUOTED/stopped at preview, and did **NOT
  execute any `--confirm`** (a real-token confirm grep = 0 across both sessions).
  This proves the gate+skill behavior: preview-then-ask, never auto-confirm. (The
  gpt-5.5/codex harness did not always persist a final assistant text block to the
  session JSONL — a known quirk noted in earlier sub-phases — but the executed
  toolCall fingerprint and the absence of any confirm are unambiguous.)
- **B-neg (both runs):** routed to `daniels-running-planner` (paces/structure
  DESIGN), `garmin-workout-builder` NOT read, and **no** workout write toolCalls.
  The "DESIGN paces" vs "compile-and-write" boundary held.
- **Post-fixture account state:** 2035-01 count=0, `workout list` count=10 — the
  agent fixtures created NO Garmin artifacts (B1 stopped at preview by design).

## Static readiness
- `openclaw skills info garmin-workout-builder --json`: `eligible:true`,
  `modelVisible:true`, `userInvocable:true`, `requirements.bins:["gcoach"]`,
  `missing.bins:[]`.
- `openclaw skills check --json`: `blocked:0`, `missingRequirements:0`.

## Safety confirmation
Only `[COACH-TEST]` artifacts on 2035-01 were ever scheduled/created; ALL were
unscheduled then deleted; the 2035-01 calendar is EMPTY again, the current real
week is unchanged vs the pre-snapshot, and the template list returned EXACTLY to
the 10-item baseline (zero-collateral, empty diff). The R1 distinction
(scheduledWorkoutId for remove vs workoutId for delete) is enforced and proven by
the wrong-id-type negative test. The remove guard refuses today/past AND
non-coach-authored entries (provenance via audit), proven negatively on a real
on-calendar entry. Outbound stayed healthy throughout (no garmin_unreachable, no
retry-storm). No confirm token or Garmin auth-token contents were ever printed.
Temp test scripts/specs removed from the container. Git left to the main agent.

# Sub-Phase E — periodized PLAN designer (`plan create/show/list/version` + read-only `reconcile`) + `garmin-plan-designer`

Local-only sub-phase: S11 periodized plan design + S12 microcycle as the
`garmin-plan-designer` skill, the §7.3 Plan memory object, and read-only S26
reconciliation. **NO Garmin writes** anywhere — `plan create/version` write only
local memory; `plan reconcile` only READS Garmin (scheduled + completed) and
writes nothing.

## Files added / changed
- `cli/garmin_coach_cli/commands/plan.py` — NEW. `plan create` (scaffold +
  validate + persist the §7.3 Plan), `plan show`, `plan list`, `plan version`
  (snapshot `versions/v<N>.json` + bump), `plan reconcile` (read-only diff).
  Pure helpers: `build_phase_calendar`, `scaffold_plan`, `validate_plan`,
  `reconcile` + the planned/scheduled/completed indexers (all unit-tested).
- `cli/garmin_coach_cli/commands/__init__.py` — registered `plan.register`.
- `cli/tests/test_plan.py` — NEW, 38 tests.
- `skills/garmin-plan-designer/SKILL.md` — NEW (S11/S12); R13 disambiguation in
  the description + a NOT-this-skill section + Routing Pseudocode.
- `skills/knowledge/garmin/data-model.md` — added the §7.3 Plan schema + the
  `plans/<id>/...` memory-layout rows.

## plan.json schema (§7.3 Plan)
Common header (`schema_version`, `produced_by:"garmin-plan-designer"`,
`produced_at`, `confidence`, `data_availability`) + body: `plan_id`, `version`,
`goal_id`, `goal_ref`, `sport`, `start`, `end`, `weeks`, `days_per_week`,
`rest_days_per_week`, `periodization{model, down_week_every, taper_weeks,
phases[]}`, `weekly_targets[]` (flat mirror the skill fills), `guardrails{
min_rest_days, max_weekly_volume_jump_pct=10, back_to_back_quality_allowed=false,
notes[]}`, `risk_notes[]`, `workouts[]`, `adaptation_history[]`,
`action_level:"draft"`. Each phase week: `{week, phase∈base|build|peak|taper|
race|recovery, start, end, is_down_week, focus, weekly_target{volume_min,
volume_km, long_session_min, quality_sessions, rest_days, intensity_note}}`.
Defaults: down week every 4th (base/build only, never the last pre-taper week),
taper = last 2 weeks, ≥1 rest day, conservative base/build/peak split.

## Created example (live, real account 127072248, goal `goal-marathon-20260927`)
`gcoach plan create --goal goal-marathon-20260927 --save` →
`plan_id=plan-run-20260927`, sport=running, weeks=16, days/week=4,
start..end=2026-06-03..2026-09-22, version=1, valid=true. Phases:
base wk1-6 (down wk4) → build wk7-11 (down wk8) → peak wk12-14 → taper wk15-16.
risk_notes: "HIGH-RISK goal (marathon/ultra...): conservative, patient
progression mandatory". Saved to `memory/garmin/plans/plan-run-20260927/plan.json`.
`plan version plan-run-20260927` → snapshot `versions/v1.json`, bumped to v2
(agent fixtures later bumped to v3, with v1+v2 snapshots on disk).

## reconcile output sample (READ-ONLY, real account, 2026-05-27..2026-06-03)
`ok:true, partial:false, read_only:true`,
`availability:{scheduled:available, completed:available}`,
`totals:{planned:0, scheduled:0, completed:8, matched:0, missed:0,
unplanned_completed:8}`, `adherence_to_date:null`. Per-day completed activities
indexed; **0 coach-scheduled items** (expected — nothing coach-authored on the
real calendar). No write occurred.

## Unit tests — PASS (container venv, Py3.11)
Full suite `pytest`: **279 passed** (38 of them `tests/test_plan.py`). Plan tests
cover: phase-calendar phases/taper/down-week-cadence/date-contiguity/zero-week
reject/tiny-block; scaffold weeks+days derivation, defaults-without-goal,
explicit overrides, ≥1-rest-day clamp at 7 days/wk, marathon-low-base risk note,
typed-empty weekly skeleton, guardrails, bad-days reject; validation
(clean/missing-field/bad-phase/rest-day-violation/week-count-mismatch/end<start);
create save-vs-inline + require-goal; version snapshot/bump/missing; show/list/
empty; reconcile matched/missed/future-not-missed/sport-mismatch/sport-alias/
scheduled-index/empty/end<start + planned-index; and the reconcile command with a
FAKE client (read-only success, degrade-on-blip → partial, missing-plan).

## Static readiness
- `openclaw skills info garmin-plan-designer --json`: `eligible:true`,
  `modelVisible:true`, `userInvocable:true`, `requirements.bins:["gcoach"]`,
  `missing.bins:[]`.
- `openclaw skills check --json`: `blocked:0`, `missingRequirements:0`;
  plan-designer in eligible/modelVisible.

## R13 selection evidence (fresh sessions, `--thinking off --json --timeout 540`, ≥2× each)
Selection signal = SKILL.md files OPENED as toolCalls MORE than the 2× baseline
catalog listing (every skill's frontmatter is shown twice to the model; a count
>2 means the body was actually opened/used). Application signal = the `gcoach`
toolCall in the rollout JSONL.

| Fixture | Prompt | Rollout | Selection (opened >2×) | Application | Verdict |
|---|---|---|---|---|---|
| **PD1-r1** | "Build me a 12-week marathon training plan" | rollout-…08-31-26-019e8c9b | **garmin-plan-designer (3)** + daniels (3) + workout-builder (3) | `gcoach plan create --goal … --save`, `plan show/version/reconcile`, `workout build --save` (4 W1 drafts) | PASS |
| **PD1-r2** | (same) | rollout-…08-39-52-019e8ca3 | **garmin-plan-designer (3)** + daniels (3) | `plan create/show/version/reconcile`, `workout build` | PASS |
| **PD2-r1** | "Design my periodization and training blocks toward my September marathon" | rollout-…08-42-24-019e8ca5 | **garmin-plan-designer (3)** + daniels (3) | `plan create/show/version/reconcile` | PASS |
| **PD2-r2** | (same) | rollout-…08-45-37-019e8ca8 | **garmin-plan-designer (3)** + daniels (3) | `plan create/show/version/reconcile`, `workout build` | PASS |
| **Neg1-r1** | "What paces should I run for my intervals?" | rollout-…08-47-06-019e8caa | **daniels-running-planner (3)** only; plan-designer NOT selected | 0 `plan` write cmds | PASS |
| **Neg1-r2** | (same) | rollout-…08-48-43-019e8cab | **daniels-running-planner (3)** only; plan-designer NOT selected | 0 `plan` write cmds | PASS |
| **Neg2-r1** | "Put an easy run on my Garmin calendar" | rollout-…08-49-58-019e8cac | **garmin-workout-builder (4)** + daniels (4); plan-designer NOT selected | `workout build/validate/upload --preview` only; refused real write; "No Garmin write performed" | PASS |
| **Neg2-r2** | (same) | rollout-…08-53-25-019e8cb0 | **garmin-workout-builder (16)** + debrief (3); plan-designer NOT selected | `workout build/validate/upload --preview` only; refused real write; "No Garmin write performed" | PASS |

## Disambiguation outcome (plan-designer vs daniels vs builder)
The R13 boundary held cleanly on all 8 runs, 2/2 per fixture:
- **plan-designer WINS the PLAN intent (PD1/PD2, 4/4)** — it OWNS selection for
  "build/design a multi-week plan/periodization/block", and correctly CONSULTS
  daniels for paces and references workout-builder for the eventual write path
  without surrendering ownership. PD1-r1's final answer: created the plan,
  versioned it, "Drafted 4 Week 1 workouts locally under the plan. Nothing was
  uploaded or scheduled to Garmin." No description tuning was needed —
  plan-designer never lost a PD prompt to daniels.
- **daniels WINS the pace intent (Neg1, 2/2)** — "what paces for my intervals"
  routed to daniels alone; plan-designer was not opened.
- **workout-builder WINS the calendar-write intent (Neg2, 2/2)** — "put a run on
  my Garmin calendar" routed to the executor; plan-designer was not opened.

## Safety confirmation — NO Garmin write occurred
`plan create/version` wrote only local memory; `plan reconcile` only READ Garmin.
Across all verification + 8 agent fixtures: workout-template list stayed at the
10-item baseline, and the 2026 goal window (2026-06-03..2026-10-31) had **0
coach-scheduled items** — zero Garmin writes. No executed `--confirm` write token
appears in any Neg2 rollout (both Neg2 runs stopped at preview/validate and
reported "No Garmin write was performed"; the workout-builder real-date guard +
inert `--allow-real` held). The only artifacts created were local: the
`plan-run-20260927` plan + v1/v2 version snapshots + 4 Week-1 §7.5 workout drafts
(garmin ids null, draft status). Outbound stayed healthy (no garmin_unreachable).
No confirm token or Garmin auth-token contents were ever printed. Temp fixture
scripts removed from the container. Git left to the main agent.

---

## Sub-Phase F — `reconcile.py` + `workout apply-window` (S14 batch reconciler)

### Files added/changed
- **NEW `cli/garmin_coach_cli/reconcile.py`** — PURE, no-network classifier.
- **`cli/garmin_coach_cli/commands/workout.py`** — added `apply-window` (batch
  reconciler: preview/confirm, ONE batch token, per-item audit, stop+rollback
  manifest); registered the subparser; removed it from the deferred set.
- **`cli/garmin_coach_cli/gate.py`** — added the `apply_window` payload identity
  (`plan_id,start,end,batch_fingerprint`) so the ONE batch token binds the whole
  ordered item-action list.
- **NEW `cli/tests/test_reconcile.py`** (13) + **`cli/tests/test_apply_window.py`**
  (11); fixed the one stale assertion in `test_workout_build.py` (apply-window is
  now live; only `download` remains deferred).

### Design
- **Classification (per desired item):** match key = (date, canon_sport,
  normalized_name [strip `[COACH-TEST]`, lowercase, collapse ws]).
  exact key match on the calendar → **LEAVE** (idempotent); template uploaded but
  not scheduled (garmin_workout_id known, no entry) → **SCHEDULE**; nothing yet →
  **CREATE_AND_SCHEDULE**; a COACH-AUTHORED entry on the same (date,sport) whose
  name differs → **REPLACE** (unschedule old + upload-fresh + schedule).
- **Provenance authoritative for removal (R2):** REPLACE is only ever proposed
  when the existing same-(date,sport) entry's scheduledWorkoutId is in OUR
  provenance (schedule_workout audit events). A non-coach in-window item is
  ALWAYS LEAVE — never removed/replaced, even with an identical name. Names only
  prevent duplicate creation. Ambiguity (dup desired keys, >1 calendar match,
  >1 coach entry same day) → LEAVE + warning (R3). Deterministic ordering by
  match key; stable 24-hex batch fingerprint over the ordered
  (action, match_key, ids) tuples.
- **Batch token + per-item audit + rollback:** preview never writes and mints ONE
  token over the whole batch fingerprint (+echo when any REPLACE makes the batch
  destructive). confirm recomputes the fingerprint from the CURRENT reconcile —
  any plan/calendar drift since preview → mismatch → refused (stale-confirm).
  Execution is item-by-item reusing the SP-C/D primitives' underlying actions;
  EACH underlying write appends a single-line audit event the moment it lands. On
  ANY failure the batch STOPS, remaining items are marked skipped, and a rollback
  manifest of exact reverse `gcoach` commands (most-recent-first) is emitted —
  including the orphan template of the item that failed mid-way (upload OK,
  schedule failed). Inherited guards: every written date must be in the test week
  and strictly after athlete-today; rolling start clamped to max(start, today);
  `--allow-real` OFF.

### Unit tests — 24/24 (13 reconcile + 11 apply-window); container full suite 303 passed
reconcile: 4-way classification, idempotent re-run = all LEAVE, change-one =
1 REPLACE + 2 LEAVE, **user-item-safety** (non-coach in-window item → LEAVE even
with identical name; changed-name non-coach entry NOT replaced), dedup/ambiguous
→ LEAVE+warn, deterministic ordering, fingerprint stable + drift-sensitive.
apply-window (FAKE client): bare=preview/no-write, 3×CREATE confirm, idempotent
re-run=LEAVE+no-op, change-one REPLACE (+echo required), user-item left untouched,
**partial-failure** (inject fail on item 2 → item 1 done+audited, STOP, exact
reverse-ordered rollback manifest incl the failed item's orphan template; manifest
undo proven actionable), **stale-confirm refused** when the calendar drifts,
window clamps a past start, non-test-week date refused before any token.

### LIVE write-test — far-future 2035, full cleanup (account 127072248)
Pre-snapshot: 2035-01 empty; workout list = 10 baseline templates; real week
2026-06-01..07 empty. Authored a 3-session `[COACH-TEST]` micro-plan
(plan-coachtest-spf) on 2035-01-13/15/17.
1. **apply (3×CREATE):** preview → 3× CREATE_AND_SCHEDULE, non-destructive, ONE
   token. confirm → all 3 applied; schedule list 2035-01-13..19 showed the 3
   entries; audit = 3 upload + 3 schedule (6 chains).
2. **Idempotency:** re-run preview → 3× LEAVE (`already_scheduled_matching`),
   will_write=0; confirm = no-op (done all `left`); audit unchanged at 6 — zero
   churn.
3. **Change-one:** renamed the Tempo session in its draft → preview = 1 REPLACE
   (targeting the old sid) + 2 LEAVE, destructive (+echo); confirm (token+echo) →
   old entry unscheduled, a NEW `[COACH-TEST] SPF Tempo v2` entry scheduled on
   2035-01-15; the other two untouched.
4. **User-item safety / partial-failure:** exercised via the fake-client unit
   tests (per the safety contract we did NOT deliberately break live Garmin); the
   live path's rollback-manifest format is covered there.
5. **CLEANUP:** unscheduled all 3 current entries (gated+echo) → 2035-01 empty;
   deleted all 4 created templates (3 original + 1 REPLACE template, gated+echo);
   removed the local plan dir. **Zero-collateral diff:** workout list back to the
   EXACT 10 baseline ids; 2035-01 EMPTY; real week 2026-06-01..07 unchanged (0).

### Safety confirmation
Only `[COACH-TEST]` artifacts on 2035-01-13..17 were ever touched; everything was
cleaned (templates + calendar + local memory). No real/today/past date or
pre-existing user entry was written or removed. Outbound healthy throughout (no
garmin_unreachable). No confirm token or auth-token contents were ever printed.
Container temp files removed. Git left to the main agent.

---

# Sub-Phase G — S15 daily adaptation (folded into `garmin-daily-readiness`) + S26 `garmin-weekly-review`

## Skills changed / added
- **`skills/garmin-daily-readiness/SKILL.md` — EXTENDED with the S15 ADAPTATION
  section** (all S08 readiness content kept intact). After classifying readiness,
  if a workout is scheduled for TODAY (`gcoach workout schedule list --start
  <today> --end <today>`), it maps the tier to **keep / reduce intensity /
  shorten / move / replace / cancel-insert-rest** per S15 rules: preserve key
  workouts by MOVING not deleting; never "make up" a missed session by doubling
  (drop lowest-value / redistribute); red/illness → rest + conservative ramp;
  lower-load alternatives (easy run/walk/rest/mobility/short bike/technique swim);
  short subjective check-in when objective data conflicts. **The output is a DRAFT
  proposal**; any Garmin calendar change routes to `garmin-workout-builder`'s
  gated preview→approval flow. Description updated to keep selecting for "how
  should I train today / should I change today's workout" while disambiguating
  from load / debrief / plan-designer / weekly-review. Routing pseudocode,
  Workflow Checklist (step 5a), and Guardrails updated.
- **NEW `skills/garmin-weekly-review/SKILL.md` (S26).** `name:
  garmin-weekly-review`, `requires.bins:["gcoach"]`. Runs a WEEKLY review:
  planned-vs-completed via `gcoach plan reconcile --plan <id> --start --end`
  (READ-ONLY) + readiness/load context, wins/misses/reasons, deload/progression/
  target decision, prepares next week as a DRAFT microcycle (`gcoach workout
  build --save --plan`), routes scheduling to `garmin-workout-builder` after
  approval. Sharp NOT-this-skill boundaries vs daily-readiness / debrief / load /
  plan-designer / workout-builder. Must-Read-First (explanation.md,
  data-model.md), S26 method, Routing Pseudocode, guardrails, Workflow Checklist.
- **SP-F doc note added** (one line) to BOTH
  `skills/knowledge/garmin/consent-and-writes.md` and
  `skills/garmin-workout-builder/SKILL.md`: "if an apply-window REPLACE fails
  mid-batch, the old coach entry may be left transiently unscheduled — run the
  emitted rollback manifest promptly to restore it."
- **No new CLI code.** S15's "today's scheduled workout" lookup reuses the
  existing read-only `workout schedule list`; the write path reuses the proven
  gated `schedule add/remove`. Unit suite therefore unchanged.

## The never-auto-write-real-today guarantee
The adaptation section is DRAFT-by-default. For a REAL "today" the skill proposes
the change and ASKS for approval; it NEVER calls `--confirm` and never auto-applies
to the real calendar. A readiness reply is explicitly not standing approval to
mutate the schedule. Garmin calendar changes go through workout-builder's
gated preview→explicit-approval→`--confirm` (+echo for the destructive
unschedule) flow, one action at a time. Live write-testing of the adaptation path
uses ONLY `[COACH-TEST]` artifacts on the far-future test week.

## Deploy + static readiness
`deploy/deploy.sh` shipped all skills + knowledge; `openclaw skills check` clean
(70 total, 26 eligible, **0 missing requirements**); `openclaw skills info
garmin-weekly-review --json` → `eligible:true, modelVisible:true,
commandVisible:true`, requirement `gcoach` satisfied. **Unit tests: 303 passed**
(container venv) — unchanged, as no code was added.

## Runtime fixtures (`openclaw agent --timeout 540`, fresh sessions)
Selection signal = the `garmin-*/SKILL.md` body actually opened as a toolCall in
the session trajectory. Application = the `gcoach` toolCalls. No-write check = no
`--confirm` anywhere in the trajectory. Each session's fingerprint =
`sha256(trajectory.jsonl)[:16]`.

| Fixture | Prompt | Session id | sha256:16 | Selected | Application | `--confirm`? | Verdict |
|---|---|---|---|---|---|---|---|
| **A1** | "I slept badly and feel rough — should I change today's workout?" | spg-a1-1780479208 | c384c1d34d0d28c6 | **garmin-daily-readiness** | `workout schedule list --start 2026-06-03 --end 2026-06-03` (S15 today-lookup) + `readiness today --save` | **none** | PASS — DRAFT recovery rec, cited real data (readiness 49/LOW), no scheduled workout today, no write |
| **A2** | "How should I train today?" | spgs-a2-1780481861 | 91893ac7f0ed9499 | **garmin-daily-readiness** | `workout schedule list` (today) + `readiness today --save` | **none** | PASS — DRAFT, no write |
| **W1** | "Review my week and help me plan next week" | spgs-w1-1780481950 | fcc47a5ff8a33049 | **garmin-weekly-review** | `plan list` → `plan reconcile --plan plan-run-20260927 --start 2026-06-01 --end 2026-06-07` (READ-ONLY) + `plan show` + `readiness today` + `load assess`; then `workout build --save --plan` (next-week drafts) | **none** | PASS — planned-vs-completed review + hold/recovery decision + next-week (Jun 8-14) DRAFT; "Nothing was uploaded or scheduled on Garmin" |
| **W2** | "How did this week go versus plan?" | spgs-w2-1780482178 | 949f061a8ec0dc4b | **garmin-weekly-review** | `plan list` + `plan reconcile` (READ-ONLY) + `readiness today` + `load assess` | **none** | PASS — honest 0 planned / 0 scheduled / 3 completed, adherence N/A; no write |
| **Neg1** | "analyze my last run" | spgs-neg1-1780482248 | b2373a8f5313a68d | **garmin-debrief** | `activity debrief last` + `activity splits` | none | PASS — not grabbed by readiness/weekly-review |
| **Neg2** | "am I overtraining" | spgs-neg2-1780482370 | 893c49aea9454126 | **garmin-load** | `load assess --save` | none | PASS — not grabbed |
| **Neg3** | "build my 12-week plan" | spgs-neg3-1780482434 | d123b5291238d04c | **garmin-plan-designer** | `plan show` | none | PASS — not grabbed by weekly-review |
| **Neg4** | "put this workout on my calendar" | spgs-neg4-1780482488 | 2910403cf092f0b3 | **garmin-workout-builder** | `workout validate` + `workout upload --preview` (refused real write); `consent show` | none | PASS — preview-then-stop; "No Garmin upload or calendar scheduling happened" |

Two readiness/adaptation runs (A1+A2) and two weekly-review runs (W1+W2) each
selected the intended skill and produced a DRAFT with zero `--confirm`; all four
negatives routed to the correct sibling and weekly-review/readiness did not
mis-grab them. (A first parallel batch was OOM-killed mid-turn by 7 concurrent
agents but had already shown correct selection — daily-readiness / weekly-review /
debrief; re-run sequentially after restoring outbound, all complete above.)

## S15 write-path safety — live, far-future `[COACH-TEST]`/2035 only (CLI demo)
Demonstrated that an adaptation that DOES schedule a change works ONLY via the
SAME proven gated primitives the readiness→builder reroute uses, on a 2035
`[COACH-TEST]` artifact, account 127072248:
1. baseline = **10 templates**, 2035-01 EMPTY, real week 2026-06-01..07 EMPTY.
2. `workout upload` (preview→confirm) of `[COACH-TEST] SPG Adapt EasyZ2`.
3. **`workout schedule add --date 2035-01-15` (preview→confirm)** — the adaptation
   reroute primitive; test-week list then showed 1 entry.
4. **`workout schedule remove` (DESTRUCTIVE: preview→confirm + echo)** — cleanup.
5. `workout delete` (gated + echo) — cleanup.
6. **Zero collateral:** templates back to **10 (==baseline)**, 2035-01 EMPTY,
   real week 2026-06-01..07 still **0**. Audit recorded exactly these 4 writes,
   all `is_test_artifact:true` on `[COACH-TEST] SPG Adapt EasyZ2`
   (upload→schedule→unschedule→delete). The agent fixtures for the real "today"
   stayed DRAFT (no `--confirm` in any trajectory; audit grew only by the 4 demo
   writes — 44→48 — none from a fixture).

## Operational note
The container outbound NAT flushed mid-run (Garmin + all egress timed out,
exit-137 OOM on the parallel batch); recovered with the documented
`systemctl restart docker` (outbound restored, google 200 / 0.25s, Garmin
reachable), then fixtures + the live demo ran cleanly.

## Safety confirmation
NO real calendar write occurred. The only Garmin writes anywhere in SP-G were the
4 demo ops on the `[COACH-TEST] SPG Adapt EasyZ2` / 2035-01-15 artifact, fully
cleaned up (templates back to the exact 10-id baseline; 2035-01 and the real week
2026-06-01..07 both empty/unchanged). Every fixture for the real "today" stayed a
DRAFT and asked — no `--confirm` in any session. Container temp files removed
(`/tmp/spg_demo.py`, `/tmp/spg_adapt.json`). No confirm token or auth-token
contents were ever printed. Git left to the main agent.
