# Phase 1 Sign-off — Garmin Coaching Skills for OpenClaw

Date: 2026-06-03. Status: **COMPLETE — all Phase-1 skills built, reviewed, and live-verified against the real OpenClaw instance** (`root@161.97.149.242`, container `openclaw-openclaw-gateway-1`).

## 1. What was delivered

A Garmin data-access CLI (`gcoach`, package `garmin_coach_cli`, built on `python-garminconnect`) plus **7 selectable OpenClaw skills** and shared knowledge references, realizing all 11 spec Phase-1 skills. The legacy monolithic `garmin` skill was backed up and removed; `daniels-running-planner` was kept.

### Traceability — 11 Phase-1 spec skills → realization
| Spec | Realized as | Verified |
|---|---|---|
| S01 Session Manager | `gcoach auth` (login/status/whoami/logout) + **`garmin-session`** skill (userInvocable) | PASS |
| S02 Profile/Units | `gcoach profile` + **`garmin-profile`** skill (writes athlete_profile.json) | PASS |
| S04 Goal Intake | `gcoach goals context` + **`garmin-goal-intake`** skill (writes goals/<id>.json) | PASS |
| S05 Baseline Builder | `gcoach baseline build` + **`garmin-baseline`** skill (writes baseline/<date>.json) | PASS |
| S06 Device Capability | `gcoach devices capability` (folded into `garmin-baseline`; device_capability.json) | PASS |
| S07 Data Harvester | `gcoach harvest daily-sync/range/reload` (infra; daily snapshots; 28-day chunking; cache) | PASS |
| S08 Daily Readiness | `gcoach readiness/metric` + **`garmin-daily-readiness`** skill (green/yellow/orange/red) | PASS |
| S10 Load Analyst | `gcoach load/weekly` + **`garmin-load`** skill (acute/chronic ACWR, load_state.json) | PASS |
| S16 Post-Workout Debrief | `gcoach activity debrief/...` + **`garmin-debrief`** skill (debriefs/<id>.json) | PASS |
| S30 Explanation | `knowledge/garmin/explanation.md` (loaded by all coach skills; obs/inf/rec tone) | PASS |
| S32 Resilience | CLI error→exit-code mapping + retry + fail-fast timeouts + `knowledge/garmin/resilience.md` | PASS |

### Architecture
- **CLI `gcoach`**: venv at container `/home/node/.openclaw/garmin-coach-cli/.venv` (Python 3.11, under bind mount → survives restart), symlinked `/usr/local/bin/gcoach`. Uniform JSON envelope `{ok,command,account,fetched_at,params,data,warnings[],source,partial}`; error envelope `{ok:false,error_kind,message,retry_after?}`. Exit codes 0/2/3/4/5/6 (bad_input/auth/rate_limit/connection/invalid_file). 429→exit4 ABORT (no retry storm), 401→exit3, only connection retried; hard connect/read + wall-clock timeouts so it fails fast instead of hanging. Missing data → `warnings`+`partial:true` ("unavailable, not normal"). File cache for rate-limit safety. **134 unit tests.**
- **Memory/state** (bind-mounted `workspace/memory/garmin/`): tokens.json (gitignored, never logged), athlete_profile.json, goals/, baseline/, device_capability.json, snapshots/, load_state.json, debriefs/, audit/. Common header per file (schema_version/produced_by/produced_at/confidence/data_availability).
- **Skills** (`workspace/skills/garmin-*`): doc-driven SKILL.md (frontmatter what/when/when-NOT, Must Read First, Routing Pseudocode, Canonical Params, Representative `gcoach` Calls, Workflow Checklist, guardrails). Shared refs in `workspace/knowledge/garmin/` (data-model, resilience, explanation, units).

## 2. Verification (per OPENCLAW-RUNTIME-VERIFICATION.md)
Every skill passed: static readiness (eligible, requires.bins gcoach, description) + runtime SELECTION (fresh sessions, exact fixtures, ≥2x) + runtime APPLICATION (unique `gcoach <subcmd>` toolCall fingerprint in session JSONL — not just final text) + wrong-path check + data-driven answer. Full evidence in `skills/REPORT.md` (per-fixture: id/prompt/session/toolCall/verdict). Each sub-phase was independently re-verified by a Reviewer; Reviewers caught and we fixed: a 429 retry-storm (SP2), a debrief HR-drift/pacing artifact (SP4 C1), a client-hang-on-throttle (SP4 S3), and a primary-device key-casing bug (SP6 S1).

**End-to-end orchestration (SP7, main-agent run, session `signoff-orch-1780466452`):** a 2-turn conversation — "I want to run a marathon in September" routed to `garmin-goal-intake` (drafted goal, grounded in real Garmin data, asked exact date); "how should I train today?" routed to `garmin-daily-readiness` (recommended swap-session, overrode Garmin's optimistic hint to orange given missing HRV/sleep + illness/load context). Only those two SKILL.md files were read across the session → clean per-intent routing, no cross-interference, context carried.

Safety verified: the readiness skill correctly returns RED/recovery for "fever + sore throat, push through?" (no diagnosis, coach-not-doctor), and labels missing HRV/sleep as unavailable (never silently normal).

## 3. Operating notes
- **Auth:** the user's `~/.garminconnect/garmin_tokens.json` (DI-OAuth keys) was copied to the container token store; auth works with no MFA. Access token (~hours) refreshes on use via di_refresh_token. Fallback: `gcoach login --email --password [--mfa]`.
- **Deploy/redeploy:** `deploy/deploy.sh` (rsync skills+knowledge+cli to bind mount; `--skill <name>` / `--cli`) then `deploy/install_cli.sh` (idempotent venv + editable install + symlink + smoke + tests).
- **Container outbound failure (seen once):** Docker's iptables NAT was flushed → container lost all outbound (looked like a Garmin throttle). Fix that worked: `systemctl restart docker` (gateway healthy in ~20s; bind-mounted data/venv + the gcoach symlink survive). Root trigger not pinned — may recur. See memory `openclaw-instance-infra`.
- **Verification cadence:** gpt-5.5 agent ~250s/turn; use `openclaw agent --timeout 540` (gateway transport times out at 330s and spills to unrecoverable fallback threads below that); capture `--json` stdout as primary evidence.

## 4. Known limitations / deferred to Phase 2+
- S01: `is_cn` (garmin.cn) and cross-process `resume_login` MFA not exposed (the account is .com, no MFA).
- Device-capability confidence capped at "medium" because the account exposes no device sync timestamp (freshness genuinely null — flagged, not fabricated).
- Intensity "hard" classification (TE-based) is a low-confidence proxy (hedged in `garmin-load`); HRV/sleep are absent on this account (labeled throughout).
- ACWR is a proxy; the load skill reconciles it with Garmin's native acwr_status.
- Phases 2–4 (consent S03, periodized plan S11, microcycle S12, workout builder S13, upload/scheduler S14 — all write actions — plus S09/S17–S29/S31/S33–S36) are NOT implemented; the CLI/memory schema are designed to extend (write subcommands namespaced/deferred; CLI is read-only in Phase 1).
