#!/usr/bin/env bash
# Make two real calls through this copy's voice switch and check what came out (test and local
# copies only; the live copy refuses). Run it from the copy's folder, e.g. /opt/switch-test.
#
#   1. A call to 442079460990: the pretend carrier sends it, the switch asks the app, bridges it
#      to the pretend client, which answers and talks for 3 seconds. Must be answered, routed to
#      the pretend client and billed.
#   2. A call to 442079460991: not allocated to anyone, so it must be refused with SIP 404.
#   3. A call to 442079469999: not one of our numbers. The pretend carrier sends us full streams and its
#      send-back code is 503, so it must get 503 (and the refusal is kept in Call records).
#   3b. A call to 33699980000 (France, not ours): carried on to Clients that take calls to any number.
#      The cheapest one is dead, so the switch must fail over to the pretend client, which answers.
#   3c. A call to 68615567666082 (Kiribati, too long): a Supplier's test call to an invalid number. It is
#      answered and hears the invalid-number message, billed to the pretend carrier, tagged Invalid.
#   4. Two calls to 442079460992, which has a phone menu (IVR). The caller presses 1 (passed to the
#      pretend client, who is paid only for their part) and then 9 (leaves a voicemail).
#
# Both show up in Call records in the "Voice switch test" portal. Nothing leaves the server.
set -euo pipefail
cd "$(dirname "$0")/.."

fs() { docker compose exec -T freeswitch fs_cli -x "$1" | tr -d '\r'; }

echo -n "Waiting for the voice switch"
for i in $(seq 1 60); do
  st=$(fs "sofia status" 2>/dev/null || true)
  if grep -qE "external.*RUNNING" <<<"$st" && grep -qE "testclient.*RUNNING" <<<"$st"; then echo " ready"; ok=1; break; fi
  echo -n "."; sleep 2
done
if [[ -z "${ok:-}" ]]; then
  echo; echo "The voice switch isn't up (or its pretend client is off). What it says:"
  docker compose ps freeswitch || true
  docker compose exec -T freeswitch fs_cli -x "sofia status" || true
  docker compose exec -T freeswitch sh -c 'grep -E "\[(ERR|CRIT|WARNING)\]" /var/log/freeswitch/freeswitch.log | tail -40' || true
  exit 1
fi

sip_ip=$(fs "global_getvar sip_ip"); sip_port=$(fs "global_getvar sip_port"); client_port=$(fs "global_getvar test_client_port")
docker compose exec -T web python manage.py voice_test_setup --client-port "$client_port"
since=$(date -u +%Y-%m-%dT%H:%M:%SZ)

echo "Call 1: pretend carrier -> switch ($sip_ip:$sip_port) -> pretend client (127.0.0.1:$client_port)"
# process_cdr=false: this is the pretend carrier's own leg; only the switch's leg is a real record.
fs "originate {origination_caller_id_number=447700900123,process_cdr=false,originate_timeout=15}sofia/testclient/442079460990@$sip_ip:$sip_port &sleep(10000)"
echo "Call 2: a number nobody has (expect it to be refused)"
fs "originate {origination_caller_id_number=447700900123,process_cdr=false,originate_timeout=15}sofia/testclient/442079460991@$sip_ip:$sip_port &sleep(1000)" || true

echo "Call 3: a number that isn't ours (expect the pretend carrier's send-back code, 503)"
fs "originate {origination_caller_id_number=447700900123,process_cdr=false,originate_timeout=15}sofia/testclient/442079469999@$sip_ip:$sip_port &sleep(1000)" || true
echo "Call 3b: a number in France that isn't ours, carried on: dead Client first, then the pretend client"
fs "originate {origination_caller_id_number=447700900123,process_cdr=false,originate_timeout=40}sofia/testclient/33699980000@$sip_ip:$sip_port &sleep(10000)" || true
echo "Call 3c: an invalid number (Kiribati, too long): answered with the message, billed, tagged Invalid"
fs "originate {origination_caller_id_number=447700900123,process_cdr=false,originate_timeout=30}sofia/testclient/68615567666082@$sip_ip:$sip_port &sleep(4000)" || true
echo "Call 4: phone menu, caller presses 1 (expect the pretend client)"
fs "originate {origination_caller_id_number=447700900123,process_cdr=false,originate_timeout=15}sofia/testclient/442079460992@$sip_ip:$sip_port press_1 XML testclient"
echo "Call 5: phone menu, caller presses 9 (expect a voicemail)"
fs "originate {origination_caller_id_number=447700900124,process_cdr=false,originate_timeout=15}sofia/testclient/442079460992@$sip_ip:$sip_port press_9 XML testclient"
sleep 16  # both menu calls run on their own for about 15 seconds

echo -n "Waiting for the call records"
for i in $(seq 1 20); do
  if docker compose exec -T web python manage.py voice_test_setup --check "$since" > /tmp/voice-test-result 2>&1; then
    echo; cat /tmp/voice-test-result
    if [[ "${GITHUB_ACTIONS:-}" == true ]]; then
      [[ "$sip_ip" == 127.0.0.1 ]] || exit 1
      # Use the existing synthetic routes, with two deterministic rejecting Clients.
      trap 'docker compose exec -T web python manage.py voice_test_setup --client-port "$client_port"' EXIT
      docker compose exec -T web python manage.py voice_test_setup --client-port 5998
      failed=0
      python3 scripts/voice-status.py "$sip_port" || failed=1
      docker compose exec -T web python manage.py shell < scripts/voice-status-cdr.py
      exit "$failed"
    fi
    exit 0
  fi
  echo -n "."; sleep 2
done
echo; cat /tmp/voice-test-result
echo "Switch log (last 60 lines):"; docker compose logs --no-color --tail 60 freeswitch
exit 1
