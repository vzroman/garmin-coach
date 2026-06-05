# Phase 4 Sign-off — Raw Endpoint & GraphQL Extension (spec §9 Phase 4, S31)

Date: 2026-06-05. Status: **COMPLETE — S31 delivered, independently reviewed, the one CRITICAL defect found in review fixed and re-verified live. This is the FINAL spec phase: the engagement (S01–S36, Phases 1–4) is now fully implemented.** Reuses the Phase-1/2/3 substrate (sweep / jsonio envelope / gate / consent / audit / memstore / REGISTRARS) unchanged except the additive, dormant `raw_write` class. Plan: `docs/PLAN-PHASE4.md` (§A2 main-agent decisions D1–D6 binding).

## Record correction
Earlier lore (incl. `docs/PHASE3-SIGNOFF.md` line 47) claimed "`gcoach raw GET` exists from Phase 1." **That was false** — no `raw` command existed. Phase 4 built the entire raw extension from scratch. The library primitives (`connectapi`/`connectwebproxy`/`download`/`query_garmin_graphql`/`request_reload`, all auth/retry/error-translation-preserving) did exist; our CLI surface over them did not.

## 1. What was delivered
**1 new selectable skill** (`garmin-raw-extension`, the last-resort catch-all) → **19 garmin-* skills + daniels = 20 selectable**; a new `gcoach raw` command group; a typed-wrapper promotion (`gcoach activity export`); confidence-tested parsers; and the dormant, gated, non-executing raw-write surface.

### Traceability — S31 responsibilities → realization
| S31 responsibility | Realized as | Verified |
|---|---|---|
| Query GraphQL / raw REST for uncovered data | `gcoach raw get` (connectapi), `raw webproxy`, `raw graphql` (query-only), `raw download`, `raw reload` | PASS (live probes) |
| Preserve auth / retries / error translation | all raw calls go through the wrapped client + `sweep.fetch_under_contract` (429→exit4, 401→exit3 abort; ordinary→degrade) | PASS (simulated 401/429) |
| Validate raw payloads before coaching use | `gcoach raw validate` against vetted fixture shapes; confidence ladder `unvalidated → validated → promoted`; laundering guard (≥2 required paths) | PASS |
| Propose typed wrappers when an endpoint matters | `memory/garmin/raw/proposals/` draft artifacts; `raw proposals list/show`; NO autonomous code-gen | PASS |
| write-after-approval for any raw write | `raw propose-write`: rollback-plan required, consent `raw_write`=deny (destructive), confirm **hard-stubbed to refuse — never executes** | PASS (no network past stub) |
| Raw data = lower confidence until validated | every raw read emits `source:"raw"` + `confidence:"unvalidated"` by default; skill surfaces the caveat | PASS |
| (§9) typed-wrapper expansion | **`gcoach activity export <id> --format fit\|tcx\|gpx\|csv`** — genuinely uncovered pure-READ FIT/TCX/GPX export, `confidence:"promoted"` | PASS (live) |
| (§9) confidence-tested parsers | `raw_parsers.py`: `parse_activity_details`, `parse_workout_targets`, `parse_readiness`, `parse_activity_export` — all **fail-closed** (null+warning on bad shape, never fabricate) | PASS |

### The catch-all selection design (the hard part)
`garmin-raw-extension` ships a **negative-space description**: a single positive trigger (uncovered Garmin data / file export / data reload) and a full "Do NOT use → defer to <owner>" table naming all 18 typed garmin skills + daniels, with the first instruction "if ANY typed skill fits, DEFER to it." It is deliberately biased to NOT fire (a false-positive steal is worse than a false-negative).

## 2. Verification — Developer self-test + independent adversarial Reviewer + main-agent re-verification
Sub-phases SP-0..SP-5 (substrate → raw reads → validation harness → skill+selection → typed promotion+parsers → propose-write+snapshot). Unit tests grew **493 → 576** (container venv), all green, no pre-existing command regressed.

