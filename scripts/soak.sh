#!/usr/bin/env bash
# Stability (soak) test on a Docker copy of the switch (CI, or the test copy on the server).
#
#   ./scripts/soak.sh                 # short run, ~3.5 min of traffic (what CI runs on every PR)
#   ./scripts/soak.sh --phase 120     # longer run, ~14 min of traffic (on demand on the test copy)
#
# Any extra flags go to `manage.py soak_test` (see docs/stability.md). This script restarts the database of
# THIS compose project when the test asks for it, so never run it from the live copy's folder
# (/opt/switch); soak_test itself also refuses to run on live.
set -euo pipefail
cd "$(dirname "$0")/.."
if [ "$PWD" = "/opt/switch" ]; then
  echo "This is the live copy's folder. Run the soak test from the test copy (/opt/switch-test)." >&2
  exit 1
fi
# pipefail: the result is soak_test's own exit code.
docker compose exec -T -e PYTHONUNBUFFERED=1 web python manage.py soak_test --vendor-host web "$@" 2>&1 | while IFS= read -r line; do
  echo "$line"
  if [ "$line" = "SOAK: restart the voice database now" ]; then
    docker compose stop db
    sleep 2
    docker compose start db
  fi
  if [ "$line" = "SOAK: restart the database now" ]; then
    echo "           (restarting the database container)"
    docker compose restart db >/dev/null 2>&1 || echo "           database restart FAILED"
  fi
done
