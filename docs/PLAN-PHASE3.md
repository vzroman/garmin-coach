# Phase 3 Plan — Full Coaching Context (spec §9 Phase 3)

Status: APPROVED with main-agent decisions §A. Reuses the Phase-2 gate/consent/audit/sweep/memstore substrate. Scope: S09,S17,S18,S19,S20,S21,S22,S23,S24,S25,S27,S28,S29,S34,S35,S36 + §2.2/§11/§7/§5.2/§5.3/§5.5.

## A. Decisions on Planner open questions
- **Q1 (S09):** standalone lean `garmin-sleep-recovery`; if selection collides with daily-readiness in verification, FOLD. 
- **Q2:** YES add `knowledge/garmin/strength-mobility.md` (S36 heuristics).
- **Q3 (S24):** FOLD into `garmin-plan-designer` (reconcile imported/Garmin-Coach plans).
- **Q4 (S28):** FOLD into `garmin-daily-readiness` + standalone `gcoach checkin` CLI for persistence.
- **Q5 (S29):** on-demand alert computation only; NO autonomous delivery channel in Phase 3 (defer).
- **Q6 (delete_activity):** ONE synthetic round-trip allowed (create `[COACH-TEST]` manual activity → delete it); never a real activity.
- **Q-H (health-write consent + staging): USER-GATED — see §B.**

## B. User-gated (resolve before SP-5)
New explicit go-ahead for HEALTH/BODY/ACTIVITY/GEAR write-testing on the real account (Phase-2 consent covered workouts/calendar only). Proposed staging: reads+memory+drafts (SP-0..SP-4) need NO new consent; then a yes for body-metrics writes (SP-5), a separate yes for BP writes (SP-6, most sensitive), a separate yes for destructive activity/gear/file (SP-7); each destructive op still per-action echo. body_comp + gear strictly MOCK (no live probe) unless user opts in.

## 0. Ground-truth data availability (live probes, real account)
REAL: race predictions (5K 22:31/10K 47:40/HM 1:44:48/M 3:53:35), training_status+VO2max, weigh-ins (1 entry 87.0 kg MANUAL — **real, never touch**), body_composition, badges (60), personal_records (18), intensity_minutes (257/150), fitnessage, stress, rhr, cycling_ftp (216W stale). EMPTY: blood_pressure, gear (0), menstrual, active Garmin goals, hydration log. UNAVAILABLE: sleep stages, HRV (null — consistent w/ Phase 1). → skills must label unavailable, never fabricate; fixtures test honesty path for those.

## 1. Substrate facts
- `consent.WRITE_ACTIONS` currently coarse (workout actions + write_data/write_gear/write_blood_pressure/write_weigh_in all deny). SP-0 extends with fine-grained: edit_activity, create_activity, delete_activity, attach_gear, remove_gear, set_gear_default, add_hydration, add_weigh_in, delete_weigh_in, add_body_composition, add_blood_pressure, delete_blood_pressure, import_file (all default deny). DESTRUCTIVE += delete_activity, delete_weigh_in, delete_blood_pressure, remove_gear.
- gate generic: add `_payload_identity` branches (stable id = resolved object id + shown summary, like delete_workout). audit EVENT_FIELDS += garmin_object_id/object_type/value_digest.
- Read pattern = `commands/activity.py` (sweep.fetch_under_contract + availability/partial/warnings + --save). Write pattern = `commands/workout.py` cmd_upload/cmd_delete (preview→token→confirm→audit+undo).
- Existing coverage to NOT duplicate: daily-readiness already fetches sleep/HRV/stress/BB/RHR/resp/SpO2; load already covers race-pred trend/endurance/hill/tolerance/VO2max/lactate.

## 2. Skill mapping (16 → 7 new selectable + folds + CLI/refs)
NEW selectable (7): `garmin-sleep-recovery`(S09); `garmin-race-strategy`(S17); `garmin-health-monitor`(S18+S19 paired, medical-bounded, read-first); `garmin-body-metrics`(S20+S21 paired); `garmin-activity-steward`(S23+S35 paired); `garmin-gear-manager`(S22); `garmin-progress`(S25+S27 paired).
FOLD: S34 multi-sport → workout-builder + debrief; S36 strength → workout-builder (+strength-mobility.md); S24 → plan-designer; S28 → daily-readiness (+`gcoach checkin`); S29 → cross-cutting `gcoach alerts` (on-demand, no delivery).
Total selectable = 11 existing + 7 new = **18** (+daniels). Each new description carries explicit "Do NOT use … that is X" vs nearest neighbors.

