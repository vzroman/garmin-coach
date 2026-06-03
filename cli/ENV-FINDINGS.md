# SP0 — Feasibility & Environment Lock — Findings

Date: 2026-06-02 · Verified live against OpenClaw instance `root@161.97.149.242`,
container `openclaw-openclaw-gateway-1`. Evidence below is quoted from actual command
output (secrets/PII redacted).

**Verdict: GREEN.** All three SP0 assumptions de-risked. No blockers for SP1.

---

## 1. Deploy round-trip (host bind mount → container) — WORKS

Bind mount confirmed: server `/root/.openclaw` == container `/home/node/.openclaw`.
Container picks up skill changes immediately, no restart.

**Working deploy command (rsync over sshpass ssh):**
```bash
export SSHPASS='<redacted>'
# ensure parent exists once
sshpass -e ssh -o StrictHostKeyChecking=no root@161.97.149.242 \
  'mkdir -p /root/.openclaw/workspace/skills/'
# deploy a skill dir
rsync -az -e "sshpass -e ssh -o StrictHostKeyChecking=no" \
  /local/path/<skill>/ \
  root@161.97.149.242:/root/.openclaw/workspace/skills/<skill>/
```

**Verify container sees it:**
```bash
sshpass -e ssh -o StrictHostKeyChecking=no root@161.97.149.242 \
  'docker exec openclaw-openclaw-gateway-1 sh -lc "openclaw skills list --json"' | grep _sp0-probe
# -> "name": "_sp0-probe",   (grep exit 0)
```

**Undeploy (rm on server; rsync --delete also works):**
```bash
sshpass -e ssh -o StrictHostKeyChecking=no root@161.97.149.242 \
  'rm -rf /root/.openclaw/workspace/skills/<skill>'
# re-list -> grep -c _sp0-probe == 0 (disappears immediately)
```

Note: a minimal valid SKILL.md needs only YAML frontmatter `name:` + `description:`.
Probe used `name: _sp0-probe`, `description: temporary probe` — listed fine.

Files synced to the host appear owned by uid/gid 1000 (host `roman`) which maps to
container `node` — readable. (Token file copied as root with 644 is also node-readable;
see §3.)

---

## 2. Python version + library install — Python 3.11 WINS

Container has **Python 3.11.2 only** (`/usr/bin/python3.11`); no `python3.12` present.
**Did NOT need to apt-install python3.12** — the v0.3.4 library runs fine on 3.11 at
runtime. The `requires-python>=3.12` pin is a packaging declaration only, not a real
runtime constraint (no 3.12-only syntax in the lib; deps are 3.11-compatible).

**Chosen Python:** 3.11.2
**venv path (under bind mount, survives container recreate):**
`/home/node/.openclaw/garmin-coach-cli/.venv`
**Library deps source (under bind mount, OUTSIDE workspace/skills):**
`/home/node/.openclaw/garmin-coach-deps/python-garminconnect/`
(rsynced excluding `.git tests test_data __pycache__`)

**venv creation:**
```bash
docker exec openclaw-openclaw-gateway-1 sh -lc '
  python3.11 -m venv /home/node/.openclaw/garmin-coach-cli/.venv
  /home/node/.openclaw/garmin-coach-cli/.venv/bin/pip install --upgrade pip'
```

**Install — `--ignore-requires-python` IS REQUIRED on 3.11:**

Without the flag, pip refuses:
```
ERROR: Package 'garminconnect' requires a different Python: 3.11.2 not in '>=3.12'
```
With the flag, it installs cleanly:
```bash
/home/node/.openclaw/garmin-coach-cli/.venv/bin/pip install --ignore-requires-python \
  -e /home/node/.openclaw/garmin-coach-deps/python-garminconnect
# -> Successfully installed garminconnect-0.3.4 curl_cffi-0.15.0 cffi-2.0.0
#    requests-2.34.2 ua-generator-2.1.1 rich-15.0.0 ... (all wheels, no source build)
```

> **For SP1:** when we build our OWN `cli/pyproject.toml`, set `requires-python = ">=3.11"`
> so we don't need `--ignore-requires-python` for our package. We will still install the
> vendored garminconnect dependency in a way that tolerates its `>=3.12` pin (either
> `--ignore-requires-python` on that one install, or vendor/relax its pin in our deps copy).

**curl_cffi — installs and imports cleanly.** Wheel `curl_cffi-0.15.0-cp310-abi3`
(abi3, no local C compile needed) plus its `cffi-2.0.0` C backend. Runtime smoke:
```
curl_cffi 0.15.0
IMPORT_OK
```
from:
```bash
/home/node/.openclaw/garmin-coach-cli/.venv/bin/python -c \
 "from garminconnect import Garmin; from garminconnect.workout import RunningWorkout; \
  import curl_cffi; print('IMPORT_OK')"
```
No errors. SP0 exit criterion `from garminconnect import Garmin` works in chosen venv: MET.

---

## 3. Token reuse — VALID AS-IS (no re-login, no MFA needed)

