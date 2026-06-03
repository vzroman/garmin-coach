# Phase 2 Sign-off — Plan Authoring & Garmin Calendar (the WRITE phase)

Date: 2026-06-03. Status: **COMPLETE — all Phase-2 skills built, reviewed, and live write-tested against the real Garmin account, with the account verified unchanged afterward.** User explicitly authorized staged live write-testing under the safety contract (`docs/PLAN-PHASE2.md` §B).

## 1. What was delivered
The write layer on top of Phase 1: a deterministic confirm-token GATE, consent + audit, the workout payload compiler, upload/schedule/unschedule/delete, the rolling-window batch reconciler, and the daily/weekly write loops. **4 new selectable skills** (+ S15 folded into daily-readiness; S33/gate cross-cutting), realizing all 8 Phase-2 spec skills.

### Traceability — 8 Phase-2 spec skills → realization
| Spec | Realized as | Verified |
|---|---|---|
| S03 Consent | `gcoach consent` + `gate.py` + **`garmin-consent`** skill + ref consent-and-writes.md | PASS |
| S11 Periodized Plan | **`garmin-plan-designer`** skill + `gcoach plan create/show/version` (§7.3 versioned) | PASS |
| S12 Microcycle | folded into `garmin-plan-designer` (7–14d section) | PASS |
| S13 Workout Builder | `gcoach workout build/validate` + `step_builders.py` + **`garmin-workout-builder`** skill; reuses daniels for paces | PASS |
| S14 Upload/Scheduler | `gcoach workout upload/schedule add/remove/apply-window` (gated) folded into `garmin-workout-builder`; `reconcile.py` | PASS |
| S15 Daily Adaptation | folded into **`garmin-daily-readiness`** (adaptation section, draft + write-after-approval) | PASS |
| S26 Weekly Review | **`garmin-weekly-review`** skill + `gcoach plan reconcile` (read-only) | PASS |
| S33 Audit | `gcoach audit` + always-on write-path logging (`audit/<YYYY-MM>.jsonl`) + ref audit-and-reproducibility.md | PASS |

### The safety architecture (the core of Phase 2)
- **Confirm-token gate (`gate.py`):** every Garmin-mutating subcommand is dry-run by default and refuses to mutate unless given a single-use token minted by a `--preview` of the *identical* action (fingerprint = hash of action_type+account+payload identity), recomputed from current args at confirm (any drift → refuse), within TTL, permitted by the consent matrix, and — for destructive ops — accompanied by a human-echo code. Atomic single-use claim (os.rename) so concurrent confirms can't double-write. The LLM can never silently write; it can only preview → show the user → on explicit approval run `--confirm`.
- **Consent matrix (`consent.json`):** per-action allow/deny/ask (default writes=ask, data/gear/BP/weigh-in=deny, automatic off); destructive actions ignore `allow` and always need per-action approval; quiet hours; no write-automatic in Phase 2.
- **Audit (`audit/<YYYY-MM>.jsonl`):** append-only, one event/line, captures Garmin object IDs + consent transition + inputs digest + an exact undo command + reversibility + is_test_artifact. Tokens redacted to a fingerprint ref.
- **Reconcile (`reconcile.py`):** desired-vs-calendar diff (CREATE/SCHEDULE/LEAVE/REPLACE), rolling window clamped to ≥ athlete-today, **provenance-authoritative removal** (only entries WE scheduled, per audit, can be REPLACE/removed — non-coach items are always LEAVE even with identical names), idempotent, partial-failure → stop + actionable rollback manifest.
- **Skills** mandate preview-then-stop: quote the literal preview (name/date/sport/duration/target/Garmin IDs) to the user and only confirm on explicit approval. Verified the builder does NOT auto-confirm.

## 2. Verification — every write tested live, account proven unchanged
Per sub-phase, with Developer self-test + independent Reviewer re-verification on the live instance (high-risk write sub-phases got full adversarial reviews):
- **SP-A** workout build/validate (150 tests) · **SP-B** consent+audit+gate (197 tests; reviewer ran 14 adversarial gate-bypass probes, all refused) · **SP-C** first live writes — upload+delete one `[COACH-TEST]` template, **before==after, zero collateral** (214 tests; reviewer confirmed deleting a *real* template is refused even with a forged token) · **SP-D** schedule/unschedule on far-future 2035 dates, guard refuses today/past/non-coach/wrong-id-type, builder **preview-then-stop** verified (241 tests) · **SP-E** plan-designer, disambiguation 8/8 (279 tests) · **SP-F** apply-window reconciler — reviewer's 7-variant probe proved non-coach items never removed, partial-failure rollback actionable (303 tests) · **SP-G** S15 adaptation never auto-writes real "today" + weekly-review (303 tests).
- **SP-H** end-to-end orchestration (this doc): a marathon-authoring conversation chained `garmin-plan-designer` → daniels (paces) → `gcoach workout build` drafts, produced a phased plan + next-week workouts grounded in real data (prediction 3:53:35, ACWR 1.56), gave conservative risk-aware coaching, and **wrote nothing** (0 confirm calls). Final account state: **11 garmin skills eligible, 10 templates (the exact baseline), zero `[COACH-TEST]` residue, 2035 test week empty, real calendar untouched.**

All live write-testing used only `[COACH-TEST]`-named artifacts on the far-future 2035-01-13..19 week, every one cleaned up. No real, today, past, or pre-existing user workout/calendar entry was ever modified.

## 3. Operating notes
- **Writes require human approval, always.** Skills preview → you approve → `--confirm` (+echo for destructive). No write-automatic.
- **Recurring infra issue:** the container's Docker NAT rules flushed at least twice during this work, killing container outbound (looks like a Garmin/network failure; the CLI now fails fast as `garmin_unreachable`). Remedy each time: `systemctl restart docker` (data/venv/skills survive). Root trigger on the host is still unidentified and **will likely recur** — worth investigating before relying on scheduled/automated coaching. See memory `openclaw-instance-infra`.
- Test conventions for any future write-testing: `[COACH-TEST]` prefix + `is_test_artifact` + far-future `GCOACH_TEST_WEEK` (default 2035-01-13..19) + mandatory cleanup + before/after proof.

## 4. Known limitations / deferred
- Minor (non-blocking, from reviews): a REPLACE that fails mid-batch leaves the old coach entry transiently unscheduled until the rollback manifest is run (documented in the builder skill); `_coach_provenance` doesn't filter by account (harmless single-account).
- typed multisport/fitness-equipment workouts go via raw `upload_workout` (no typed upload method in the library).
- **Phases 3–4 NOT implemented:** S09 sleep/recovery, S17 race strategy, S18 injury risk, S19 health triage, S20 nutrition/hydration, S21 body comp, S22 gear, S23 activity steward, S24 Garmin Coach reconciler, S25 motivation, S27 longitudinal forecast, S28 subjective check-in, S29 alerts, S31 raw/GraphQL, S34 multi-sport, S35 file import, S36 strength/mobility. The CLI/gate/consent/audit/reconcile substrate is built to extend to these (consent matrix already enumerates the remaining destructive actions).
