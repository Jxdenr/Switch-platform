#!/usr/bin/env bash
# Run only inside the existing CI voice job after the synthetic routes have been checked.
set -euo pipefail
[[ "${GITHUB_ACTIONS:-}" == true && "$1" == 127.0.0.1 ]]
fs() { docker compose exec -T freeswitch fs_cli -x "$1" | tr -d '\r'; }
fs "show codecs" | grep -iE '729|bcg'
fs "module_exists mod_bcg729" | grep -q true
host=$1
port=$2
check_call() {
local id result
id=$(fs create_uuid)
[[ "$id" =~ ^[0-9a-f-]{36}$ ]]
result=$(fs "originate {origination_uuid=$id,absolute_codec_string=$1,origination_caller_id_number=447700900125,process_cdr=false,originate_timeout=15}sofia/testclient/442079460990@$host:$port &playback(tone_stream://%(2500,0,440))")
[[ "$result" == "+OK $id"* ]] || { echo "$1 originate failed: $result"
  exit 1
}
sleep 1
# Both synthetic endpoints are local. Require negotiated codecs on this call, not just an SDP offer.
fs "show channels as json" | python3 -c '
import json, sys
rows = json.load(sys.stdin)["rows"]
caller = next(row for row in rows if row["uuid"] == sys.argv[1])
assert caller["read_codec"] == caller["write_codec"] == sys.argv[2], caller.get("read_codec")
clients = [row for row in rows if row["name"].startswith("sofia/testclient/") and row["direction"] == "inbound"]
assert len(clients) == 1, len(clients)
assert clients[0]["read_codec"] == clients[0]["write_codec"] == sys.argv[3]
print("Answered", sys.argv[2], "Supplier to", sys.argv[3], "Client")
' "$id" "$1" "$2"
sleep 3
}
check_call G729 PCMA

# Only the disposable CI Client now accepts both codecs in Supplier preference order.
docker compose exec -T freeswitch sed -i '/inbound-codec-prefs/s/value="PCMA"/value="PCMA,G729"/' /etc/switch-fs/test-client.xml
fs "sofia profile testclient restart reloadxml"
sleep 5
for i in $(seq 1 30); do
  if fs "sofia status" | grep -qE "testclient.*RUNNING"; then break; fi
  sleep 1
done
check_call PCMA PCMA
# This case would transcode to PCMA if our default list came first.
check_call G729 G729
