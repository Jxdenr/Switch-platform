#!/usr/bin/env bash
# Nightly database backups. Runs inside the "backup" service (docker-compose.yml), never by hand.
#
# Every night at BACKUP_HOUR (server time zone, UTC unless TZ is set):
#   1. saves the whole database to $BACKUP_DIR/<copy>-nightly-<date>.sql.gz (the host's ~/backups),
#   2. checks the file is complete,
#   3. copies it off the server if BACKUP_REMOTE is set (any rclone remote: OVH Object Storage, S3,
#      Backblaze, SFTP...), see docs/backups.md,
#   4. deletes nightly backups older than BACKUP_KEEP_DAYS here and BACKUP_REMOTE_KEEP_DAYS off-server,
#   5. on Sundays, loads the backup into a scratch database to prove it really restores.
# It reports to the master admin page as the "Nightly backups" service. A failed or missed backup
# shows there and is emailed to the platform admin by the alert checker.
set -uo pipefail

APP_ENV=${APP_ENV:-production}
BACKUP_DIR=${BACKUP_DIR:-/backups}
BACKUP_HOUR=${BACKUP_HOUR:-3}
KEEP=${BACKUP_KEEP_DAYS:-14}
REMOTE=${BACKUP_REMOTE:-}
REMOTE_KEEP=${BACKUP_REMOTE_KEEP_DAYS:-60}
PREFIX="${APP_ENV}-nightly-"

sql() { psql -X -q -v ON_ERROR_STOP=1 -At "$@"; }
q() { printf "%s" "$1" | sed "s/'/''/g"; }

report_ok() {  # the master admin page shows the note next to "Nightly backups"
  sql -c "INSERT INTO core_servicebeat (name, last_beat, started_at, note) VALUES ('backups', now(), now(), '$(q "$1")')
          ON CONFLICT (name) DO UPDATE SET last_beat = now(), note = EXCLUDED.note" || true
}
report_error() {  # shows under Errors on the master admin page
  echo "BACKUP FAILED: $1" >&2
  sql -c "INSERT INTO core_systemevent (at, level, source, message, detail) VALUES
          (now(), 'error', 'backups', '$(q "Nightly backup failed: $1")', '')" || true
}

restore_check() {
  local file=$1 scratch=switch_restore_check
  sql -d postgres -c "DROP DATABASE IF EXISTS $scratch" -c "CREATE DATABASE $scratch" || return 1
  if ! gunzip -c "$file" | psql -X -q -v ON_ERROR_STOP=1 -d "$scratch" >/dev/null 2>/tmp/restore.err; then
    sql -d postgres -c "DROP DATABASE IF EXISTS $scratch"
    return 1
  fi
  local want got
  want=$(sql -c "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'")
  got=$(sql -d "$scratch" -c "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'")
  sql -d postgres -c "DROP DATABASE IF EXISTS $scratch"
  [[ "$got" == "$want" && "$got" -gt 0 ]]
}

run_backup() {
  mkdir -p "$BACKUP_DIR"
  local file="$BACKUP_DIR/${PREFIX}$(date +%Y%m%d-%H%M).sql.gz" note
  if ! pg_dump --no-owner | gzip > "$file.part"; then
    rm -f "$file.part"; report_error "the database could not be saved (pg_dump failed)"; return 1
  fi
  # A complete dump ends with this line; a cut-off one doesn't.
  if ! gunzip -c "$file.part" | tail -n 5 | grep -q "PostgreSQL database dump complete"; then
    rm -f "$file.part"; report_error "the saved file was incomplete"; return 1
  fi
  mv "$file.part" "$file"
  note="Saved $(du -h "$file" | cut -f1) on the server"
  find "$BACKUP_DIR" -maxdepth 1 -name "${PREFIX}*.sql.gz" -mtime +"$KEEP" -delete

  if [[ -n "$REMOTE" ]]; then
    if rclone copy --no-traverse "$file" "$REMOTE" 2>/tmp/rclone.err; then
      note="$note and off-server"
      rclone delete "$REMOTE" --min-age "${REMOTE_KEEP}d" --include "${PREFIX}*.sql.gz" 2>/dev/null || true
    else
      report_error "saved on the server, but copying it off-server failed: $(tail -c 300 /tmp/rclone.err)"
      note="$note, NOT off-server (copy failed)"
    fi
  else
    note="$note only (off-server copy not set up)"
  fi

  if [[ $(date +%u) == 7 || "${RESTORE_TEST:-}" == 1 ]]; then
    if restore_check "$file"; then
      note="$note. Restore test passed $(date +%d\ %b)"
    else
      report_error "the backup did not restore cleanly in the weekly test: $(tail -c 300 /tmp/restore.err 2>/dev/null)"
      return 1
    fi
  fi
  report_ok "$note"
  echo "$(date -u +%FT%TZ) $note: $file"
}

newest_age_hours() {  # hours since the newest nightly backup, or 9999 if there is none
  local f
  f=$(find "$BACKUP_DIR" -maxdepth 1 -name "${PREFIX}*.sql.gz" -printf "%T@\n" 2>/dev/null | sort -n | tail -1)
  [[ -z "$f" ]] && { echo 9999; return; }
  echo $(( ($(date +%s) - ${f%.*}) / 3600 ))
}

# By hand: backup.sh --now [--restore-test]
if [[ "${1:-}" == "--now" ]]; then
  [[ "${2:-}" == "--restore-test" ]] && RESTORE_TEST=1
  run_backup; exit $?
fi

until pg_isready -q; do sleep 5; done
# Just started (new server, redeploy): catch up straight away if the last backup is over a day old.
if (( $(newest_age_hours) >= 24 )); then run_backup; fi
while true; do
  now=$(date +%s)
  next=$(date -d "today ${BACKUP_HOUR}:00" +%s)
  (( next <= now )) && next=$(date -d "tomorrow ${BACKUP_HOUR}:00" +%s)
  sleep $(( next - now ))
  run_backup
done
