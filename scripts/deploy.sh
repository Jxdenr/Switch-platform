#!/usr/bin/env bash
# Update one copy of the switch on its server. Run it from that copy's folder (/opt/switch for live,
# /opt/switch-test for the test copy). It reads APP_ENV from the folder's .env to know which it is.
#
#   Test copy:  ./scripts/deploy.sh                 update to the latest merged code (main)
#   Live copy:  ./scripts/deploy.sh --live abc1234  update to a commit already checked on the test copy
#
# The test copy runs the pretend-carrier check (scripts/preflight.sh) after each deploy. Live refuses a
# commit that hasn't passed it on the test copy (rollbacks to an older commit are exempt). Emergency only:
#   ./scripts/deploy.sh --live abc1234 --skip-preflight "why"   (the reason goes in ~/deploys.log)
#   ./scripts/deploy.sh --no-preflight                         (test copy: deploy without running it)
#
# Freeze: while ~/switch-freeze exists (scripts/freeze.sh on "why"), live deploys and live rollbacks are
# refused before anything is touched. Emergency only: --override-freeze "why" (logged in ~/deploys.log).
# The test copy ignores the freeze.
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

live=0; rollback=0; ref=origin/main; explicit_ref=0; skip_reason=""; run_preflight=1; freeze_reason=""
while (( $# )); do
  case "$1" in
    --live) live=1 ;;
    --rollback) rollback=1 ;;
    --skip-preflight) skip_reason=${2:-}; shift
      [[ -n "$skip_reason" && "$skip_reason" != --* ]] || { echo "Say why, e.g. --skip-preflight \"live is down, fix can't wait\""; exit 1; } ;;
    --no-preflight) run_preflight=0 ;;
    --override-freeze) freeze_reason=${2:-}; shift
      [[ -n "$freeze_reason" && "$freeze_reason" != --* ]] || { echo "Say why, e.g. --override-freeze \"rollback: calls failing\""; exit 1; } ;;
    --*) echo "Unknown option: $1"; exit 1 ;;
    *) [[ $explicit_ref == 0 ]] || { echo "Only one commit may be specified."; exit 1; }
       ref=$1; explicit_ref=1 ;;
  esac
  shift
done
if [[ $live == 1 || $rollback == 1 ]]; then
  [[ $explicit_ref == 1 ]] || { echo "Specify the commit for --live or --rollback."; exit 1; }
fi
if [[ $APP_ENV == production && $live == 0 ]]; then
  echo "This folder is the LIVE copy. Live only takes a commit already checked on the test copy:"
  echo "  ./scripts/deploy.sh --live <commit>"
  exit 1
fi
if [[ $APP_ENV != production && $live == 1 ]]; then
  echo "This folder is the $APP_ENV copy, not live. Run without --live here."; exit 1
fi
# A freeze (scripts/freeze.sh) stops live deploys and rollbacks before any backup, pull or restart.
FREEZE_FILE=${SWITCH_FREEZE_FILE:-$HOME/switch-freeze}
if [[ $live == 1 && -f "$FREEZE_FILE" ]]; then
  if [[ -z "$freeze_reason" ]]; then
    echo "Live is FROZEN, so nothing was changed. The freeze says:"
    sed 's/^/  /' "$FREEZE_FILE"
    echo "Lift it with ./scripts/freeze.sh off once the person who set it agrees."
    echo "Emergency only: add --override-freeze \"why\""
    exit 1
  fi
  echo "WARNING: deploying to live DURING A FREEZE. Reason: $freeze_reason"
  echo "$(date -u +%FT%TZ) production OVERRIDE FREEZE ($(head -1 "$FREEZE_FILE")): $freeze_reason" >> ~/deploys.log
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

if [[ "$target" != "$before" ]]; then
  if git merge-base --is-ancestor "$target" HEAD; then
    [[ $rollback == 1 ]] || { echo "Older commit: use --rollback explicitly."; exit 1; }
  else
    [[ $rollback == 0 ]] || { echo "Rollback target must be an ancestor of HEAD."; exit 1; }
    git merge-base --is-ancestor HEAD "$target" || { echo "Target diverges from HEAD."; exit 1; }
  fi
elif [[ $rollback == 1 ]]; then
  echo "Rollback target is already running."; exit 1
fi

# Live only takes code that passed the pretend-carrier check on the test copy (scripts/preflight.sh).
if [[ $live == 1 && $rollback == 0 ]]; then
  full=$(git rev-parse "$target^{commit}")
  if grep -qs " $full passed " ~/preflight-passed.log; then
    echo "Pretend-carrier check passed on the test copy for $target: $(grep " $full passed " ~/preflight-passed.log | tail -1 | cut -d' ' -f1,4-)"
  elif [[ -n "$skip_reason" ]]; then
    echo "WARNING: putting $target live WITHOUT a passed pretend-carrier check. Reason: $skip_reason"
    echo "$(date -u +%FT%TZ) production SKIPPED PREFLIGHT for $target: $skip_reason" >> ~/deploys.log
  else
    echo "Commit $target hasn't passed the pretend-carrier check on the test copy, so it can't go live yet."
    echo "On the test copy: cd /opt/switch-test && ./scripts/deploy.sh   (deploys main, then runs the check)"
    echo "   or, if it is already on $target:   ./scripts/preflight.sh"
    echo "Emergency only: ./scripts/deploy.sh --live $target --skip-preflight \"why\""
    exit 1
  fi
