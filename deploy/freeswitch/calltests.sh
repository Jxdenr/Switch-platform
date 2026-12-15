#!/bin/sh
# Test calls for the portal's "Place test call" button (routetests/service.py).
#
# The web app leaves one small job file per call in the shared folder; this places the call from the
# switch, straight to the client's termination IP (no routing, no failover), and writes back how it
# went. The full call record (SIP code, Q.850 cause, timings) reaches the app the usual way, through
# mod_json_cdr, and the app files it with the test instead of in Call records.
#
#   jobs/<id>.job     written by the web app: uuid=, number=, caller=, target=, ring=, hold= lines
#   state/<id>.json   written here: {"state": "dialling" | "done", "result": "+OK ..." / "-ERR CAUSE", ...}
#
# Every value is checked again here before it goes near the switch, so a bad job can't add anything to
# the command. At most 3 test calls run at once.
set -u
DIR=${CALLTEST_DIR:-/calltests}
MAX=3
mkdir -p "$DIR/jobs" "$DIR/state" "$DIR/running"

val() { sed -n "s/^$1=//p" "$2" | head -n 1; }
ok() { printf '%s' "$2" | grep -Eq "^($1)\$"; }

place() {
  id=$1; f="$DIR/running/$id.job"
  uuid=$(val uuid "$f"); number=$(val number "$f"); caller=$(val caller "$f"); target=$(val target "$f")
  ring=$(val ring "$f"); hold=$(val hold "$f")
  st="$DIR/state/$id.json"; now=$(date +%s)
  if ! ok '[0-9a-f-]{36}' "$uuid" || ! ok '[0-9]{6,20}' "$number" || ! ok '[0-9]{0,20}' "$caller" \
     || ! ok '[A-Za-z0-9][A-Za-z0-9.-]{0,252}(:[0-9]{1,5})?|\[[0-9A-Fa-f:.]+\](:[0-9]{1,5})?' "$target" \
     || ! ok '[0-9]{1,3}' "$ring" || ! ok '[0-9]{1,3}' "$hold"; then
    printf '{"state": "done", "started": %s, "ended": %s, "result": "-ERR INVALID_JOB"}' "$now" "$now" > "$st.tmp"
    mv "$st.tmp" "$st"; rm -f "$f"; return
  fi
  [ "$ring" -gt 60 ] && ring=60
  [ "$hold" -gt 60 ] && hold=60
  printf '{"state": "dialling", "started": %s}' "$now" > "$st.tmp" && mv "$st.tmp" "$st"
  vars="origination_uuid=$uuid,origination_caller_id_number=${caller:-0},originate_timeout=$ring,switch_route_test=true"
  # Blocks until they answer or the call fails. Once answered we stay on the line for $hold seconds,
  # then hang up. (sleep is in mod_dptools, which is always loaded; silence_stream needs a module we don't load.)
  result=$(fs_cli -t 150000 -x "originate {$vars}sofia/external/$number@$target &sleep(${hold}000)" 2>&1 \
           | tr -d '\r' | grep -E '^[+-](OK|ERR)' | head -n 1)
  [ -n "$result" ] || result="-ERR NO_RESULT"
  result=$(printf '%s' "$result" | tr -d '"\\' | cut -c1-200)
  printf '{"state": "done", "started": %s, "ended": %s, "result": "%s"}' "$now" "$(date +%s)" "$result" > "$st.tmp"
  mv "$st.tmp" "$st"; rm -f "$f"
}

# Jobs left half-done by a restart are dropped: the app reports them as not picked up.
rm -f "$DIR/running/"*.job
echo "Test calls: watching $DIR/jobs"
while true; do
  # Results older than a day aren't needed: the app has copied them by then.
  find "$DIR/state" -name '*.json' -mmin +1440 -delete 2>/dev/null
  for f in "$DIR/jobs/"*.job; do
    [ -e "$f" ] || break
    [ "$(ls "$DIR/running" | wc -l)" -lt "$MAX" ] || break
    id=$(basename "$f" .job)
    if ! ok '[0-9a-f]{32}' "$id"; then rm -f "$f"; continue; fi
    mv "$f" "$DIR/running/$id.job" 2>/dev/null || continue
    place "$id" &
  done
  sleep 1
done