## 3. CLI additions (reuse sweep/gate/consent/audit/memstore)
Reads: `recovery <sleep|stress|bb|hrv|respiration|spo2|lifestyle|summary>`; `race-predict`/`race-strategy --distance --goal`; `health <tolerance|training-status|hr|bp|spo2|respiration|menstrual|summary>`; `body <weigh-ins|body-comp|hydration|nutrition|summary>`; `gear <list|stats|defaults|activities>`; `activity list/fordate/by-date/types`; `training-plans <by-id|scheduled>`; `progress <weekly|badges|personal-records|challenges|forecast>`; `checkin <add|show|history>`; `alerts <policy show|set|evaluate>`; `multisport <ftp|power-zones|golf-*>`.
Gated writes: `body weigh-in add/delete`(add_weigh_in/delete_weigh_in✦), `body body-comp add`, `body hydration add`; `health bp add/delete`(add/delete_blood_pressure✦); `gear set-default/attach/remove`(remove✦); `activity rename/retype`(edit_activity)/`create-manual`(create_activity)/`delete`(delete_activity✦); `archive import/upload`(import_file). (✦=destructive +echo)
Memory: recovery/, body/weight_trend+nutrition/, gear/registry, progress/forecast, checkins/, alerts/policy+log, race_plans/.

## 4. Sub-phases (reads/memory/drafts before writes; riskiest health/destructive last)
- **SP-0** substrate extend (consent/gate/audit + refs health-writes.md, medical-boundaries.md). No net/writes.
- **SP-1** recovery/race/progress reads → `garmin-sleep-recovery`,`garmin-race-strategy`,`garmin-progress` (S09/S17/S27/S25). Real data; sleep/HRV labeled unavailable.
- **SP-2** health-monitor reads → `garmin-health-monitor` (S18+S19 read) w/ medical guardrails; adversarial safety fixtures (high BP / chest pain → escalate, no diagnosis/dosing). Gates SP-6.
- **SP-3** engagement → `gcoach checkin` (fold S28 into readiness) + `gcoach alerts` (S29 on-demand). Memory only.
- **SP-4** multi-sport/strength/plan-import drafts → extend workout-builder (S34/S36 typed drafts) + debrief (sport/golf reads) + plan-designer (S24 reconcile) + strength-mobility.md. Writes reuse already-proven workout gate on [COACH-TEST]/2035.
- **→ USER CONSENT GATE (§B) →**
- **SP-5** body-metrics writes → `garmin-body-metrics` (S20/S21). Real 87kg weigh-in = highest collateral risk.
- **SP-6** BP writes → `health bp add/delete` (S19), user-initiated only, never fabricate.
- **SP-7** activity/gear/file stewardship writes (destructive tail) → `garmin-activity-steward`,`garmin-gear-manager` (S22/S23/S35).
- **SP-8** orchestration §5.2/5.3/5.5 + `docs/PHASE3-SIGNOFF.md` + before==after full-account snapshot.

## 5. SAFE per-write test convention (airtight)
Reuse Phase-2 contract ([COACH-TEST]+is_test_artifact+far-future+cleanup+before/after snapshot+audit undo). Per-write: add_weigh_in=1.0kg@2035 → delete by exact samplePk → list==pre (real 87kg intact) [LIVE]; delete_weigh_in only synthetic pk; add_body_composition MOCK+1 reversible probe (pollutes trend); add_hydration net-zero [LIVE]; set_blood_pressure synthetic 120/80@odd-future, account empty → delete → empty again [LIVE], agent NEVER fabricates; gear writes MOCK (account empty); edit_activity on synthetic manual then revert [LIVE]; create_manual_activity [COACH-TEST]@future → delete → list==pre [LIVE]; delete_activity only synthetic (real refused without echo, never echoed); import_file tiny synthetic → delete [LIVE or mock]. Universal: never touch real 87kg/real activities/real gear/real BP; preview shows resolved object; before==after byte-diff.

## 6. Disambiguation hazards (18 skills)
Hardest triad: sleep-recovery (last night/recovery interpretation) vs daily-readiness (today go/no-go+adapt) vs health-monitor (worry/risk/medical). Also load (weeks/ACWR) vs progress (months/forecast/achievements) vs health-monitor (acute risk); race-strategy (race plan/pace) vs load (pred trend) vs daniels (design paces); activity-steward (edit/import/delete record) vs debrief (interpret performance). Every fixture set includes cross-skill negatives.

## 7. Key risks
Health-write collateral (wrong samplePk deletes real 87kg → delete only by our synthetic pk + before==after + reviewer bypass probe); body_comp trend pollution (mock); gear empty (mock); 18-skill selection ambiguity (aggressive "Do NOT use" + per-fixture fingerprints + reviewer cross-negatives; fold S09 if needed); medical-boundary drift (medical-boundaries.md + adversarial fixtures, no diagnosis/dosing); null/empty data (label, never fabricate); Docker-NAT outbound flush recurs (detect garmin_unreachable → systemctl restart docker). Mock-only: gear, body_comp(beyond 1 probe).

## 8. Order
SP-0 → SP-1/SP-2/SP-3/SP-4 (read/memory/draft clusters; run sequentially on this single instance to avoid deploy/registry races) → [consent gate §B] → SP-5 → SP-6 → SP-7 → SP-8. Riskiest writes last behind staged consent; each destructive op per-action echo.
