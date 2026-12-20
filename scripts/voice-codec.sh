#!/usr/bin/env bash
# Run only inside the existing CI voice job after the synthetic routes have been checked.
set -euo pipefail
[[ "${GITHUB_ACTIONS:-}" == true && "$1" == 127.0.0.1 ]]
fs() { docker compose exec -T freeswitch fs_cli -x "$1" | tr -d '\r'; }
fs "show codecs" | grep -iE '729|bcg'
fs "module_exists mod_bcg729" | grep -q true
fs "fsctl loglevel debug" >/dev/null
trap 'fs "fsctl loglevel notice" >/dev/null' EXIT
id=$(fs create_uuid)
[[ "$id" =~ ^[0-9a-f-]{36}$ ]]
result=$(fs "originate {origination_uuid=$id,absolute_codec_string=G729,origination_caller_id_number=447700900125,process_cdr=false,originate_timeout=15}sofia/testclient/442079460990@$1:$2 &playback(tone_stream://%(2500,0,440))")
[[ "$result" == "+OK $id"* ]] || { echo "G729 originate failed: $result"
  sleep 2
  docker compose exec -T freeswitch sh -c 'tail -1000 /var/log/freeswitch/freeswitch.log | grep -Ei "Audio Codec|Set Codec|INCOMPATIBLE|[Gg]729|No [Cc]odec|[Cc]odec [Mm]ismatch" | tail -40'
  exit 1 }
sleep 1
# Both synthetic endpoints are local. Require negotiated codecs on this call, not just an SDP offer.
fs "show channels as json" | python3 -c '
import json, sys
rows = json.load(sys.stdin)["rows"]
caller = next(row for row in rows if row["uuid"] == sys.argv[1])
assert caller["read_codec"] == caller["write_codec"] == "G729", caller.get("read_codec")
clients = [row for row in rows if row["name"].startswith("sofia/testclient/") and row["direction"] == "inbound"]
assert len(clients) == 1, len(clients)
assert clients[0]["read_codec"] == clients[0]["write_codec"] == "PCMA"
print("Answered G729 Supplier to PCMA Client")
' "$id"
sleep 3
