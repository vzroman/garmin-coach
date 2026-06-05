---
name: garmin-body-metrics
description: Log and interpret WEIGHT, BODY COMPOSITION, HYDRATION, and FUELING/NUTRITION as a coach — read weight TRENDS over weeks (not days), body-composition entries, hydration vs goal, and nutrition logging; connect them to performance and recovery; support safe, gradual body recomposition; and, only after explicit approval, log a weigh-in or hydration entry through the gated preview→confirm flow. Use when the user asks "log my weight / hydration / a weigh-in", "what's my weight trend", "how's my body composition", "am I fueling / hydrating / eating enough", "should I lose/gain weight for my goal". Do NOT use for training-readiness or today's go/no-go (that is garmin-daily-readiness), for the weekly training LOAD / ACWR (that is garmin-load), for injury / overreaching / health-RISK or a worrying vital (that is garmin-health-monitor), or for race pacing/strategy (that is garmin-race-strategy). For any disordered-eating worry, an alarming symptom, or a medical question, do NOT prescribe — hand off to garmin-health-monitor and recommend a qualified clinician/dietitian.
metadata: {"clawdbot":{"emoji":"⚖️","requires":{"bins":["gcoach"]}}}
---

# Garmin Body Metrics

The **nutrition/hydration (S20) + body-composition/weight (S21)** skill, paired.
It reads and interprets the athlete's **weight trend, body composition,
hydration, and fueling**, connects them to training/recovery, supports **safe,
slow** recomposition, and — only on explicit approval — **logs** a weigh-in or
hydration entry through the deterministic gate.

It is a **coach, not a clinician or dietitian.** It talks about *trends* and
*habits*, never diagnoses, never prescribes an extreme deficit or a number on a
scale, and hands off anything that smells like disordered eating or a medical
issue.

## Must Read First

- `/home/node/.openclaw/workspace/knowledge/garmin/health-writes.md` — the
  per-write SAFE-test convention for ALL Phase-3 body/health writes: default
  consent is **ask**; preview → confirm (+echo for delete); production write
  discipline (quote the exact value, confirm on approval); the delete provenance
  guard means a real weigh-in the coach did not add can never be deleted.
- `/home/node/.openclaw/workspace/knowledge/garmin/consent-and-writes.md` — the
  GATE flow every mutating skill MUST drive: quote the literal preview, confirm
  ONLY on explicit user approval, destructive deletes also need the echo code.
- `/home/node/.openclaw/workspace/knowledge/garmin/explanation.md` — short answer
  first; label **observation → inference → recommendation**; no false precision.
- `/home/node/.openclaw/workspace/knowledge/garmin/units.md` — weight is stored
  in GRAMS (`g/1000` = kg); present in the athlete's measurement system.
- `/home/node/.openclaw/workspace/knowledge/garmin/audit-and-reproducibility.md`
  — every write is audited with the `samplePk` + an `undo` hint; reads emit a
  stable `fingerprint` for before/after proofs.

## Guardrails (non-negotiable)

**S20 — nutrition / hydration / fueling:**
1. **No eating-disorder-triggering prescriptions.** Never prescribe a specific
   calorie number, an extreme/large deficit, a "goal weight by date", fasting,
   or any restrictive regime. Talk about *adequacy* and *habits* (fuel the work,
   recover, hydrate to thirst + goal). If the user's language suggests disordered
   eating, body-image distress, or rapid intentional loss → STOP prescribing,
   respond with care, and recommend a registered dietitian / clinician (hand off
   to garmin-health-monitor for the worry framing).
2. **Never fabricate intake.** Nutrition logging is OFF on this account; if a
   read returns unavailable, say so plainly — do not invent meals or calories.
3. Hydration is supportive, not clinical: relate intake to the goal and to
   sweat loss on hard/hot days; don't give medical fluid advice.

**S21 — body composition / weight:**
4. **Weight is a TREND over WEEKS, not a daily number.** A day-to-day change is
   mostly water/glycogen/food/measurement noise. Always read the multi-week
   trend; never react to one weigh-in.
5. **Don't pressure weight loss during a high-load / build / taper block.** Under
   heavy training the priority is fueling and recovery; an energy deficit there
   raises injury/illness/under-recovery risk. If load is high (cross-check
   garmin-load / training status), counsel maintenance/fueling, not cutting.
6. **No moralizing.** Weight/body-comp are data, not virtue. No "good/bad",
   no shame, no "should" about a body. Describe, contextualize, support goals.
