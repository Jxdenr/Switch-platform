#!/usr/bin/env bash
# Run the pretend-carrier check (manage.py preflight) on the TEST copy, for the commit it is on now.
# Run it from the test copy's folder (/opt/switch-test). scripts/deploy.sh runs it after every test deploy.
#
# On a pass it writes the commit to ~/preflight-passed.log. Live only takes a commit listed there
# (scripts/deploy.sh --live checks), so every way of connecting was proven on this exact code first.
# Never on live: the check makes its own pretend portal and carriers.
set -euo pipefail
cd "$(dirname "$0")/.."

envval() { grep -E "^$1=" .env | tail -1 | cut -d= -f2- || true; }
APP_ENV=$(envval APP_ENV); APP_ENV=${APP_ENV:-production}
if [[ $APP_ENV == production ]]; then
  echo "This folder is the LIVE copy. Run the check on the test copy (/opt/switch-test)."; exit 1
fi

commit=$(git rev-parse HEAD)
mkdir -p ~/logs
log=~/logs/preflight-${commit:0:7}-$(date -u +%Y%m%d-%H%M).log
echo "Running the pretend-carrier check on the $APP_ENV copy, commit ${commit:0:7} (up to ~10 minutes)..."
if docker compose exec -T web python manage.py preflight "$@" 2>&1 | tee "$log"; then
  checks=$(grep -oE 'passed: [0-9]+ checks' "$log" | tail -1 || true)
  echo "$(date -u +%FT%TZ) $commit passed $APP_ENV ${checks#passed: }" >> ~/preflight-passed.log
  echo "Passed. Live may now take this commit:  ./scripts/deploy.sh --live ${commit:0:7}"
else
  echo "$(date -u +%FT%TZ) $commit FAILED $APP_ENV" >> ~/preflight-failed.log
  echo "FAILED. Live will refuse commit ${commit:0:7}. Full output: $log"
  exit 1
fi
