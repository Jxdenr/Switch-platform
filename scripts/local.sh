#!/usr/bin/env bash
# Run the switch on your own computer with fake demo data, in one command:
#
#     ./scripts/local.sh            start it (first run sets everything up, ~1 minute)
#     ./scripts/local.sh --reset    wipe the local database and start fresh
#
# Then open http://127.0.0.1:8000 and sign in as demo@example.test / local-demo-pass
# This is the LOCAL copy: it uses its own small database file (db.sqlite3), never the live one,
# and it can't connect to real carriers or send real emails (see docs/environments.md).
set -euo pipefail
cd "$(dirname "$0")/.."

export APP_ENV=local DEBUG=1
unset DATABASE_URL  # always the local file, even if your shell has a live/test one set

if [[ "${1:-}" == "--reset" ]]; then
  rm -f db.sqlite3
  echo "Local database wiped."
fi

if [[ ! -d .venv ]]; then
  echo "First run: installing Python packages into .venv ..."
  python3 -m venv .venv
fi
.venv/bin/pip install -q -r requirements.txt

fresh=0
[[ -f db.sqlite3 ]] || fresh=1
.venv/bin/python manage.py migrate --noinput -v 0
.venv/bin/python manage.py seed_lookups
.venv/bin/python manage.py seed_networks
if [[ $fresh == 1 ]]; then
  echo "Adding demo data (fake suppliers, clients, numbers and SMS) ..."
  .venv/bin/python manage.py demo_data --portal "Demo Telecom"
  .venv/bin/python manage.py demo_wholesale --portal "Demo Telecom"
  .venv/bin/python manage.py create_portal "Demo Telecom" demo@example.test --name Demo \
    --test-password local-demo-pass
fi

echo
echo "  Open http://127.0.0.1:8000  and sign in as  demo@example.test / local-demo-pass"
echo "  Press Ctrl+C to stop."
echo
exec .venv/bin/python manage.py runserver 127.0.0.1:8000
