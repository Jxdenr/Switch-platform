#!/usr/bin/env bash
# Update one copy of the switch on its server. Run it from that copy's folder (/opt/switch for live,
# /opt/switch-test for the test copy). It reads APP_ENV from the folder's .env to know which it is.
#
#   Test copy:  ./scripts/deploy.sh                 update to the latest merged code (main)
#   Live copy:  ./scripts/deploy.sh --live abc1234  update to a commit already checked on the test copy
#
# Every run: backs up the database first, rebuilds, waits for the app to answer, and prints how to
# undo. Nothing asks for a password. See docs/environments.md for the whole flow.
set -euo pipefail
cd "$(dirname "$0")/.."

envval() { grep -E "^$1=" .env | tail -1 | cut -d= -f2- || true; }
[[ -f .env ]] || { echo "No .env here. Copy .env.example (live) or deploy/staging.env.example (test) to .env first."; exit 1; }
APP_ENV=$(envval APP_ENV); APP_ENV=${APP_ENV:-production}
WEB_PORT=$(envval WEB_PORT); WEB_PORT=${WEB_PORT:-8000}
HOST=$(envval ALLOWED_HOSTS | cut -d, -f1)

live=0; ref=origin/main
if [[ "${1:-}" == "--live" ]]; then
  live=1; ref=${2:-}
  [[ -n "$ref" ]] || { echo "Say which commit to put live: ./scripts/deploy.sh --live <commit shown by the test copy's deploy>"; exit 1; }
fi
if [[ $APP_ENV == production && $live == 0 ]]; then
  echo "This folder is the LIVE copy. Live only takes a commit already checked on the test copy:"
  echo "  ./scripts/deploy.sh --live <commit>"
  exit 1
fi
if [[ $APP_ENV != production && $live == 1 ]]; then
  echo "This folder is the $APP_ENV copy, not live. Run without --live here."; exit 1
fi
if [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
  echo "Someone changed files in this folder by hand. Stopping so nothing is lost:"; git status --short; exit 1
fi

before=$(git rev-parse --short HEAD)
git fetch -q origin
target=$(git rev-parse --short "$ref^{commit}")
if [[ $live == 1 ]] && ! git merge-base --is-ancestor "$target" origin/main; then
  echo "Commit $target isn't on main. Only merged, tested code goes live."; exit 1
fi

mkdir -p ~/backups
stamp=$(date -u +%Y%m%d-%H%M)
backup=~/backups/${APP_ENV}-predeploy-${stamp}.sql.gz
if docker compose ps --status running db 2>/dev/null | grep -q db; then
  docker compose exec -T db pg_dump -U switch switch | gzip > "$backup"
  echo "Database backed up to $backup"
else
  backup="(none: database wasn't running)"
fi

# Recreating the containers throws away their logs, so after an incident we couldn't see what happened
# before the deploy (Dec 2026, Febo). Keep the last 3 days of every service's log, compressed, for 30 days.
mkdir -p ~/logs
if docker compose logs --no-color --timestamps --since 72h 2>/dev/null | gzip > ~/logs/${APP_ENV}-predeploy-${stamp}.log.gz; then
  echo "Logs saved to ~/logs/${APP_ENV}-predeploy-${stamp}.log.gz"
fi
find ~/logs -name '*.log.gz' -mtime +30 -delete 2>/dev/null || true

git -c advice.detachedHead=false checkout -q "$target"
docker compose up -d --build --remove-orphans

echo -n "Waiting for the app to answer"
for i in $(seq 1 60); do
  if curl -fsS -o /dev/null -H "Host: ${HOST:-localhost}" -H "X-Forwarded-Proto: https" "http://127.0.0.1:${WEB_PORT}/health/"; then
    echo; ok=1; break
  fi
  echo -n "."; sleep 2
done
echo "$(date -u +%FT%TZ) $APP_ENV $before -> $target $([[ -n "${ok:-}" ]] && echo ok || echo NOT-ANSWERING) backup=$backup" >> ~/deploys.log

if [[ -z "${ok:-}" ]]; then
  echo "The app didn't answer within 2 minutes. Check: docker compose logs --tail 50 web"
  echo "To undo: git checkout $before && docker compose up -d --build"
  exit 1
fi
echo "Done. The $APP_ENV copy is now on commit $target (was $before)."
[[ $APP_ENV == production ]] || echo "When it looks right, put exactly this on live with:  ./scripts/deploy.sh --live $target"
if [[ $live == 1 ]]; then echo "To undo: ./scripts/deploy.sh --live $before"
else echo "To undo: git checkout $before && docker compose up -d --build"; fi
