#!/bin/sh
# Writes vars.xml from the environment, then runs FreeSWITCH in the foreground.
set -eu

xml_escape() { printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g' -e 's/"/\&quot;/g'; }

: "${INGEST_TOKEN:?INGEST_TOKEN must be set (the same value as the web app .env)}"
SWITCH_WEB=${SWITCH_WEB:-http://127.0.0.1:${WEB_PORT:-8000}}
# Call setup questions go to the voiceapi service (its own app processes, see docker-compose.yml), so a
# busy portal can't slow calls down. Its port defaults to "1" + WEB_PORT (18000 live, 18001 test copy).
SWITCH_VOICE=${SWITCH_VOICE:-http://127.0.0.1:${VOICE_API_PORT:-1${WEB_PORT:-8000}}}
# Live copy: public SIP on 5060. Any other copy (test, local) defaults to 127.0.0.1 and ports of its
# own, so it can share the live server without clashing and no carrier can reach it.
if [ "${APP_ENV:-production}" = "production" ]; then
  d_ip=0.0.0.0; d_port=5060; d_rtp1=16384; d_rtp2=32767; d_esl=8021; d_test=0; d_tport=5090
else
  d_ip=127.0.0.1; d_port=5062; d_rtp1=40000; d_rtp2=40999; d_esl=8022; d_test=1; d_tport=5092
fi
SIP_IP=${VOICE_SIP_IP:-$d_ip}
SIP_PORT=${VOICE_SIP_PORT:-$d_port}
RTP_START=${VOICE_RTP_START:-$d_rtp1}
RTP_END=${VOICE_RTP_END:-$d_rtp2}
ESL_PORT=${VOICE_ESL_PORT:-$d_esl}
ESL_PASSWORD=${VOICE_ESL_PASSWORD:-$(head -c 24 /dev/urandom | base64 | tr -dc 'A-Za-z0-9')}
CODECS=${VOICE_CODECS:-PCMA,PCMU,G729,G722}
MAX_CALLS=${VOICE_MAX_CALLS:-2000}
CALLS_PER_SECOND=${VOICE_CALLS_PER_SECOND:-100}
LOG_LEVEL=${VOICE_LOG_LEVEL:-notice}
TEST_CLIENT=${VOICE_TEST_CLIENT:-$d_test}
TEST_CLIENT_PORT=${VOICE_TEST_CLIENT_PORT:-$d_tport}
if [ "$TEST_CLIENT" = "1" ] && [ "${APP_ENV:-production}" = "production" ]; then
  echo "VOICE_TEST_CLIENT is for test and local copies only; ignoring it on live."; TEST_CLIENT=0
fi

# The address we tell the other side to send SIP and audio to. Default: this server's main IP
# (the source address of its default route), which is the public IP on a VPS like OVH's.
PUBLIC_IP=${VOICE_PUBLIC_IP:-}
if [ -z "$PUBLIC_IP" ]; then
  if [ "$SIP_IP" != "0.0.0.0" ]; then PUBLIC_IP=$SIP_IP
  else PUBLIC_IP=$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<NF;i++) if($i=="src"){print $(i+1); exit}}'); fi
fi
[ -n "$PUBLIC_IP" ] || { echo "Couldn't work out this server's IP. Set VOICE_PUBLIC_IP in .env."; exit 1; }
# Listening on every address: SIP and audio bind to the public IP (FreeSWITCH needs one address).
[ "$SIP_IP" = "0.0.0.0" ] && SIP_IP=$PUBLIC_IP

CONF=/etc/switch-fs
{
  echo '<include>'
  for kv in "switch_web=$SWITCH_WEB" "switch_voice=$SWITCH_VOICE" "ingest_token=$INGEST_TOKEN" "sip_ip=$SIP_IP" "public_ip=$PUBLIC_IP" \
            "sip_port=$SIP_PORT" "rtp_start=$RTP_START" "rtp_end=$RTP_END" "esl_port=$ESL_PORT" \
            "esl_password=$ESL_PASSWORD" "codecs=$CODECS" "max_sessions=$MAX_CALLS" \
            "sessions_per_second=$CALLS_PER_SECOND" "log_level=$LOG_LEVEL" "test_client_port=$TEST_CLIENT_PORT"; do
    echo "  <X-PRE-PROCESS cmd=\"set\" data=\"$(xml_escape "$kv")\"/>"
  done
  echo '</include>'
} > $CONF/vars.xml

# The pretend client used by scripts/voice-test-call.sh: a second SIP profile on 127.0.0.1 that
# answers any call, waits 3 seconds and hangs up. Only on test and local copies.
if [ "$TEST_CLIENT" = "1" ]; then cp $CONF/optional/test-client.xml $CONF/test-client.xml
else echo '<include></include>' > $CONF/test-client.xml; fi

printf '[default]\nhost => 127.0.0.1\nport => %s\npassword => %s\n' "$ESL_PORT" "$ESL_PASSWORD" > /etc/fs_cli.conf
chmod 600 $CONF/vars.xml /etc/fs_cli.conf
chown freeswitch:freeswitch $CONF/vars.xml $CONF/test-client.xml
mkdir -p /var/log/freeswitch/json_cdr && chown -R freeswitch:freeswitch /var/log/freeswitch

# Call records the app couldn't take when the call ended (app restarting, deploy) are written to
# json_cdr/ by FreeSWITCH. Send them again every 2 minutes; the app ignores one it already has.
(
  while true; do
    sleep 120
    # Until Dec 2026 they landed one folder up, where nothing re-sent them, so look there too.
    for f in /var/log/freeswitch/json_cdr/*.json /var/log/freeswitch/*.cdr.json; do
      [ -e "$f" ] || continue
      if curl -q -fs --user "cdr:$INGEST_TOKEN" -o /dev/null --max-time 10 -H "Content-Type: application/json" --data-binary "@$f" \
           "$SWITCH_WEB/ingest/freeswitch/" 2>/dev/null; then
        rm -f "$f"
        echo "Re-sent call record $f"
      else
        echo "CDR retry failed, keeping record for the next attempt" >&2
      fi
    done
  done
) &

echo "Voice switch: SIP on $SIP_IP:$SIP_PORT (tells others $PUBLIC_IP), audio ports $RTP_START-$RTP_END, asks $SWITCH_WEB"
# Print the switch's log, so `docker compose logs freeswitch` shows it (FreeSWITCH writes it as its
# own user, which can't write to Docker's output directly).
touch /var/log/freeswitch/freeswitch.log && chown freeswitch:freeswitch /var/log/freeswitch/freeswitch.log
tail -n 0 -F /var/log/freeswitch/freeswitch.log 2>/dev/null | LC_ALL=C awk '{sub(/[Tt][Oo][Kk][Ee][Nn]=.*/, "[credential redacted]"); print; fflush()}' &

# Phone menu greetings (written by the web app) and voicemails (recorded here) live in a shared folder.
mkdir -p /voicemedia/voicemail /voicemedia/ivr
chown freeswitch:freeswitch /voicemedia/voicemail

# "Place test call" in the portal: places calls the web app leaves in the shared folder.
/usr/local/bin/switch-calltests &

# -nf: stay in the foreground. -nc: no interactive console (use fs_cli instead).
exec freeswitch -nonat -nf -nc -u freeswitch -g freeswitch \
  -conf $CONF -log /var/log/freeswitch -db /var/lib/freeswitch/db -run /run/freeswitch