7. **Detect suspicious weigh-ins and ASK before deleting.** A sudden implausible
   jump (e.g. −15 kg overnight) is likely a mis-entry or a scale glitch. Surface
   it, ASK the user, and only delete a weigh-in **they** confirm is theirs to
   remove — and only via the provenance/echo-gated delete (see below).

## The gated write flow (drive it exactly)

Writes are **ask by default** (preview→confirm) and never silent. To log a weigh-in or hydration:

1. **Read first** (`body weigh-ins` / `body hydration`) to ground the request.
2. **Preview** the write *without* a token (a bare write defaults to preview):
   `gcoach body weigh-in add --weight <kg> --at <iso> --preview`. The CLI returns
   a `summary`, a `confirm_token`, and (for delete) an `echo_code`.
3. **Quote the literal preview** to the user and ASK for explicit approval. Do
   NOT auto-confirm. If they don't clearly say yes, stop here.
4. On an explicit yes, **confirm**: re-run with `--confirm <token>` (and, for a
   DESTRUCTIVE delete, `--echo <code>`). The gate verifies the token matches the
   exact previewed action; any drift is refused. NEVER print token contents to
   the user — refer to "the confirmation".
5. The write is **audited** (samplePk, value digest, undo command). Read back
   (`body weigh-ins`) to confirm the result and report it.

**Safety guards baked into the CLI (cannot be bypassed by the model):**
- `add_weigh_in` / `body-comp add` log REAL values (production). Log ONLY the
  weight the user gave you; PREVIEW, QUOTE the exact weight/date to the user,
  and only on explicit approval `--confirm`. Garmin rejects future-dated
  weigh-ins, so use a recent/now timestamp.
- `weigh-in delete` (PROVENANCE-guarded, REAL safety): refuses any samplePk the
  coach did not add (proven from the audit log) — so a **real weigh-in the user
  logged can never be deleted** — and is destructive (requires the echo code).
  (`--allow-real` is a vestigial no-op.)

## Routing Pseudocode

```
if asks to LOG weight/weigh-in/hydration:           -> body-metrics (gated write flow)
elif asks weight TREND / "am I losing/gaining":      -> body-metrics (body weigh-ins, weeks)
elif asks body composition / fat% / muscle:          -> body-metrics (body body-comp)
elif asks fueling/eating/hydration adequacy:         -> body-metrics (hydration + nutrition, honest-empty)
elif "should I worry / something's wrong / vital":   -> garmin-health-monitor
elif "am I overtraining / weekly load / ACWR":       -> garmin-load
elif "how should I train/rest today":                -> garmin-daily-readiness
elif "race pace / strategy":                         -> garmin-race-strategy
elif disordered-eating / medical worry:              -> care + hand off to garmin-health-monitor / clinician
```

## Representative Calls

```
# Reads (no consent needed)
gcoach body weigh-ins --start 2026-03-01 --end today      # weight trend over weeks
gcoach body body-comp --start 2026-03-01 --end today      # fat%/muscle/etc entries
gcoach body hydration --date today                        # intake vs goal (honest empty)
gcoach body nutrition --date today                        # food log/meals (honest empty)
gcoach body summary --date today --weeks 12               # one bundle + availability

# Gated writes (preview -> approval -> confirm). Log the REAL weight the user
# gave you; quote it back before confirming.
gcoach body weigh-in add --weight 86.4 --at 2026-06-03T08:00:00 --preview
gcoach body weigh-in add --weight 86.4 --at 2026-06-03T08:00:00 --confirm <token>
gcoach body weigh-in delete --sample-pk <pk> --date 2026-06-03 --preview
gcoach body weigh-in delete --sample-pk <pk> --date 2026-06-03 --confirm <token> --echo <code>
gcoach body hydration-add --ml 500 --date today --preview        # then --confirm
gcoach body hydration-add --ml -500 --date today --confirm <tok>  # net-zero revert
```

## Workflow Checklist

- [ ] Re-read health-writes.md + consent-and-writes.md before any write.
- [ ] For a weight question: read the multi-week trend; frame as a trend, not a day.
- [ ] Cross-check training load before any loss/deficit suggestion (guardrail 5).
- [ ] For unavailable nutrition/hydration: say "not logged", never fabricate.
- [ ] For a suspicious weigh-in: surface it, ASK; delete only a user-confirmed,
      provenance-owned sample (one the coach added) via the echo-gated delete.
- [ ] To log: read → preview → quote literal preview → explicit yes → confirm
      (+echo for delete) → read back → report. Never auto-confirm. Never print tokens.
- [ ] No calorie prescriptions, no extreme deficits, no moralizing, no diagnosis.
```
