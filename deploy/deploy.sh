#!/usr/bin/env bash
# Deploy garmin-coach skills, knowledge refs, and the gcoach CLI to the
# OpenClaw instance (host bind mount -> container).
#
# Usage:
#   deploy/deploy.sh                 # deploy everything (cli + knowledge + all skills)
#   deploy/deploy.sh --skill NAME    # deploy a single skill (+ knowledge, no cli)
#   deploy/deploy.sh --cli           # deploy the cli package only
#
# Requires SSHPASS in the environment (the instance ssh password).
# Bind mount: server /root/.openclaw == container /home/node/.openclaw.
set -euo pipefail

HOST="root@161.97.149.242"
SSH_OPTS="-o StrictHostKeyChecking=no"
SSH="sshpass -e ssh ${SSH_OPTS}"
RSYNC_E="sshpass -e ssh ${SSH_OPTS}"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SKILLS_SRC="${REPO_ROOT}/skills"
CLI_SRC="${REPO_ROOT}/cli/"

REMOTE_SKILLS="/root/.openclaw/workspace/skills"
REMOTE_KNOWLEDGE="/root/.openclaw/workspace/knowledge/garmin"
REMOTE_CLI="/root/.openclaw/garmin-coach-cli"

# Never ship secrets or build cruft.
EXCLUDES=(
  --exclude '.git' --exclude '__pycache__' --exclude '*.pyc'
  --exclude '.venv' --exclude '*.egg-info'
  --exclude 'tokens.json' --exclude 'memory/garmin/tokens.json'
  --exclude 'accounts' --exclude '.env'
)

require_sshpass() {
  : "${SSHPASS:?Set SSHPASS to the instance ssh password before deploying}"
}

deploy_knowledge() {
  echo ">> knowledge -> ${REMOTE_KNOWLEDGE}"
  $SSH "$HOST" "mkdir -p ${REMOTE_KNOWLEDGE}"
  rsync -az --delete -e "$RSYNC_E" "${EXCLUDES[@]}" \
    "${SKILLS_SRC}/knowledge/garmin/" "${HOST}:${REMOTE_KNOWLEDGE}/"
}

deploy_skill() {
  local name="$1"
  local src="${SKILLS_SRC}/${name}/"
  if [[ ! -d "$src" ]]; then
    echo "!! skill not found: ${name}" >&2; exit 2
  fi
  echo ">> skill ${name} -> ${REMOTE_SKILLS}/${name}"
  $SSH "$HOST" "mkdir -p ${REMOTE_SKILLS}/${name}"
  rsync -az --delete -e "$RSYNC_E" "${EXCLUDES[@]}" \
    "$src" "${HOST}:${REMOTE_SKILLS}/${name}/"
}

deploy_all_skills() {
  for d in "${SKILLS_SRC}"/*/; do
    name="$(basename "$d")"
    [[ "$name" == "knowledge" ]] && continue
    [[ -f "${d}/SKILL.md" ]] || continue
    deploy_skill "$name"
  done
}

deploy_cli() {
  echo ">> cli -> ${REMOTE_CLI}"
  $SSH "$HOST" "mkdir -p ${REMOTE_CLI}"
  rsync -az --delete -e "$RSYNC_E" "${EXCLUDES[@]}" \
    "$CLI_SRC" "${HOST}:${REMOTE_CLI}/"
  echo ">> NOTE: run deploy/install_cli.sh to (re)install gcoach into the venv."
}

main() {
  require_sshpass
  if [[ $# -eq 0 ]]; then
    deploy_cli
    deploy_knowledge
    deploy_all_skills
  elif [[ "$1" == "--cli" ]]; then
    deploy_cli
  elif [[ "$1" == "--skill" ]]; then
    [[ -n "${2:-}" ]] || { echo "--skill requires a name" >&2; exit 2; }
    deploy_knowledge
    deploy_skill "$2"
  else
    echo "usage: deploy.sh [--cli | --skill NAME]" >&2; exit 2
  fi
  echo ">> done."
}

main "$@"