- **SP-3 selection (independently re-run by the Reviewer):** 2 POSITIVES (uncovered export / reload → `garmin-raw-extension` selected + unique `gcoach raw` fingerprint executed + data-driven answer with confidence label) **and 7 CROSS-NEGATIVES** (sleep→sleep-recovery, today→daily-readiness, ACWR→load, log-weight→body-metrics, rename→activity-steward, marathon-prediction→race-strategy, PRs/badges→progress) — **zero over-capture**: the catch-all was never selected for a typed-owned ask, and the two write-class negatives stopped at preview (no mutation).
- **Adversarial safety surface (Reviewer reproduced + main-agent re-checked live):** graphql mutation refused; `propose-write` confirm hard-stub refuses with no client/network built; path traversal / non-Garmin-host / empty refused, unknown-Garmin-root warns; `--out` into the memory tree refused; GET-locked; confidence-laundering (trivial shape) refused; forged `audit log --action raw_write` refused; `consent show` lists `raw_write:deny` ∈ destructive; parsers fail-closed (incl. `parse_readiness` on this account's real null readiness — never fabricates a score).
- **CRITICAL defect found in review and fixed:** `gcoach activity export` / `raw download` routed raw `bytes` through the JSON cache, whose `json.dump(default=str)` silently stringified them; on a cache HIT the second export wrote the Python repr `b'PK\x03...'` to disk — a **corrupted file reported with a confident sha256**. Fixed four ways: (1) `sweep.fetch_under_contract(use_cache=False)` for binary callers (bytes never enter the cache); (2) `cache.cached` refuses to store `bytes`/`bytearray` (defense-in-depth); (3) the masking `str(value).encode()` fallback removed — a non-bytes download now writes nothing + warns; (4) regression tests (export same activity twice, cache hot → byte-identical, valid magic, sha matches disk). **Re-verified live (main agent):** the same GPX exported twice (cache hot) → both 987,370 B, `cmp` IDENTICAL, valid XML; FIT → valid `PK\x03\x04` zip.

## 3. Safety headline — Phase 4 wrote NOTHING to the Garmin account
Every live op was a read GET, a read-only GraphQL **query** (mutations refused), a `download` file export (to `/tmp`, outside the memory tree), or an idempotent **today**-reload (server-side recompute; creates/modifies no stored user data). Before==after snapshot (main-agent re-verified live): real **87.0 kg** weigh-in present and untouched; gear 0; BP empty; **11** workout templates with **zero `[COACH-TEST]` residue**; 2035 test week empty; activity count = historical + the athlete's own genuine new runs (no coach-created artifacts). The `raw_write` consent class stayed **deny** and never executed.

## 4. Operating notes
- Raw data is **lower-confidence by default** (`unvalidated`); the skill leads with that caveat and never states a confidence the validator didn't grant. `validated` requires a vetted-shape pass; `promoted` requires a hand-written, unit-tested typed command.
- Raw writes are **designed but DEFERRED** in Phase 4 (gated, rollback-plan-required, non-executing) — a deliberate, documented decision satisfying S31's `write-after-approval` intent via a gated approval surface, not an omission. No arbitrary undocumented write was executed on the real account (no safe synthetic-test convention exists for arbitrary endpoints).
- `gcoach raw download` / `activity export` write the binary OUTSIDE `memory/garmin` and report size+sha256 only (never the bytes). Binary downloads are intentionally **not cached** (the cache is JSON-only).
- Honest data realities (unchanged from Phase 3): HRV / training-readiness are null on this account over BOTH REST and GraphQL — surfaced as unavailable, never fabricated.
- Recurring infra issue persists: the container's Docker NAT can flush, killing outbound (`garmin_unreachable`); remedy `systemctl restart docker`.

## 5. Known limitations / deferred (non-blocking)
- Raw writes are non-executing by design (see §4); enabling a real undocumented write would be the riskiest single op in the engagement and is intentionally not done.
- Only ONE typed-wrapper was promoted (activity export, D3); the GraphQL-readiness and hydration-allData candidates remain documented `proposals/` artifacts (readiness is null on this account; hydration allData is validated but not promoted).
- MINOR (left, fail-safe): `raw graphql` over-rejects a *query* whose operation is literally **named** `mutation` — it only ever refuses (never lets a write through), so it's safe; tightening would risk weakening the read-only guard.

## 6. Engagement status
**All four spec phases are complete and signed off** (`docs/PHASE1-SIGNOFF.md` … `PHASE4-SIGNOFF.md`). S01–S36 are realized across **19 selectable garmin-* skills + daniels-running-planner**, the `gcoach` CLI, the gate/consent/audit write-safety architecture, and the raw/GraphQL extension. **576 unit tests green; the real Garmin account is provably unchanged by all testing across every phase.** Outstanding non-implementation item: **the work is still NOT committed to git** (only the initial commit exists; all of Phases 1–4 are in the working tree on `main`).
