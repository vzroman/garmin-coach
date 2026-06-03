# Garmin Coaching — Data Model & Envelope Conventions

Shared reference for all `garmin-*` skills. Read the part relevant to your task.

## 1. The `gcoach` JSON envelope (every CLI call returns this)

Success:

```json
{
  "ok": true,
  "command": "status",
  "account": "default",
  "fetched_at": "2026-06-02T13:35:52Z",
  "params": {},
  "data": { },
  "warnings": [],
  "source": "garmin_connect",
  "partial": false
}
```

Error:

```json
{ "ok": false, "command": "status", "account": "default",
  "error_kind": "auth", "message": "...", "retry_after": 30 }
```

Rules for skills:
- Always parse `ok` first. If `ok:false`, follow `resilience.md` for the `error_kind`.
- `fetched_at` is UTC ISO-8601 (trailing `Z`). State it when freshness matters.
- `data:null` + a `warnings[]` entry + `partial:true` means **the metric is
  genuinely unavailable** for that date — surface it, never silently treat as zero.
- `source` and `account` are provenance; carry them into any memory you write.

## 2. Memory layout (under the bind-mounted workspace)

`/home/node/.openclaw/workspace/memory/garmin/`

| File | Purpose | Owner sub-phase |
|---|---|---|
| `tokens.json` | Garmin session tokens (SECRET, gitignored) | session |
| `accounts/<name>/tokens.json` | Per-account tokens (`--account <name>`) | session |
| `athlete_profile.json` (§7.1) | Identity, units, timezone, baselines | profile |
| `goals/<id>.json` (§7.2) | Race/training goals + exact dates | goal-intake |
| `baseline/<date>.json` (§7.3) | Per-domain baselines + availability matrix | baseline |
| `device_capability.json` | Which metrics the device can produce | baseline |
| `snapshots/<date>.json` (§7.4) | Daily harvested metric snapshot | harvest |
| `load_state.json` (§7.7) | Rolling training-load state | load |
| `plans/<id>/plan.json` (§7.3 Plan) | Periodized multi-week plan (versioned) | plan-designer |
| `plans/<id>/versions/v<N>.json` | Plan version snapshots (S33) | plan-designer |
| `plans/<id>/workouts/<awid>.json` (§7.5) | Workout drafts filed under the plan | workout-builder |
| `debriefs/<id>.json` | Per-activity debrief | debrief |
| `audit/<date>.jsonl` | Append-only action log | all |

## 3. Common file header (every memory file carries these)

```json
{
  "schema_version": 1,
  "produced_by": "garmin-session",
  "produced_at": "2026-06-02T13:35:52Z",
  "confidence": "high|medium|low",
  "data_availability": { "<metric>": "available|unavailable|partial" }
}
```

Rules:
- **Read before overwrite.** Merge, do not clobber, prior `data_availability`.
- `confidence` reflects data completeness, not the coach's certainty of advice.
- Timestamps are UTC ISO-8601.

## 3a. Canonical file schemas

### Athlete Profile — `athlete_profile.json` (§7.1, owner: garmin-profile)

Common header + an `athlete_profile` object:

```json
{
  "schema_version": 1, "produced_by": "garmin-profile",
  "produced_at": "2026-06-02T12:00:00Z", "confidence": "high",
  "data_availability": {"profile_id":"available","unit_system":"available",
                        "timezone":"available","settings":"available", "...": "..."},
  "athlete_profile": {
    "garmin_profile_id": 127072248,        // numeric id (gear ops)
    "display_name": "Roman",                // human name (own profile; OK to store)
    "gear_display_name": "9c9a481d-...",    // GUID displayName for gear endpoints
    "unit_system": "metric",                // metric | statute
    "timezone": "Asia/Aqtobe",              // IANA tz from userprofile_settings.timeZone
    "locale": "en",
    "measurement_prefs": {
      "measurement_system": "metric", "time_format": "time_twelve_hr",
      "date_format": "mmddyyyy", "number_format": "decimal_period",
      "power_format": "watt", "heart_rate_format": "bpm", "temperature_unit": "C"
    }
  }
}
```

Built by `gcoach profile build [--save]`. `--save` reads-existing-then-merges
(never blind-clobbers the prior `data_availability`).

### Daily Snapshot — `snapshots/<date>.json` (§7.4, owner: garmin-harvest)

Common header + `date` + a `metrics` map carrying the raw per-metric payloads
(audit/raw pointer; downstream skills derive interpretations). The header's
`data_availability` is the per-metric `available|unavailable` map from the sweep.
Metrics covered: summary, heart_rates, rhr, hrv, sleep, stress, body_battery,
respiration, spo2, intensity_minutes, training_readiness, training_status,
activities. A null/empty metric is recorded `unavailable` — never treated as zero.

Written by `gcoach harvest daily-sync --date <date> --save`.

### Load State — `load_state.json` (§7.7, owner: garmin-load)

Common header + the rolling training-load state. Written by
`gcoach load assess --save`. ACWR is an injury-risk PROXY, not a verdict; the
risk classification itself is added by the garmin-load skill.

