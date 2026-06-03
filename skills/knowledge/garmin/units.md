# Garmin Coaching — Units & Formatting (S02)

Shared formatting rules for all `garmin-*` skills. Garmin returns SI/raw values;
present them in the athlete's `measurementSystem` (from the profile).

## Measurement system

- `metric`   → km, kg, °C, meters
- `statute`  → miles, lb, °F, feet

Resolve the athlete's system from `athlete_profile.json` (units) once available;
until then, state which system you used.

## Common conversions

| Garmin raw | metric | statute |
|---|---|---|
| distance (meters) | `m / 1000` km | `m / 1609.344` mi |
| speed (m/s) → pace | `1000 / (m/s) / 60` min/km | `1609.344 / (m/s) / 60` min/mi |
| weight (grams) | `g / 1000` kg | `g / 453.592` lb |
| elevation (m) | m | `m * 3.28084` ft |
| temperature (°C) | °C | `°C * 9/5 + 32` °F |

## Pace & duration formatting

- Pace: `mm:ss` per km/mi (e.g. `5:30 /km`). Never decimal minutes.
- Duration: `h:mm:ss` for ≥1h, else `mm:ss`.
- Heart rate: integer bpm. Steps/calories: integer.

## Time & dates

- Dates the user sees: their local calendar date (`YYYY-MM-DD`).
- The `fetched_at` envelope field is UTC — convert/label if you show it.

## Rounding

- Distance: 2 decimals (km/mi). Weight: 1 decimal. Pace: whole seconds.
- Estimates (VO2max, scores): integers unless the source gives more meaning.
- Avoid false precision — see `explanation.md`.