### Token store layout
Local file `/home/roman/.garminconnect/garmin_tokens.json` is a **single JSON file**
(not a directory) with exactly three keys: `di_token`, `di_refresh_token`, `di_client_id`.
These are precisely the keys `Client.loads()` reads (v0.3.4 `client.py:1100`).

Copied to container store path:
- server `/root/.openclaw/workspace/memory/garmin/tokens.json` (dir 755, file 644)
- container sees it at `/home/node/.openclaw/workspace/memory/garmin/tokens.json`,
  confirmed `READABLE_BY_NODE`.

### The login API that works (v0.3.4)
Signature: `Garmin.login(self, /, tokenstore: str | None = None) -> tuple[str|None, str|None]`
(`garminconnect/__init__.py:553`). `tokenstore` defaults to `os.getenv("GARMINTOKENS")`.

**tokenstore is dir-OR-file aware:** `Client.load(path)` (`client.py:1088`) — if the path
is a directory OR its name does not end in `.json`, it appends `garmin_tokens.json`;
otherwise it reads the file directly. Our store ends in `tokens.json` (ends in `.json`)
so it is **read as a file directly**. (A >512-char string is treated as inline token JSON
instead of a path — not our case.)

Return value `(None, None)` == clean success, no MFA. `(needs_mfa, None)` would signal MFA.

**Exact working call (what SP1's session.py should do):**
```python
import os
os.environ["GARMINTOKENS"] = "/home/node/.openclaw/workspace/memory/garmin/tokens.json"
from garminconnect import Garmin
g = Garmin()
g.login(tokenstore=os.environ["GARMINTOKENS"])   # -> (None, None)
```

### Live read evidence (PII masked)
```
AUTH: success login() -> (None, None)
NAME: ok len=5 first_char='R'
USER_SUMMARY[2026-06-02]: non_null=True keys=87
ACTIVITIES(0,5): count=5   latest_type='strength_training'
```

### Verdict: tokens VALID AS-IS
The token file mtime/size were **unchanged after login** (`mtime=2026-06-02 13:35:52`
== scp time, `size=2068` unchanged), i.e. the library did NOT need to write a refreshed
token — the DI token had not expired and `_token_expires_soon()` did not trigger a
`_refresh_session()` rewrite. (The library WILL auto-refresh-and-rewrite via
`di_refresh_token` when the token nears expiry — `__init__.py:590-595`, `client.py:1153`.)
**No login command needed for SP1.** Token-copy fast-path succeeds.

---

## 4. Account data-richness — RICH (good for real-data fixtures)

Live getters against the real account (counts/availability only):

| Metric / getter | Result |
|---|---|
| `get_full_name()` | present (5 chars) |
| `get_user_summary(today)` | non-null, 87 keys |
| `get_activities(0,500)` | **433 total activities** |
| activity type mix (latest 20) | running 10, strength 5, hiit 3, walking 1, treadmill_running 1 |
| `get_rhr_day(today)` | non-null, 5 keys |
| `get_stress_data(today)` | non-null, 14 keys |
| `get_training_status(today)` | non-null, 5 keys |
| `get_steps_data(today)` | list, 36 intraday buckets |
| `get_body_battery(yesterday,today)` | list len 2 |
| `get_devices()` | list len 1 (one registered device) |
| `get_hrv_data(yesterday)` | **empty/non-null=False** — HRV not tracked |
| `get_sleep_data(today/yest/-2/-3/-5/-7)` | structure returns, but **`sleepTimeSeconds` is null on all sampled dates** — sleep not tracked |

**Implication for SP3 (daily-readiness):** HRV and sleep are genuinely UNAVAILABLE on
this account/device. This is excellent real-world coverage for the "label missing data,
not normal" guardrails — we have live examples of both present metrics (RHR, stress,
body-battery, training-status, steps) AND absent metrics (HRV, sleep) to exercise the
`partial:true` + `warnings[]` envelope path. No need to synthesize empties.

---

## 5. Persistent state left in place (for SP1)
- venv: `/home/node/.openclaw/garmin-coach-cli/.venv` (garminconnect 0.3.4 editable + deps)
- deps source: `/home/node/.openclaw/garmin-coach-deps/python-garminconnect/`
- token store: `/home/node/.openclaw/workspace/memory/garmin/tokens.json`
- `gc` binary and existing skills (`garmin-cli`, `daniels-running-planner`): untouched.
- `_sp0-probe` skill and all throwaway probe scripts: removed.

## 6. Blockers for SP1
**None.** Recommendations carried forward:
1. Set our `cli/pyproject.toml` `requires-python = ">=3.11"`.
2. Install the garminconnect dependency with `--ignore-requires-python` (or relax its pin
   in our deps copy) until/unless we move to 3.12.
3. `gcoach login` exists as a fallback only — not needed now (token-copy works).
4. session.py: point `GARMINTOKENS` at the file path `.../memory/garmin/tokens.json`;
   `login(tokenstore=...)` returning `(None, None)` == authenticated; `(x, None)` == MFA.
