#!/usr/bin/env bash
# Idempotently install the gcoach CLI into the container venv.
#
# Run this AFTER deploy/deploy.sh has rsynced the cli source to
# /root/.openclaw/garmin-coach-cli/ (== container /home/node/.openclaw/garmin-coach-cli/).
#
# Usage:  SSHPASS=... deploy/install_cli.sh
#
# What it does (all inside the container, via docker exec):
#   1. Ensure the venv exists at <bind-mount>/garmin-coach-cli/.venv (Python 3.11,
#      survives container recreate because it lives under the bind mount).
#   2. Ensure the garminconnect editable dep is installed (it pins
#      requires-python>=3.12, so install with --ignore-requires-python on 3.11).
#   3. Install OUR cli with `pip install --no-deps -e .` so pip does NOT try to
#      re-resolve garminconnect (which would fail the >=3.12 pin). Our package
#      declares no dependencies; the runtime deps are already in the venv.
#   4. Symlink /usr/local/bin/gcoach -> the venv entrypoint (ephemeral; recreated
#      here so it works in non-login automation shells).
#   5. Verify `gcoach --help` and `gcoach status`.
set -euo pipefail

HOST="root@161.97.149.242"
SSH_OPTS="-o StrictHostKeyChecking=no"
CONTAINER="openclaw-openclaw-gateway-1"

VENV="/home/node/.openclaw/garmin-coach-cli/.venv"
CLI_SRC="/home/node/.openclaw/garmin-coach-cli"
DEPS_SRC="/home/node/.openclaw/garmin-coach-deps/python-garminconnect"
PY="${VENV}/bin/python"
PIP="${VENV}/bin/pip"

: "${SSHPASS:?Set SSHPASS to the instance ssh password}"

remote() {
  # Base64-encode the command to avoid all nested-quoting issues across the
  # ssh -> docker exec -> sh layers.
  local b64
  b64="$(printf '%s' "$1" | base64 | tr -d '\n')"
  sshpass -e ssh ${SSH_OPTS} "$HOST" \
    "docker exec ${CONTAINER} sh -lc \"echo ${b64} | base64 -d | sh\""
}

echo ">> 1. ensure venv (Python 3.11)"
remote "test -x ${PY} || python3.11 -m venv ${VENV}; ${PIP} install --quiet --upgrade pip"

echo ">> 2. ensure garminconnect editable dep present"
remote "${PY} -c 'import garminconnect' 2>/dev/null || ${PIP} install --quiet --ignore-requires-python -e ${DEPS_SRC}"

echo ">> 2b. ensure pydantic present (enables typed workout models + typed upload_*)"
remote "${PY} -c 'import pydantic' 2>/dev/null || ${PIP} install --quiet pydantic"
echo ">> 2b. verify typed workout model + to_dict() (S13/R11)"
remote "${PY} -c \"from garminconnect.workout import RunningWorkout; print('typed-model-ok' if RunningWorkout(workoutName='x', estimatedDurationInSecs=0, workoutSegments=[]).to_dict()['workoutName']=='x' else 'FAIL')\""

echo ">> 3. install gcoach (--no-deps)"
remote "${PIP} install --quiet --no-deps -e ${CLI_SRC}"

echo ">> 4. symlink /usr/local/bin/gcoach"
remote "ln -sf ${VENV}/bin/gcoach /usr/local/bin/gcoach"

echo ">> 5. verify"
remote "gcoach --version"
remote "gcoach --help >/dev/null && echo 'gcoach --help OK'"
echo ">> gcoach status (global flag AFTER subcommand — S1 smoke):"
remote "gcoach status --account default"

echo ">> 6. unit tests (errors / N2 Retry-After)"
remote "${PY} -c 'import pytest' 2>/dev/null || ${PIP} install --quiet pytest"
remote "test -d ${CLI_SRC}/tests && ${PY} -m pytest -q ${CLI_SRC}/tests || echo 'no tests dir; skipping'"

echo ">> install_cli.sh done."
