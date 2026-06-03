# Phase 1 Implementation Plan — Garmin Coaching Skills for OpenClaw

Status: APPROVED by main agent with decisions in §A. Source spec: `python-garminconnect/codex-garmin-skills.md` §9 Phase 1 ("Useful Read-Only Coach"). Verification methodology: `/home/roman/.openclaw/IMPLEMENTATION/SKILLS_LAYER1/OPENCLAW-RUNTIME-VERIFICATION.md`.

## A. Main-agent decisions on the Planner's open questions

- **Q1 (S06 device capability):** FOLD into `garmin-baseline` as a capability section; expose a distinct `gcoach devices` CLI subcommand as its application fingerprint; `garmin-daily-readiness` may also call it to detect metric availability. No standalone device skill.
- **Q2 (Python 3.12):** PREFER running on the container's Python 3.11 by relaxing the pin in OUR `cli/pyproject.toml` (the lib's runtime deps — curl_cffi/requests/ua-generator — are 3.11-compatible; no 3.12-only syntax found). Installing `python3.12` via apt is AUTHORIZED as a fallback only if the lib genuinely fails at runtime on 3.11. Decide in Sub-Phase 0.
- **Q3 (MFA / auth):** USER-GATED — see §B. The user runs the login command we provide. Try token-copy fast-path first (Sub-Phase 0/1).
- **Q4 (container lifecycle):** RESOLVED. Restart policy `unless-stopped`, image pinned `2026.5.28`, no watchtower → no auto-recreate; upgrades are manual via `/opt/DISTR/openclaw/docker-compose.yml`. MITIGATION: place the CLI venv UNDER the bind mount at `/home/node/.openclaw/garmin-coach-cli/.venv` so it survives a manual recreate; only the `/usr/local/bin/gcoach` symlink is ephemeral — recreate it via the idempotent `install_cli.sh`, OR have skills/PATH reference an absolute wrapper under the bind mount. Token store + skills already survive (bind mount).
- **Q5 (test account):** USER-GATED — see §B. Confirm we test against the data-rich real account (whose tokens are at `~/.garminconnect`).
- **Q6 (shared refs location):** Put shared references in `workspace/knowledge/garmin/` (matches the `daniels-running-planner` precedent which uses `workspace/knowledge/running/`). NO phantom `garmin-shared` skill. Skills' "Must Read First" point at `/home/node/.openclaw/workspace/knowledge/garmin/*.md`.
- **Q7 (garmin-session userInvocable):** YES — make `garmin-session` `userInvocable` for deterministic selection proof of the auth path.

## B. User-gated items (resolved with user at kickoff)
- Which Garmin account for live testing (recommend the data-rich real account).
- Auth approach: token-copy fast-path vs fresh login command; MFA availability.

## 0. Ground truth (verified live)
1. Workspace is a **host bind mount**: `/root/.openclaw` → `/home/node/.openclaw` (RW). Deploy = `rsync` to `/root/.openclaw/workspace/skills/<name>/`; container sees it immediately, no restart.
2. Existing skills: `garmin` (dir `garmin-cli`, `requires.bins:["gc"]`) and `daniels-running-planner`. Both backed up (repo `backups/` + server `/root/openclaw-skills-backup/`).
3. Model `openai/gpt-5.5`; single agent `main` (identity "Sisi"); sessions at `/home/node/.openclaw/agents/main/sessions/<id>.jsonl`.
4. **Python 3.11.2 only** in container; lib pins `>=3.12` but deps are 3.11-OK → validate (Q2).
5. Installed `gc` bundles an OLDER vendored garminconnect; we build our OWN CLI on the v0.3.4 source at `/home/roman/WORKTEMP/202606/GARMIN/python-garminconnect`. Keep `gc` until Sub-Phase 6.
6. **Token reuse viable**: v0.3.4 `Client.loads()` reads exactly `di_token`/`di_refresh_token`/`di_client_id` — same keys as the user's `~/.garminconnect/garmin_tokens.json`. Validate freshness (refresh via `di_refresh_token`).
7. Exceptions: `GarminConnectConnectionError`, `GarminConnectTooManyRequestsError`, `GarminConnectAuthenticationError`, `GarminConnectInvalidFileFormatError`.

## 1. Target architecture
### 1.1 Data-access CLI `gcoach` (pkg `garmin_coach_cli`)
New name (not `gc`) to avoid collision AND give every Phase-1 skill a unique application fingerprint (`gcoach <subcmd>`). Source in repo `cli/`. Layout: `__main__.py` (argparse, global `--json`/`--account`), `session.py` (S01/S32: token store, retry, error→exit-code), `client_factory.py`, `errors.py`, `jsonio.py`, `commands/{auth,profile,devices,harvest,readiness,load,baseline,activity,goals,raw}.py`.