```json
{
  "schema_version": 1, "produced_by": "garmin-load",
  "produced_at": "2026-06-02T12:00:00Z", "confidence": "high|medium|low",
  "data_availability": {"activities":"available","adaptation.training_status":"available",
                        "recovery.hrv":"unavailable","recovery.sleep":"unavailable", "...": "..."},
  "date_range": {"start": "2026-05-06", "end": "2026-06-02"},
  "acute_window":   {"start":"2026-05-27","end":"2026-06-02","days":7,"load":105.0,"per_day":15.0},
  "chronic_window": {"start":"2026-05-06","end":"2026-06-02","days":28,"load":412.0,"per_day":14.7},
  "acwr": 1.02,                     // acute per_day / chronic per_day; null on empty/short window
  "acwr_reason": null,              // populated when acwr is null
  "acwr_band": "optimal (0.8-1.3): sweet spot",
  "load_source": ["activityTrainingLoad"],  // or duration_x_intensity_fallback
  "weekly_volume_by_sport": {"running": {"count": 12, "duration_min": 540.0, "distance_km": 96.0, "load": 380.0}},
  "intensity_distribution": {"easy_sessions": 9, "hard_sessions": 3, "unknown_intensity_sessions": 0, "easy_pct_of_classified": 75.0},
  "long_sessions_28d": 2, "rest_days_28d": 6, "monotony": 1.4,
  "flags": ["..."],                 // acwr_high|acute_load_spike|high_monotony|too_little_easy|few_rest_days
  "adaptation_metrics": {"training_status": {"vo2max": 49, "training_status": "MAINTAINING_3", "acwr_status": "OPTIMAL"}, "...": "..."},
  "recovery_index": {"inputs": {"rhr": {"...": "..."}, "...": "..."}, "score": 61, "availability": {"hrv":"unavailable","sleep":"unavailable", "...": "..."}},
  "trend_direction": "stable|ramping_up|ramping_up_sharply|detraining|unknown",
  "missing_signals": ["recovery.hrv", "recovery.sleep"]
}
```

### Athlete Baseline — `baseline/<date>.json` (§7.3, owner: garmin-baseline)

Common header + the factual starting profile assembled by `gcoach baseline build
--save`. Five domains, a per-domain availability matrix, per-domain confidence,
and a conservative training-capacity estimate. HRV + sleep are observed-absent on
this account → labeled `unavailable`, never substituted; the recovery domain's
confidence reflects that. Sparse history sets `conservative_beginner_planning`.

```json
{
  "schema_version": 1, "produced_by": "garmin-baseline",
  "produced_at": "2026-06-02T12:00:00Z", "confidence": "high|medium|low",
  "data_availability": {"training_volume.activities":"available",
                        "fitness_anchors.training_status":"available",
                        "recovery_baselines.hrv":"unavailable",
                        "recovery_baselines.sleep":"unavailable","...":"..."},
  "date": "2026-06-02",
  "baseline_report": {
    "window": {"start": "2026-03-10", "end": "2026-06-02", "weeks": 12},
    "training_volume": {"n_activities": 40, "by_sport": {"running": {"count": 30, "duration_min": 2100.0, "distance_km": 360.0}},
                        "longest_session_by_sport": {"running": {"longest_min": 120.0, "longest_km": 21.0}},
                        "longest_session_overall_min": 120.0, "long_sessions": 4,
                        "consistency": {"window_weeks": 12, "active_days": 50, "active_days_pct": 59.5,
                                        "weeks_with_activity": 11, "missed_weeks": 1, "typical_weekly_duration_min": 210.0}},
    "fitness_anchors": {"training_status": {"vo2max": 49, "training_status": "MAINTAINING_3", "acwr_status": "OPTIMAL"},
                        "race_predictions": {"time5K": 1200, "timeMarathon": 12600}, "...": "..."},
    "recovery_baselines": {"inputs": {"rhr": {"...":"..."}, "...":"..."}, "recovery_score": 70, "note": "..."},
    "body_trends": {"latest_weight_kg": 71.0, "weight_delta_kg": -1.0, "n_weighins": 8},
    "device_capability": {"primary_device": {"...":"..."}, "freshness": {"stale": false, "...":"..."},
                          "capability_matrix": {"...":"..."}, "missing_capabilities": [{"metric":"hrv","why_it_matters":"..."}]},
    "sparsity": {"sparse_history": false, "conservative_beginner_planning": false, "reason": null},
    "training_capacity_estimate": {"typical_weekly_duration_min": 210.0, "longest_session_min": 120.0,
                                   "primary_sport": "running", "vo2max": 49, "conservative_beginner_planning": false}
  },
  "availability_matrix": {"training_volume": {"activities":"available"},
                          "recovery_baselines": {"hrv":"unavailable","sleep":"unavailable","rhr":"available","...":"..."},
                          "...": "..."},
  "per_domain_confidence": {"training_volume":"high","fitness_anchors":"high",
                            "recovery_baselines":"medium","body_trends":"medium","device_capability":"high"},
  "training_capacity_estimate": {"...": "..."},
  "conservative_beginner_planning": false
}
```

