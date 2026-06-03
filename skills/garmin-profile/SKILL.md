---
name: garmin-profile
description: Report the athlete's Garmin profile — display name, unit system, timezone, locale, and measurement preferences — and persist the canonical athlete profile to memory. Use when the user asks what units or timezone their Garmin is set to, to show their Garmin profile, or who they are on Garmin. Do NOT use for connection/login/auth status (that is garmin-session), nor for training data/readiness/recovery/load/activities or for designing run workouts/training plans (those route to the other garmin-* data skills and to daniels-running-planner).
metadata: {"clawdbot":{"emoji":"⌚","requires":{"bins":["gcoach"]}}}
---

# Garmin Profile

Owns the athlete's **identity, units, timezone, and locale** for all `garmin-*`
coaching skills. It answers "what units/timezone am I on?", "show my Garmin
profile", "who am I on Garmin?" — and persists the canonical Athlete Profile
(§7.1) that downstream skills read for unit formatting and timezone-correct dates.

It does NOT establish/check the session (that is `garmin-session`) and does NOT
fetch fitness/health data or plan workouts.

## Must Read First

- `/home/node/.openclaw/workspace/knowledge/garmin/units.md` — measurement
  systems (metric/statute), conversions, pace/temperature formatting. Use the
  athlete's resolved `unit_system` for everything you present.
- `/home/node/.openclaw/workspace/knowledge/garmin/explanation.md` — answer shape
  (short answer first); label every statement **observation → inference →
  recommendation**. Coach, not doctor. No false precision.
- `/home/node/.openclaw/workspace/knowledge/garmin/data-model.md` — the `gcoach`
  envelope, the §7.1 athlete_profile schema, the common file header, and the
  read-before-overwrite (merge, don't clobber) rule.

## When to use

- "What unit system / timezone is my Garmin set to?"
- "Show me my Garmin profile" / "what's my Garmin display name / locale?"
- "Who am I on Garmin?" / a downstream skill needs the profile id, units, or tz.

## NOT this skill

- "Is my Garmin connected?" / "log me in" / auth-expired errors → **garmin-session**.
- Readiness, recovery, HRV, sleep, training load, last run, weekly stats →
  the relevant `garmin-*` data skill.
- "Build me a 10k week / marathon plan" → **daniels-running-planner**.

## Routing Pseudocode

```text
if (user asks units / timezone / locale / display name / "my Garmin profile")
    -> run `gcoach profile build --save`  (assembles + persists §7.1)
    -> present unit_system + timezone (+ locale, display name) from the envelope
    -> for a single field only, the focused calls work too:
         units/temperature -> `gcoach profile units`
         raw settings      -> `gcoach profile settings`
         numeric profile id-> `gcoach profile user`

else if (user asks connection / login / auth status)
    -> NOT this skill; hand off to garmin-session

else if (request is Garmin DATA or workout planning)
    -> NOT this skill; hand off to the data skill / daniels-running-planner

after any gcoach call
    -> parse `ok`; on ok:false follow resilience.md for the error_kind
```

## Representative Calls

```bash
# Build + persist the canonical athlete profile (preferred for profile questions)
gcoach profile build --save

# Just the units / temperature / measurement prefs
gcoach profile units

# Just the display name; raw settings (tz/locale/formats); raw user profile (id)
gcoach profile name
gcoach profile settings
gcoach profile user
```

All commands emit a JSON envelope. `profile build` returns
`data.athlete_profile` with `garmin_profile_id`, `display_name`, `unit_system`,
`timezone`, `locale`, and `measurement_prefs`, plus a `data_availability` map.

## Workflow Checklist

1. **Read existing first.** Before overwriting, the CLI merges
   `memory/garmin/athlete_profile.json` (read-existing-then-merge); you may also
   read it to answer instantly if fresh.
2. Run `gcoach profile build --save` (or a focused `profile units` for a narrow
   question).
3. Parse `ok`. On `ok:false`, follow `resilience.md` for the `error_kind`
   (auth → hand to garmin-session; rate_limit → stop and report `retry_after`).
4. Present the answer **units-first / timezone-first**: e.g. "Metric (km, kg,
   °C); timezone Asia/Aqtobe; locale en." Cite the real values from the envelope.
5. If any field is `unavailable` in `data_availability`, say so plainly — never
   invent a default. Note that confidence reflects completeness, not certainty.

## Guardrails

- Use the athlete's resolved `unit_system` consistently (units.md). Don't mix
  systems or show false precision.
- The athlete's own **display name is allowed** here (it's their own profile);
  still never print or persist token contents or anything beyond the profile.
- Don't answer auth/connection or data/planning questions — hand off.