fi

mkdir -p ~/backups
stamp=$(date -u +%Y%m%d-%H%M)
backup=~/backups/${APP_ENV}-predeploy-${stamp}.sql.gz
if docker compose ps --status running db 2>/dev/null | grep -q db; then
  docker compose exec -T db pg_dump -U switch switch | gzip > "$backup"
  backup_bytes=$(gzip -cd "$backup" | wc -c) || { echo "Invalid database backup."; exit 1; }
  [[ $backup_bytes -gt 0 ]] || { echo "Empty database backup."; exit 1; }
  echo "Database backed up to $backup"
else
  if [[ $APP_ENV == production ]]; then
    echo "Production database is down; refusing to deploy without a fresh backup."; exit 1
  fi
  backup="(none: database wasn't running)"
fi

# Recreating the containers throws away their logs, so after an incident we couldn't see what happened
# before the deploy (Dec 2026, Febo). Keep the last 3 days of every service's log, compressed, for 30 days.
mkdir -p ~/logs
# Older containers can log ingest URLs. Drop everything from the credential onward before archiving.
if docker compose logs --no-color --timestamps --since 72h 2>/dev/null |
    LC_ALL=C awk '{sub(/[Tt][Oo][Kk][Ee][Nn]=.*/, "[credential redacted]"); print; fflush()}' | gzip > ~/logs/${APP_ENV}-predeploy-${stamp}.log.gz; then
  echo "Logs saved to ~/logs/${APP_ENV}-predeploy-${stamp}.log.gz"
fi
find ~/logs -name '*.log.gz' -mtime +30 -delete 2>/dev/null || true

git -c advice.detachedHead=false checkout -q "$target"
docker compose up -d --build --remove-orphans

echo -n "Waiting for database, migrations and services"
deadline=$((SECONDS + 120))
for i in $(seq 1 60); do
  remaining=$((deadline - SECONDS))
  (( remaining > 0 )) || break
  probe_timeout=$remaining
  (( probe_timeout <= 5 )) || probe_timeout=5
  # A fresh heartbeat can belong to the previous container. Require the replacement
  # services to be running as well before accepting the HTTP health response.
  running=$(docker compose ps --status running --services) || running=""
  missing=""
  for service in worker smpp router bindstatus alerts assistant statements; do
    if ! grep -Fxq "$service" <<< "$running"; then missing="$missing $service"; fi
  done
  if [[ -z $missing ]]; then
    response=$(curl -sS -w '\n%{http_code}' --max-time "$probe_timeout" --connect-timeout "$probe_timeout" \
      -H "Host: ${HOST:-localhost}" -H "X-Forwarded-Proto: https" "http://127.0.0.1:${WEB_PORT}/health/deploy/") || response=000
    code=${response##*$'\n'}
    if [[ $code == 200 ]]; then
      echo
      body=${response%$'\n'*}
      if grep -Eq '"warnings"[[:space:]]*:[[:space:]]*\[[[:space:]]*"' <<< "$body"; then echo "Warning: $body"; fi
      ok=1; break
    fi
  fi
  echo -n "."
  remaining=$((deadline - SECONDS))
  (( remaining >= 2 )) || break
  sleep 2
done
echo "$(date -u +%FT%TZ) $APP_ENV $before -> $target $([[ -n "${ok:-}" ]] && echo ok || echo NOT-ANSWERING) backup=$backup" >> ~/deploys.log

if [[ -z "${ok:-}" ]]; then
  [[ -z $missing ]] || echo "Services not running:$missing"
  echo "Health checks did not pass within 2 minutes. Check: docker compose logs --tail 50 web"
  if [[ $live == 1 ]]; then echo "To undo: ./scripts/deploy.sh --live --rollback $before"
  else echo "To undo: ./scripts/deploy.sh --rollback $before"; fi
  exit 1
fi
echo "Done. The $APP_ENV copy is now on commit $target (was $before)."
if [[ $APP_ENV != production ]]; then
  if [[ $run_preflight == 1 && $rollback == 0 ]]; then
    if ./scripts/preflight.sh; then
      echo "Put exactly this on live with:  ./scripts/deploy.sh --live $target"
    else
      echo "The pretend-carrier check failed, so live will refuse $target. Fix it, or rerun ./scripts/preflight.sh."
    fi
  else
    echo "Pretend-carrier check not run. Before live: ./scripts/preflight.sh"
  fi
fi
if [[ $live == 1 ]]; then echo "To undo: ./scripts/deploy.sh --live --rollback $before"
else echo "To undo: ./scripts/deploy.sh --rollback $before"; fi
