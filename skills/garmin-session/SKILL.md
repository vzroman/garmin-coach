---
name: garmin-session
description: Establish and check the Garmin Connect session/authentication that every Garmin coaching skill depends on. Use when the user wants to connect or log in to Garmin, asks whether their Garmin is connected, or asks about their login/auth status. Do NOT use for Garmin DATA questions (readiness, recovery, training load, activities, weekly stats) or for designing run workouts/training plans — those route to the data skills and to daniels-running-planner respectively.
metadata: {"clawdbot":{"emoji":"⌚","requires":{"bins":["gcoach"]}}}
---

# Garmin Session

Owns the Garmin Connect **session/auth layer** for all `garmin-*` coaching
skills. This skill answers "are we connected?" and "connect me" — it does not
fetch health/fitness data and does not plan workouts.

## Must Read First

Read `/home/node/.openclaw/workspace/knowledge/garmin/resilience.md` before
running any `gcoach` command — it defines how to react to each `error_kind`
(auth, rate_limit, connection, invalid_file) and the "unavailable is not
normal" rule. For envelope/privacy conventions see
`/home/node/.openclaw/workspace/knowledge/garmin/data-model.md`.

## When to use

- "Connect my Garmin account" / "log me into Garmin"
- "Is my Garmin connected?" / "what's my login status?"
- "Did my Garmin session expire?" / reconnect after an `auth` error from any
  other garmin skill.

## NOT this skill

- Data questions (readiness, recovery, HRV, sleep, training load, last run,
  weekly steps) → the relevant `garmin-*` data skill.
- "Build me a training plan / 10k week / marathon block" → `daniels-running-planner`.
- Generic raw Garmin CLI browsing → the legacy `garmin` skill (`gc`).

## Routing Pseudocode

```text
if (user wants to connect / log in / authenticate Garmin)
    -> run `gcoach login` workflow (see below)

else if (user asks connection / login / auth status)
    -> run `gcoach status` (and `gcoach whoami` if they want the account name)
    -> report the auth_state + masked name

else if (request is about Garmin DATA or workout planning)
    -> NOT this skill; hand off to the data skill / daniels-running-planner

after any gcoach call
    -> parse `ok`; on ok:false follow resilience.md for the error_kind
```

## Representative Calls

```bash
# Check the session (no env setup needed; defaults to the main token store)
gcoach status

# Confirm which (masked) account is connected
gcoach whoami

# Connect a fresh account (user provides credentials; MFA via --mfa)
gcoach login --email USER@EXAMPLE.COM --password '<pw>' [--mfa 123456]

# Drop the stored session
gcoach logout
```

All commands emit a JSON envelope by default. `auth_state` is one of
`authenticated | expired | rate_limited | not_logged_in` (login may also return
`mfa_required`).

## Workflow Checklist

1. For a status question: run `gcoach status`. If the user wants the account
   identity too, run `gcoach whoami`.
2. Read `auth_state`:
   - `authenticated` → tell the user they're connected; include the **masked**
     account name if available.
   - `expired` / `invalid_file` → session needs re-establishing; offer `gcoach login`.
   - `rate_limited` → STOP; tell them to wait `retry_after` seconds.
   - `not_logged_in` → guide them through `gcoach login`.
3. For a connect request: gather email + password (and MFA code if prompted),
   run `gcoach login`. If it returns `mfa_required`, ask for the code and re-run
   with `--mfa <CODE>`.
4. Give a short direct answer first (connected / not), detail second.

## Guardrails

- **Never reveal tokens or full names.** The CLI only exposes a masked name and
  a boolean/enum state — keep it that way. Do not ask the user to paste tokens.
- Never auto-retry an `auth` (401) or `rate_limit` (429) failure (see resilience.md).
- Don't answer data or planning questions here — hand off.