**Install/deploy:** rsync `cli/` to `/root/.openclaw/garmin-coach-cli/` (under bind mount, OUTSIDE `workspace/skills/` so not parsed as a skill). In container: venv at `/home/node/.openclaw/garmin-coach-cli/.venv` (survives recreate), `pip install -e /home/node/.openclaw/garmin-coach-cli`, `ln -sf .../.venv/bin/gcoach /usr/local/bin/gcoach`. Frontmatter declares `requires.bins:["gcoach"]`.

**Auth/token (S01):** token store `/home/node/.openclaw/workspace/memory/garmin/tokens.json` (bind-mounted, gitignored); `GARMINTOKENS` env points there. `gcoach login --email --password [--mfa|--resume]`, `gcoach status|whoami|logout`. Never print token contents.

**JSON envelope (every command):** `{ok, command, account, fetched_at, params, data, warnings[], source, partial}`; error: `{ok:false, error_kind:rate_limit|auth|connection|not_found|bad_input, message, retry_after}`. Missing data → `ok:true, data:null, warnings:["<metric> unavailable for date"], partial:true` ("unavailable, not normal").

**Error→exit code (S32):** 0 ok; 2 bad_input(args); 3 auth(401, no retry); 4 rate_limit(429, no retry, emit retry_after); 5 connection(bounded 1–2 retries w/ backoff); 6 invalid_file. Only `connection` auto-retried.

**Command surface (Phase 1):** auth: `login/status/whoami/logout`. profile(S02): `profile name|units|user|settings`. devices(S06): `devices list|primary|last-used|settings <id>|solar <id>|alarms`. harvest(S07): `harvest daily-sync --date`, `harvest range --metric --start --end` (28-day chunking), `harvest reload --date`. readiness(S08): `readiness morning|today`, `metric hrv|sleep|rhr|body-battery|stress|spo2|respiration|training-status --date`. load(S10): `load progress --start --end --metric`, `weekly steps|stress|intensity --weeks`, `metric running-tolerance|endurance-score|hill-score`, `activities --start --end`. baseline(S05): `baseline metrics`, `body weighins|composition`. activity(S16): `activity last|get|details|splits|typed-splits|split-summaries|weather|hr-zones|power-zones|exercise-sets|gear <id>`. goals(S04): `goals list`, `training-plans list`, `metric race-predictions`. raw: `raw GET <path>` (read-only).

### 1.2 Memory/state (spec §7) — under bind mount
`/home/node/.openclaw/workspace/memory/garmin/`: `tokens.json`, `athlete_profile.json`(§7.1), `goals/<id>.json`(§7.2), `baseline/<date>.json`(§7.3), `device_capability.json`, `snapshots/<date>.json`(§7.4), `load_state.json`(§7.7), `debriefs/<id>.json`, `audit/<date>.jsonl`. Every file: `schema_version`, `produced_by`, `produced_at`, `confidence`, `data_availability`. Schemas defined in `workspace/knowledge/garmin/data-model.md`. Skills read before overwrite.

### 1.3 Skill mapping (11 spec skills → 7 selectable skills + CLI + refs)
- **S01** → CLI `gcoach auth` + **`garmin-session`** skill (userInvocable).
- **S07** → CLI `gcoach harvest` (infra; folded into readiness/baseline).
- **S32** → CLI error/retry behavior + `knowledge/garmin/resilience.md`.
- **S30** → `knowledge/garmin/explanation.md` (loaded by all coach skills; not selectable).
- **S02** → **`garmin-profile`**. **S04** → **`garmin-goal-intake`**. **S05(+S06)** → **`garmin-baseline`**. **S08** → **`garmin-daily-readiness`**. **S10** → **`garmin-load`**. **S16** → **`garmin-debrief`**.

Net: **7 selectable skills** (`garmin-session`, `garmin-profile`, `garmin-goal-intake`, `garmin-baseline`, `garmin-daily-readiness`, `garmin-load`, `garmin-debrief`) + CLI + `knowledge/garmin/` refs. Each SKILL.md follows the daniels template + Layer-1 conventions (frontmatter what/when/when-NOT; Must Read First; Routing Pseudocode; Canonical Params; Workflow Checklist; Representative `gcoach` Calls; guardrails: coach-not-doctor, label missing data, no false precision). Descriptions must disambiguate from `daniels-running-planner` (ours = read/analyze Garmin data; daniels = design run workouts).