### Activity Debrief — `debriefs/<activity_id>.json` (owner: garmin-debrief)

Common header + the per-activity debrief inputs. Written by
`gcoach activity debrief <id|last> --save`. Execution signals are arithmetic;
the narrative debrief + adherence read are added by the garmin-debrief skill.

```json
{
  "schema_version": 1, "produced_by": "garmin-debrief",
  "produced_at": "2026-06-02T12:00:00Z", "confidence": "high|medium|low",
  "data_availability": {"summary":"available","splits":"available","hr_zones":"available",
                        "weather":"available","power_zones":"unavailable", "...": "..."},
  "activity_id": "19876543210",
  "summary": {"sport":"running","duration_min":30.0,"distance_km":5.0,"avg_hr":150,"max_hr":170,
              "avg_pace_s_per_km":360.0,"avg_power":null,"avg_cadence":180,"elevation_gain_m":40,
              "aerobic_training_effect":3.0,"training_effect_label":"TEMPO"},
  "execution_signals": {
    "pacing": {"computed": true, "split_type": "positive_split", "second_vs_first_pct": 5.7},
    "hr_drift": {"computed": true, "drift_bpm": 11.0, "drift_pct": 7.6},
    "time_in_hr_zone": {"computed": true, "zones": [{"zone":2,"pct":80.0}]},
    "cadence_consistency": {"computed": true, "cv_pct": 1.2},
    "power_consistency": {"computed": false, "reason": "not cycling or no splits"}
  },
  "weather": {"...": "..."}, "gear": ["..."], "exercise_sets": null,
  "scheduled_workout": null,        // matched scheduled workout, or null (none in Phase 1)
  "scheduled_match_note": "no scheduled workout to compare on that date — analyzing execution only"
}
```

### Periodized Plan — `plans/<id>/plan.json` (§7.3 Plan, owner: garmin-plan-designer)

The versioned multi-week plan. `gcoach plan create --goal <id> --save` scaffolds
the STRUCTURE (phase calendar, down weeks, rest days, weekly-target skeleton,
guardrails, risk notes) deterministically; the **skill fills the coaching
content** (concrete weekly volumes, quality counts, the microcycle). `plan
version` snapshots into `versions/v<N>.json` and bumps `version`. NO Garmin
writes — only local memory. §7.5 workout drafts live under `plans/<id>/workouts/`.

```json
{
  "schema_version": 1, "produced_by": "garmin-plan-designer",
  "produced_at": "2026-06-03T12:00:00Z", "confidence": "medium",
  "data_availability": {"goal":"available","baseline":"unavailable"},
  "plan_id": "plan-run-20260920",
  "version": 1,
  "goal_id": "goal-marathon-20260920",
  "goal_ref": {"goal_id":"...","goal_type":"race","target_event":"Berlin Marathon",
               "target_date":"2026-09-20","priority":"A","risk_tolerance":"moderate"},
  "sport": "running",
  "start": "2026-06-03", "end": "2026-09-20", "weeks": 15,
  "days_per_week": 4, "rest_days_per_week": 3,
  "periodization": {
    "model": "linear", "down_week_every": 4, "taper_weeks": 2,
    "phases": [
      {"week": 1, "phase": "base", "start": "2026-06-03", "end": "2026-06-09",
       "is_down_week": false, "focus": "aerobic base ...",
       "weekly_target": {"volume_min": null, "volume_km": null,
                         "long_session_min": null, "quality_sessions": null,
                         "rest_days": 3, "intensity_note": null}}
      // ... one entry per week; phase in base|build|peak|taper|race|recovery
    ]
  },
  "weekly_targets": [ {"week":1,"phase":"base","is_down_week":false,
                       "volume_min":null,"...":"..."} ],   // flat mirror the skill fills
  "guardrails": {"min_rest_days": 1, "max_weekly_volume_jump_pct": 10,
                 "back_to_back_quality_allowed": false, "notes": ["..."]},
  "risk_notes": ["HIGH-RISK goal (marathon/ultra) ...", "no baseline on file ..."],
  "workouts": [],            // inline §7.5 refs; drafts also under plans/<id>/workouts/
  "adaptation_history": [],  // S15 appends approved adaptations
  "action_level": "draft"    // NO Garmin write; scheduling is workout-builder's job
}
```

## 4. Account-name handling (PRIVACY)

- **Session layer (`gcoach status|whoami`, garmin-session):** only ever exposes
  a **masked** name (`R******* (len=8)`) and a boolean/enum auth state.
- **Profile layer (`gcoach profile *`, garmin-profile):** may surface and persist
  the athlete's **own** display name in `athlete_profile.json` — it is the user's
  own profile and is needed for personalization. This is the one allowed place.
- **Always:** never request, log, or persist token strings (`di_token` /
  `di_refresh_token` / `di_client_id`) anywhere.
