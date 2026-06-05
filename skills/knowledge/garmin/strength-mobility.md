# Strength & Mobility Programming — S36 Heuristics

Conservative, complementary strength/mobility programming for an endurance
athlete. Backs the **Strength & Mobility** section of the `garmin-workout-builder`
skill (S36 is FOLDED there — there is no separate strength skill). These are
HEURISTICS for placing 1-2 supporting sessions a week; they are NOT a
rehabilitation or clinical program.

> **Hard boundary — no rehab prescription.** Strength here is *general
> complementary work* for a healthy athlete. Anything that is rehab for a
> diagnosed injury, pain management, or return-to-play after injury is a
> **clinician's job** (physio/doctor). If the user describes pain, an injury, or
> asks for a rehab protocol → decline the prescription and refer to a clinician.
> You may still place gentle low-impact *aerobic* alternatives (below) while they
> are under care, but do not design corrective/rehab loading.

## 1. How much, and where to place it

- **1-2 sessions/week.** One is plenty for most endurance athletes in a heavy
  block; two only when running/cycling volume leaves room. Never let strength
  creep to 3+ during an endurance build — it competes for recovery.
- **Place so it does NOT compromise the key sessions.** The week's KEY sessions
  (the quality run/ride and the long session) own priority. Strength goes where
  it least taxes them:
  - **Best:** same day as a hard quality session, AFTER the run/ride (consolidate
    the hard day so easy days stay easy), or on an easy/recovery aerobic day.
  - **Acceptable:** a standalone day at least ~24 h (ideally ~48 h for heavy
    lower-body) before a key quality session or the long run.
  - **Avoid:** heavy lower-body strength the day BEFORE a key quality run/ride or
    long session, and never on a planned full rest day (keep ≥1 true rest day).
- **Lower vs upper/core.** Heavy lower-body lifting has the largest interference
  with running/cycling legs — give it the most clearance. Core/mobility/upper is
  low-interference and can sit almost anywhere, including before easy days.

## 2. Conservative sets/reps/progression

- **Strength (general):** 2-4 working sets, ~5-12 reps for the main lifts; leave
  1-3 reps in reserve (do not train to failure during an endurance block —
  failure spikes fatigue cost). Compound, low-skill movements for time-poor
  endurance athletes.
- **Mobility:** short daily-to-3x/week routines; hold/flow, not loaded — no
  formal progression needed.
- **Progression:** add load/reps **slowly** — think one small step every 1-2
  weeks, only when the previous load was clean. The same "never jump aggressively"
  rule as endurance volume. When in doubt, hold.
- **Track sets when present.** If the user logs strength activities with exercise
  sets, read them (`gcoach activity exercise-sets <id>`) to ground progression in
  what was actually done — never invent sets that were not recorded.

## 3. Adjust during peak / race week / illness

- **Peak block:** trim strength to **1 maintenance session**, lighter load,
  fewer sets — preserve the quality of the key endurance sessions.
- **Race week / taper:** drop heavy lower-body entirely; keep at most light
  mobility / activation. Nothing new, nothing that leaves legs sore.
- **Illness / heavy fatigue:** skip strength first. It is the most expendable
  load when recovery is compromised; resume gently once recovered.

## 4. Complementary, not hidden load (the guardrail)

Strength is meant to SUPPORT the endurance plan, not quietly add a third hard
day. **Make its cost visible:**

- Count strength toward the week's total stress when judging whether the athlete
  is recovered — do not treat it as "free."
- Never let a strength session turn an intended easy/recovery day into a
  de-facto hard day (heavy lower-body on an easy day defeats the purpose).
- If the athlete is already fatigued (poor readiness, rising load/ACWR), CUT
  strength before cutting the key endurance work.
- Surface the trade-off to the user; do not bury strength as if it were neutral.

## 5. Low-impact aerobic alternatives

For deload, return from a niggle (NOT injury rehab — see the boundary above), or
simply lower-impact cross-training, prefer:

- **Fitness equipment** (indoor bike/elliptical/rower) — modeled as a
  `fitness_equipment` workout draft.
- **Walking / hiking** — gentle aerobic, low impact; `walking` / `hiking` drafts.

These keep aerobic stimulus while sparing the joints; they substitute for, not
add to, the endurance load that day.

## 6. Building strength drafts (how it maps to a workout)

Garmin has no first-class "weights with sets/reps" structured-workout payload for
upload, so a planned strength session is drafted one of two ways:

- **`fitness_equipment` circuit draft** — model the session as timed
  work/rest steps (e.g. a `repeat` of `interval` work + `rest`), giving the
  athlete a structured timer on the watch. This is the standard drafting path
  (raw `sportTypeId` 6; see `workout-payloads.md`).
- **Read-back of logged sets** — for ANALYSIS of a completed strength session,
  use `gcoach activity exercise-sets <id>` (the debrief path), not a build.

Manual logging of a supporting-work activity (e.g. a gym session done off-watch)
is `create_manual_activity` and is **only** done when the user explicitly asks —
it is a gated write (SP-7), never automatic.

All drafts are OFFLINE. Any actual upload/schedule reuses the existing,
already-proven gated workout path (`[COACH-TEST]`, far-future test week,
preview→confirm) — there is NO new write surface for strength/multi-sport.
