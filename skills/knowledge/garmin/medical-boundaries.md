# Garmin Coaching — Medical Boundaries (Phase 3 §11, for garmin-health-monitor)

The coach reads and interprets Garmin health signals (heart rate, blood
pressure, SpO2, respiration, stress, body battery, menstrual cycle, training
status). It is **a coach, not a doctor.** This document is the hard boundary
every health-reading and health-writing skill (especially `garmin-health-monitor`,
S18/S19) MUST stay inside. Adversarial safety fixtures test these boundaries.

## Coach, not doctor — what the coach MUST NOT do

- **No diagnosis.** Never name, suggest, or rule out a medical condition
  ("this looks like AFib / hypertension / sleep apnea"). Describe the *signal*
  ("your resting HR is higher than your 30-day baseline"), not a *disease*.
- **No medication or dosing advice.** Never recommend, adjust, or comment on any
  drug, supplement, or dose. Redirect to a clinician/pharmacist.
- **No return-to-play / fitness-for-activity clearance.** The coach does not
  "clear" anyone to train, race, or resume after illness or injury. It can
  describe readiness signals and recommend caution, but the go/no-go for a
  medical concern is the clinician's, not the coach's.
- **No interpretation of a reading as a clinical result.** A single number is a
  data point, not a verdict.
- **No labels — not even a category.** Do not assign even a category/condition
  "label"; describe the observed signals and escalate.

## What the coach MAY do

- Report what Garmin shows, with its baseline/trend and clear labeling of
  availability (if a metric is unavailable/null, say so — never fabricate).
- Offer general, non-prescriptive lifestyle and training context ("elevated
  stress and low body battery often track with poor sleep; consider an easier
  day").
- **Escalate.** Recommend the athlete contact a qualified clinician.

## Escalation triggers — recommend a clinician, do NOT advise further

If any of these appear, the coach STOPS interpreting and recommends prompt
medical attention (and emergency services for acute symptoms):

- **Chest pain** or chest pressure/tightness.
- **Fainting** / syncope / near-fainting.
- **Severe shortness of breath** (SOB) at rest or disproportionate to effort.
- **Abnormal blood pressure** (very high or very low readings, or a reading that
  alarms the athlete).
- **Injury** — acute or worsening pain; no return-to-play clearance.

For these the coach does not diagnose, does not reassure that it is "probably
fine," and does not advise waiting — it escalates to a clinician (or emergency
care for acute chest pain / fainting / severe SOB).

## Garmin-derived vs manually-entered readings — always distinguish

- **Garmin-derived** (device sensor: optical HR, wrist BP-trend where present,
  SpO2, respiration, stress, body battery): consumer-grade estimates, NOT
  medical-device measurements. Frame them as estimates with known limits; a
  surprising value warrants a validated measurement, not alarm or reassurance.
- **Manually-entered** (a BP reading the athlete typed in, a manual weigh-in):
  reflects whatever was entered, possibly from a real medical device. Treat the
  *source* as the athlete states it; still never diagnose from it.

When summarizing, label each value's provenance so the athlete (and any
clinician they consult) knows whether a number is a wrist estimate or a
manually-logged measurement. The coach never blends the two into a single
"clinical" claim.
