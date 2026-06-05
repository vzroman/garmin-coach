# Garmin Coaching — Alerts (S29, cross-cutting, on-demand)

Alerting (S29) is **cross-cutting**, not a standalone selectable skill. There is
**no autonomous delivery and no cron** (PLAN §A Q5): alerts exist only when
`gcoach alerts evaluate` is run — on demand. The existing skills reference it
rather than a new skill owning it:

- **garmin-daily-readiness** surfaces the `morning-plan` and `data-quality`
  alerts as part of the morning note.
- **garmin-health-monitor** surfaces `urgent-health` (read-only, never diagnoses
  — see `medical-boundaries.md`).

`gcoach alerts evaluate` is **memory only**: it reads the latest SAVED state
under `memory/garmin/` (readiness snapshot, health, progress forecast,
check-ins) and performs **no Garmin call**. It never writes to Garmin.

## Alert classes

| class | urgency | meaning |
|---|---|---|
| `morning-plan` | normal | the day's readiness-driven plan note (tier → action) |
| `warning` | elevated | a single signal worth easing off / watching |
| `urgent-health` | urgent | escalation-worthy health signal — describe + recommend a clinician; NEVER diagnose |
| `schedule-change` | elevated | today's planned session likely needs moving/adapting (route via the gated workout-builder flow) |
| `data-quality` | low | missing/conflicting inputs lowering confidence (HRV + sleep are usually unavailable on this account) |
| `celebration` | low | a PR / badge / positive milestone |

Each alert carries `{class, urgency, evidence, recommended_action, suppressed,
suppressed_reason?}`. `evidence` always cites the concrete value(s) and date so
the coach can quote them.

## Suppression (noisy/redundant) + quiet hours

- **Per-class enable** — `alerts policy set --class <name> on|off`.
- **Suppression window** — the same alert `key` does not re-fire within
  `suppression_hours` (default 12); read from `memory/garmin/alerts/log.jsonl`.
- **Quiet hours** — read from `consent.json` (one source of truth). Non-urgent
  alerts are suppressed inside quiet hours.
- **`urgent-health` is NEVER suppressed** by quiet hours or the window. (It can
  only be silenced by a deliberate `policy set --class urgent-health off`, which
  the coach should not rely on for safety.)

Fired alerts (and suppressed ones, marked) are appended to
`memory/garmin/alerts/log.jsonl` for de-dup/audit.

## Commands

```bash
gcoach alerts policy show
gcoach alerts policy set --class data-quality off
gcoach alerts policy set --suppression-hours 6
gcoach alerts evaluate                 # against today's latest saved state
gcoach alerts evaluate --date yesterday --at 2026-06-03T23:30:00Z
```