### 1.4 Deploy (`deploy/deploy.sh`)
Per-skill `rsync` to workspace; `rsync cli/` to `/root/.openclaw/garmin-coach-cli/`; run `install_cli.sh` only when CLI changed; verify `openclaw skills list --json` + `gcoach status`. `--skill <name>` for single-skill deploys. Secrets never in repo/rsync set.

## 2. Sub-phases (each shippable + runtime-verified before next)
- **SP0 — Feasibility & Env Lock (S):** decide 3.11 vs 3.12; confirm deploy round-trip; validate token-copy. Exit: `from garminconnect import Garmin` works in chosen venv, `gcoach --help` runs, deploy works, token verdict recorded. No skill work until green.
- **SP1 — CLI core + auth + `garmin-session` + `knowledge/garmin` refs + deploy scripts (L):** auth/status/whoami/logout, envelope, error mapping, refs (data-model, resilience, explanation, units). **USER LOGIN happens here** (or token-copy from SP0). Fixtures F1 "Connect my Garmin", F2 "Is my Garmin connected?" → select `garmin-session`, application = `gcoach status/whoami` toolCall; negative F3 "plan a 10k week" → daniels not session.
- **SP2 — `garmin-profile`(S02) + harvest(S07) (M):** `profile *`, `harvest daily-sync|range|reload`. Fixture "what units/timezone is my Garmin?" → profile; writes athlete_profile.json; daily-sync writes snapshots/<date>.json.
- **SP3 — `garmin-daily-readiness`(S07+S08) (M):** readiness/metric subcommands; green/yellow/orange/red tiered logic vs baseline; medical guardrails. Fixtures "how should I train today?", "am I recovered for intervals?" → readiness; application = readiness morning + metric hrv/sleep/rhr/body-battery sequence; correct "unavailable" labels.
- **SP4 — `garmin-load`(S10) + `garmin-debrief`(S16) (M):** load/weekly/activity subcommands; load_state.json; debriefs/<id>.json. "Am I overtraining?" → load; "how was my last run?" → debrief (`activity last`→`activity splits`). Disambiguated by non-overlapping subcommands.
- **SP5 — `garmin-goal-intake`(S04) + S06 capability + S30 wiring (M):** goals/<id>.json; ask exact race date. "I want to run a marathon in September" → goal-intake NOT daniels (highest collision risk). capability folded into baseline; confirm all skills load explanation.md.
- **SP6 — `garmin-baseline`(S05) + DELETE `garmin` skill + integration (M):** baseline/<date>.json with data-availability matrix + per-domain confidence. Backup then remove `/root/.openclaw/workspace/skills/garmin-cli/` (leave `gc` binary). Re-run ALL prior fixtures for regression.
- **SP7 — Integration & sign-off (S):** run §5.1 marathon orchestration (steps 1–4) + §5.2 daily loop; `skills/REPORT.md` per the reporting template; main agent re-runs ≥1 fixture/skill independently.

Order: 0→1→2→3→4→5→6→7.

## 3. Risks (mitigations in plan)
R1 Py3.12-vs-3.11 (SP0; relax pin / apt 3.12). R2 MFA/expired token (token-copy first, login fallback, `--resume`). R3 data availability on empty account (use data-rich account — §B). R4 container recreate (venv under bind mount + idempotent install). R5 selection ambiguity vs daniels/old-garmin (sharp descriptions + "NOT this skill" + delete old garmin SP6 + per-fixture expected `gcoach` subcommand fingerprints agreed in advance). R6 `requires.bins` eligibility (symlink on PATH, `openclaw skills check`). R7 429 during verification (CLI cache + no retry storm + spaced runs). R8 model nondeterminism (multiple fresh-session runs, majority = pass). R9 curl_cffi install (validate SP0). R10 keep CLI/schema extensible to Phases 2–4 (read-only now, write subcommands namespaced/deferred).

## 4. Per-skill verification contract (applies to every skill)
Per OPENCLAW-RUNTIME-VERIFICATION.md: (1) static readiness (`skills info` eligible + description), (2) runtime SELECTION (fresh session, exact fixture prompt, multiple runs), (3) runtime APPLICATION (the expected `gcoach <subcmd>` toolCall fingerprint in the JSONL, not just final text), (4) wrong-path check (the named adjacent skill not selected first), (5) data-driven final answer consistent with contract. Record per fixture: id, prompt, session id, command, selection evidence, application evidence, wrong-path check, verdict. Developer collects evidence; Reviewer + main agent re-verify representative fixtures.
