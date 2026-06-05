# Garmin Workout Payloads — S13 Compiler Reference

Shared reference backing the `garmin-workout-builder` skill (the SKILL.md
itself is authored in SP-D, when write subcommands exist). This document
describes how `gcoach workout build` / `validate` turn an **intent spec** into
a correct Garmin workout payload — entirely OFFLINE (no network, no writes in
SP-A; upload/schedule arrive in SP-C/D/F).

Backing code: `cli/garmin_coach_cli/step_builders.py` (builders + id tables)
and `cli/garmin_coach_cli/commands/workout.py` (compiler + lint).

## 1. The intent spec (input)

`gcoach workout build --spec <file|->` reads a JSON object:

```json
{
  "name": "W06 Tue - 4x800m Threshold",
  "sport": "running",
  "plan_id": "plan_demo",
  "agent_workout_id": "awk_optional",
  "description": "optional",
  "estimated_duration_secs": 2400,
  "is_test_artifact": false,
  "steps": [
    {"type":"warmup","end":{"type":"time","value":600},
     "target":{"type":"heart.rate.zone","zone":2}},
    {"type":"repeat","iterations":4,"children":[
      {"type":"interval","end":{"type":"distance","value":800},
       "target":{"type":"pace","low_mps":3.4,"high_mps":3.6}},
      {"type":"recovery","end":{"type":"distance","value":400},
       "target":{"type":"heart.rate.zone","zone":1}}
    ]},
    {"type":"cooldown","end":{"type":"time","value":600},
     "target":{"type":"no.target"}}
  ]
}
```

- `sport`: `running | cycling | swimming | walking | hiking | multi_sport |
  fitness_equipment`.
- `steps[]`: each is `warmup | interval | recovery | cooldown | rest | repeat`.
  A `repeat` carries `iterations` and `children[]` (nested repeats allowed).
- `end`: `{type: time|distance|lap.button, value: <number>}` — **time is
  SECONDS, distance is METERS**. `lap.button` is open-ended (no value).
- `target`: see §3. Values (bpm, watts, m/s, zone numbers) are **supplied by
  the caller** — the skill resolves them from `athlete_profile.json` /
  `baseline` (LT HR/pace, FTP, easy/race pace). **This compiler never fetches
  zones from Garmin.**

`estimated_duration_secs` and `name` are optional; both are derived if absent.

## 2. Typed-vs-raw mapping

The library (`garminconnect.workout`) ships pydantic models + typed upload
methods for **running / cycling / swimming / walking / hiking**. There is **NO
typed upload method for multi_sport / fitness_equipment** → those go via raw
`upload_workout(model.to_dict())` (a plain dict). The compiler reflects this:

| sport | `sport_path` | build path | upload method (SP-C/D) |
|---|---|---|---|
| running | typed | `RunningWorkout(...).to_dict()` | `upload_running_workout` |
| cycling | typed | `CyclingWorkout(...).to_dict()` | `upload_cycling_workout` |
| swimming | typed | `SwimmingWorkout(...).to_dict()` | `upload_swimming_workout` |
| walking | typed | `WalkingWorkout(...).to_dict()` | `upload_walking_workout` |
| hiking | typed | `HikingWorkout(...).to_dict()` | `upload_hiking_workout` |
| multi_sport | raw | hand-assembled dict | raw `upload_workout(dict)` |
| fitness_equipment | raw | hand-assembled dict | raw `upload_workout(dict)` |

When pydantic IS installed, typed sports build the real model and call
`.to_dict()` so the emitted payload is byte-identical to what the typed
upload would send. When pydantic is ABSENT (`BaseModel = object` fallback), or
for raw sports, the compiler hand-assembles the SAME dict shape — so the
output is stable either way (R11).

**SP-A installs pydantic** (`deploy/install_cli.sh`, after the garminconnect
editable install). Verify: `from garminconnect.workout import RunningWorkout;
RunningWorkout(workoutName="x", estimatedDurationInSecs=0,
workoutSegments=[]).to_dict()`.

## 3. Builders — endConditions and targets

`step_builders.py` produces the exact dict shapes Garmin expects.

### End conditions (`build_end_condition`)
| spec type | conditionTypeId / key | value |
|---|---|---|
| `time` | 2 / `time` | seconds |
| `distance` | 1 / `distance` | meters |
| `lap.button` | 1 / `lap.button` | none (open-ended) |

