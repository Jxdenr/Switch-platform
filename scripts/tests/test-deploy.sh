#!/usr/bin/env bash
# Exercise deploy.sh with local fakes only. No Docker daemon or network is used.
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd)
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
mkdir -p "$tmp/project/scripts" "$tmp/bin" "$tmp/home"
cp "$root/scripts/deploy.sh" "$tmp/project/scripts/deploy.sh"
export HOME="$tmp/home" PATH="$tmp/bin:$PATH" CALL_LOG="$tmp/calls"
cat > "$tmp/bin/git" <<'MOCK'
#!/usr/bin/env bash
case "$*" in
  "status --porcelain --untracked-files=no") exit 0 ;;
  "rev-parse --short HEAD") echo abc1234 ;;
  "rev-parse --short "*) echo def5678 ;;
  "rev-parse def5678^{commit}") echo def5678000000000000000000000000000000000 ;;
  "merge-base --is-ancestor def5678 HEAD") [[ $SCENARIO == stale || $SCENARIO == *rollback ]] ;;
  "merge-base --is-ancestor HEAD def5678") [[ $SCENARIO != diverged ]] ;;
  "merge-base --is-ancestor def5678 origin/main"|"fetch -q origin") exit 0 ;;
  "-c advice.detachedHead=false checkout -q "*) echo checkout >> "$CALL_LOG" ;;
  *) echo "Unexpected git call: $*" >&2; exit 2 ;;
esac
MOCK
cat > "$tmp/bin/docker" <<'MOCK'
#!/usr/bin/env bash
case "$*" in
  "compose ps --status running --services")
    printf "%s\n" worker smpp router bindstatus alerts assistant
    [[ $SCENARIO == stopped-service ]] || echo statements
    exit 0 ;;
  "compose ps --status running db") [[ $SCENARIO == db-down ]] || echo db ;;
  "compose exec -T db pg_dump -U switch switch") [[ $SCENARIO == empty-dump ]] || echo '-- synthetic dump' ;;
  "compose logs "*) echo synthetic ;;
  "compose up -d --build --remove-orphans") echo up >> "$CALL_LOG" ;;
  *) echo "Unexpected docker call: $*" >&2; exit 2 ;;
esac
MOCK
cat > "$tmp/bin/curl" <<'MOCK'
#!/usr/bin/env bash
echo probe >> "$CALL_LOG"
[[ "$*" == *"/health/deploy/"* && "$*" == *"--max-time "* && "$*" == *"--connect-timeout "* ]] || exit 2
case "$SCENARIO" in
  unhealthy) printf '{"status":"problem","warnings":[]}\n503' ;;
  redirect) printf '{}\n302' ;;
  timeout) exit 28 ;;
  queue-stuck) printf '{"status":"ok","warnings":["queue:forward"]}\n200' ;;
  *) printf '{"status":"ok","warnings":[]}\n200' ;;
esac
MOCK
printf '#!/usr/bin/env bash\nexit 0\n' > "$tmp/bin/sleep"
chmod +x "$tmp/bin/"*
printf 'APP_ENV=production\nWEB_PORT=8000\nALLOWED_HOSTS=localhost\n' > "$tmp/project/.env"
run_case() {
  local scenario=$1 expected=$2
  shift 2
  export SCENARIO=$scenario
  : > "$CALL_LOG"
  # The pretend-carrier check passed for def5678 on the test copy, except where a case says otherwise.
  if [[ $scenario == no-preflight* ]]; then : > "$HOME/preflight-passed.log"
  else echo "2026-12-19T07:00:00Z def5678000000000000000000000000000000000 passed staging 98 checks." > "$HOME/preflight-passed.log"; fi
  if bash "$tmp/project/scripts/deploy.sh" "$@" > "$tmp/output" 2>&1; then
    [[ $expected == success ]] || { cat "$tmp/output"; echo "$scenario unexpectedly passed"; exit 1; }
  else
    [[ $expected == failure ]] || { cat "$tmp/output"; echo "$scenario unexpectedly failed"; exit 1; }
  fi
  case "$scenario" in
    db-down|empty-dump|stale|diverged)
      [[ ! -s "$CALL_LOG" ]] || { echo "$scenario reached checkout"; exit 1; } ;;
    no-preflight)
      [[ ! -s "$CALL_LOG" ]] && grep -q "hasn't passed the pretend-carrier check" "$tmp/output" ||
        { cat "$tmp/output"; echo "$scenario not refused by the gate"; exit 1; } ;;
    no-preflight-override)
      grep -q '^up$' "$CALL_LOG" && grep -q 'SKIPPED PREFLIGHT for def5678: carrier down' "$HOME/deploys.log" ||
        { cat "$tmp/output"; exit 1; } ;;
    no-preflight-rollback)
      grep -q '^up$' "$CALL_LOG" || { cat "$tmp/output"; exit 1; } ;;
    stopped-service)
      grep -q '^up$' "$CALL_LOG" && ! grep -q '^probe$' "$CALL_LOG" &&
        grep -q 'Services not running:.*statements' "$tmp/output" || { cat "$tmp/output"; exit 1; } ;;
    unhealthy|redirect|timeout)
      grep -q '^up$' "$CALL_LOG" || { cat "$tmp/output"; exit 1; }
      grep -q -- '--rollback' "$tmp/output" || { cat "$tmp/output"; exit 1; }
      ! grep -q 'To undo: git checkout' "$tmp/output" || exit 1 ;;
    queue-stuck)
      grep -q '^up$' "$CALL_LOG" && grep -q 'Warning:.*queue:forward' "$tmp/output" || { cat "$tmp/output"; exit 1; } ;;
    healthy|rollback)
      grep -q '^up$' "$CALL_LOG" || { cat "$tmp/output"; exit 1; } ;;
  esac
  echo "$scenario: $expected"
}
run_case db-down failure --live def5678
run_case empty-dump failure --live def5678
run_case stale failure --live def5678
run_case diverged failure --live --rollback def5678
run_case unhealthy failure --live def5678
run_case redirect failure --live def5678
run_case timeout failure --live def5678
run_case healthy success --live def5678
run_case rollback success --live --rollback def5678
run_case queue-stuck success --live def5678
run_case stopped-service failure --live def5678
run_case no-preflight failure --live def5678
run_case no-preflight-override success --live def5678 --skip-preflight "carrier down"
run_case no-preflight-rollback success --live --rollback def5678
