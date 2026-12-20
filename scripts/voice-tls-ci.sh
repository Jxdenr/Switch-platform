#!/usr/bin/env bash
# Disposable GitHub voice job only. Never copy CA keys or peer keys into the switch.
set -euo pipefail
[[ "${GITHUB_ACTIONS:-}" == true ]]
umask 077
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cp scripts/voice-tls-profile.xml "$work/profile.xml"
(
  cd "$work"
  exec 3>&1 >&2
  for ca in trusted unknown; do
    openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj "/CN=CI $ca" \
      -addext basicConstraints=critical,CA:TRUE -keyout "$ca.key" -out "$ca.crt" 2>/dev/null
  done
  printf '%s\n' 'subjectAltName=IP:127.0.0.1,DNS:localhost' 'extendedKeyUsage=serverAuth,clientAuth' > extensions
  for name in agent good bad; do
    ca=trusted
    if [[ $name == bad ]]; then ca=unknown; fi
    openssl req -newkey rsa:2048 -nodes -subj /CN=127.0.0.1 -keyout "$name.key" -out "$name.csr" 2>/dev/null
    openssl x509 -req -in "$name.csr" -CA "$ca.crt" -CAkey "$ca.key" -CAcreateserial \
      -days 1 -extfile extensions -out "$name.crt"
  done
  cat agent.crt agent.key > agent.pem
  cp trusted.crt cafile.pem
  tar cf - agent.pem cafile.pem profile.xml >&3
) | docker compose exec -T -u root freeswitch sh -ec '
  mkdir -m 700 /tmp/ci-sofia
  tar xf - -C /tmp/ci-sofia
  chown -R freeswitch:freeswitch /tmp/ci-sofia
  file=/etc/switch-fs/test-client.xml
  grep -q "profile name=.*testclient" "$file"
  sed -i "/<[/]include>/d" "$file"
  cat /tmp/ci-sofia/profile.xml >> "$file"
  echo "</include>" >> "$file"
'
docker compose exec -T freeswitch fs_cli -x reloadxml
docker compose exec -T freeswitch fs_cli -x 'sofia profile citls start'
docker compose exec -T freeswitch fs_cli -x 'sofia loglevel tport 9'
python3 scripts/voice-tls-peer.py "$work"