### Targets (`build_target`)
| spec target | targetTypeId / key | value fields |
|---|---|---|
| `no.target` (default) | 1 / `no.target` | — |
| `open` | 6 / `open` | — |
| `heart.rate.zone` + `zone` | 4 / `heart.rate.zone` | `zoneNumber` |
| `heart.rate.zone` + `low`/`high` | 4 / `heart.rate.zone` | `targetValueOne/Two` (bpm) |
| `power.zone` + `zone` | 2 / `power.zone` | `zoneNumber` |
| `power.zone` + `low`/`high` | 2 / `power.zone` | `targetValueOne/Two` (watts) |
| `pace` / `speed.zone` + `low_mps`/`high_mps` | 5 / `speed.zone` | `targetValueOne/Two` (m/s) |
| `cadence` + `low`/`high` | 3 / `cadence` | `targetValueOne/Two` (rpm/spm) |

- **Pace is a SPEED target.** Convert pace to m/s (`pace_min_per_km_to_mps`,
  `pace_seconds_per_km_to_mps`) and pass `low_mps`/`high_mps`. Garmin renders it
  back as a pace range. Values are stored low→high (slowest first); the builder
  reorders if needed.
- HR / power accept EITHER a numbered zone OR an explicit bpm/watt range.
- `targetValueOne/Two` ride on the step via the typed model's `extra="allow"`,
  so they survive the typed `.to_dict()` round-trip.

### Conservative defaults + guardrail warnings
- Missing `end` → time/60s + warning.
- Missing / unknown / under-specified `target` → `no.target` + warning (intent
  is never silently dropped — the warning surfaces the missing zone).
- Out-of-bounds values (see `BOUNDS`) → warning, value kept (lint may reject).

## 4. Garmin quirks (must-know)

- **Swimming `sportTypeId` = 4, NOT 3.** Using 3 gets normalized to
  `sportTypeKey="other"` on upload. The `SwimmingWorkout` model and the
  compiler's `SPORT_TYPE` table both use 4.
- **No typed upload for multi_sport / fitness_equipment** → raw
  `upload_workout(dict)` (SP-C/D). The compiler emits a raw dict for these.
- **Helper defaults = TIME end + NO_TARGET.** The library's
  `create_*_step` helpers default to a time end-condition and no target, so
  any distance end-condition or target MUST be set explicitly — the compiler
  always sets both from the spec rather than relying on helper defaults.
- **`stepOrder` is global + contiguous (1..N)** across the whole workout,
  descending into repeat-group children. Repeat groups use an `iterations`
  end-condition (conditionTypeId 7).

## 5. Deterministic naming

Names are deterministic and human-readable, e.g.
`W06 Tue - 4x800m Threshold`. If the spec omits `name`, the compiler
auto-names `"<sport> - <n> steps"` and warns. Use real workout names in
production. The optional `is_test_artifact: true` only TAGS a synthetic test
build by prefixing the name with `[COACH-TEST]` (a convenience for a readiness
probe you intend to clean up); it is NOT required for, and does not gate, real
writes. Garmin's name length limit is **80 chars** (lint rejects longer).

## 6. Validation rules (`gcoach workout validate`)

`validate` = build + pydantic model validation (when present) + structural
lint. It returns `{valid, errors[], pydantic_validated}` and never writes.

Lint rules:
1. `workoutName` non-empty and ≤ 80 chars.
2. `sportType.sportTypeId` matches the requested sport (incl. swimming = 4).
3. `stepOrder` contiguous 1..N across the whole workout, no duplicates.
4. Repeat groups well-formed: `numberOfIterations` ≥ 1, non-empty `children`.
5. `estimatedDurationInSecs` ≈ Σ step durations (within 20% or 60s).
   Distance steps are converted to time via the target speed (or a
   conservative per-sport default).
6. Target values within sane bounds (`BOUNDS`): HR 60–230 bpm / zone 1–5,
   power 30–2000 W / zone 1–7, speed 0.3–12 m/s, cadence 30–250.

A malformed spec (unknown sport/step, empty steps, repeat with no children,
bad JSON) is rejected at build with a `bad_input` / `invalid_file` error.

## 7. `--save` draft (§7.5)

`gcoach workout build --spec <f> --save [--plan <id>]` persists a workout draft
to `memory/garmin/plans/<plan_id>/workouts/<agent_workout_id>.json` via
memstore. The draft carries the common header plus `approval_status: "draft"`,
**null** `garmin_workout_id` / `garmin_scheduled_workout_id` / `scheduled_date`
(populated only after SP-C/D upload/schedule), the spec, and the compiled
payload. No plan id → filed under `plans/unassigned/` with a warning.

## 8. Scope note

SP-A is build + validate ONLY. The write subcommands
(`upload`/`schedule`/`delete`/`apply-window`) are **deferred to SP-C/D/F** and
are not registered; attempting one returns a clear `bad_input` message naming
the owning sub-phase. Nothing in this path contacts Garmin.
