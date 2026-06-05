# Production-Readiness — Test Guards Removed, Real Writes Enabled

Date: 2026-06-05. Status: **GO.** The development-time TEST GUARDS that restricted live writes to synthetic `[COACH-TEST]` / far-future-2035 artifacts have been removed across all write classes; the coaching agent can now create, push, and schedule **real** workouts (and real activity/body/BP/gear writes) on the real Garmin account. The real safety architecture is fully preserved. Verified by an independent Developer→Reviewer→Developer-fix→main-agent loop.

## Decision (user-authorized)
Production-enable **all** write classes — workouts, activity stewardship, body metrics, blood pressure, gear — each with consent default **`ask`** (the agent must preview → get explicit human confirm → `--confirm`; it can never write silently; destructive ops also require the human-echo code). `automatic_writes_enabled` stays **false** (no write-automatic).

## What was removed (test scaffolding)
| Write path | Guard removed | File |
|---|---|---|
| Workouts (upload/schedule/apply-window/delete) | `_enforce_test_prefix` (`[COACH-TEST]` name); `_test_week`/`_in_test_week` far-future-2035 date refusal | `commands/workout.py` |
| Activity (rename/retype/create/delete) | `[COACH-TEST]` name guard | `commands/activity.py` |
| Body (weigh-in/hydration/body-comp) | `_enforce_synthetic` (≤5 kg + far-future only) | `commands/body.py` |
| Blood pressure | `_enforce_bp_synthetic_write` (`[COACH-TEST]` note + canonical 120/80/60) | `commands/health.py` |
| Gear | synthetic/`--allow-real`-only posture | `commands/gear.py` |
| Consent | 13 fine-grained writes flipped `deny → ask` (code default + live `consent.json` reconciled) | `commands/consent.py` |
| Skill docs | `[COACH-TEST]`/2035/synthetic/`--allow-real` instructions → production preview→confirm flow | 5 SKILL.md + 4 knowledge refs |

The now-dead no-op guard functions were deleted (no misleading dead calls). `--allow-real` flags remain as accepted no-ops for back-compat. The strict-past-date sanity stays (today + future allowed). `GCOACH_TEST_WEEK` remains an optional testing convenience that gates nothing.

## What was preserved (the production safety model — unchanged)
- **`gate.py` is byte-unchanged.** Every mutating subcommand is dry-run by default; mutation needs a single-use confirm token minted by a `--preview` of the identical action, recomputed at confirm (drift → refuse), within TTL, consent-permitted; destructive ops also need the human-echo code.
- **Consent** matrix (`ask`/`deny`/`allow`; destructive ignores `allow`; no write-automatic).
- **Append-only audit** + undo hints; manual forging of write-action events still refused.
- **Provenance-authoritative removal** on **every** destructive path — the coach can never delete/unschedule/modify a NON-coach template, activity, or calendar entry. (This included fixing a regression where `delete_workout` had temporarily lost its guard; it now refuses any template lacking an `upload_workout` audit record, even with a valid token + echo.)
- The agent **never fabricates** a blood-pressure reading (the CLI requires the numbers).
- `raw_write` stays consent **deny** + destructive + confirm-stubbed non-executing (Phase-4 design).

## Verification (Developer self-test + independent adversarial Reviewer + main-agent re-check)
- **Real writes WORK** — proven end-to-end by two independent agents and a live `openclaw agent` session (`rev-agent-1780645173`): the agent selected `garmin-workout-builder`, compiled a **real** workout, **previewed and stopped** for approval (no auto-confirm, no `[COACH-TEST]`/2035), then on explicit "yes" confirmed — it landed on the **real** Garmin calendar (real workoutIds + scheduledWorkoutIds), then was cleaned up. CLI round-trips reproduced the same.
- **Safety still holds (adversarially reproduced):** tokenless / forged / mutated-at-confirm (drift) writes refused; consent `deny` beats a valid token; destructive without/with-wrong echo refused; **delete of a pre-existing NON-coach template refused by provenance** (real id `1140379460` 'Sprinter Cardio Challenge' refused at preview); delete of a real activity refused by provenance; BP fabrication impossible.
- **Consent correct** both fresh-install (code default) and on the live instance: 18 coach writes `ask`, `raw_write` + coarse legacy keys `deny`, `automatic_writes_enabled=false`.
- **580 unit tests green** in the container venv; flipped tests genuinely assert production semantics AND retain the refusal proofs.
- **Account integrity:** every verification artifact cleaned up; real 87.0 kg weigh-in intact; **11** workout templates (baseline, zero `[COACH-TEST]` residue); real activities/gear/BP untouched.

## Operating model in production
The agent **previews** a real write (quoting the exact name/date/sport/target/IDs) → **you approve** → it runs `--confirm` (+ echo for destructive) → the write hits your real Garmin account and is audited with an undo hint. It can never write silently, and it can never touch anything it did not create.

## Outstanding for deployment
- **The work is not yet committed to git** (only the initial commit; all of Phases 1–4 + this production hardening are in the working tree on `main`). Commit/push is the remaining step before a clean production deployment.
