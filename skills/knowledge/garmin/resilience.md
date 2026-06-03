# Garmin Coaching — Resilience & Error Handling (S32)

How every `garmin-*` skill must react to `gcoach` outcomes. Read this first
before running any `gcoach` command.

## Exit codes ↔ error_kind

| exit | error_kind | meaning | what the CLI already did | what YOU do |
|---|---|---|---|---|
| 0 | — | success | — | use `data` |
| 2 | `bad_input` / `not_found` | bad args / missing resource | nothing | fix the command; do not retry blindly |
| 3 | `auth` | session expired/invalid (401) | **no retry** | route to `garmin-session`: run `gcoach status`; tell the user to reconnect |
| 4 | `rate_limit` | Garmin 429 | **no retry**, emits `retry_after` | STOP. Tell the user to wait `retry_after` seconds. Do not hammer. |
| 5 | `connection` | transient network/5xx | bounded retries w/ backoff already attempted | report a temporary connectivity issue; offer to retry later |
| 6 | `invalid_file` | malformed token store | nothing | route to `garmin-session`; the session needs re-establishing |

Only `connection` is auto-retried by the CLI. Never wrap `gcoach` in your own
retry loop for `auth` or `rate_limit` — that risks lockout.

## "Unavailable is not normal"

When a command returns `ok:true, data:null, partial:true` with a warning like
`"hrv unavailable for 2026-06-02"`:

- The metric is genuinely missing (device didn't record it, or the account
  doesn't track it). On this account, **HRV and sleep are commonly null.**
- Say so plainly: "Your device did not record HRV for that day." Do NOT
  substitute 0, do NOT silently skip it, do NOT invent a value.
- If a recommendation depends on the missing metric, lower your confidence and
  say which input you lacked.

## Partial data

If some metrics returned and others were `partial`, give the answer you can and
explicitly list what was unavailable. Prefer a partial honest answer over a
falsely complete one.

## Never expose secrets

`gcoach` never prints tokens or full names. Do not ask the user for, echo, or
store token contents or full PII. The masked name is the only identity signal.
