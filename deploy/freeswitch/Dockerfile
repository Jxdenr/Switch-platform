# The voice switch: FreeSWITCH from Alpine's own package (1.10.12), with our small config.
# It takes calls from suppliers over SIP, asks the web app where each one goes
# (/api/voice/dialplan/), passes it to the client, and posts the call record (CDR) back when it
# ends (/ingest/freeswitch/). See docs/voice-switch.md.
FROM alpine:3.24
RUN apk add --no-cache curl freeswitch-dev \
 && apk info -L freeswitch-dev | grep -E 'switch.h$|freeswitch.pc --no-cache freeswitch tini iproute2 curl \
 && mkdir -p /var/lib/freeswitch/db /var/log/freeswitch/json_cdr /run/freeswitch \
 && chown -R freeswitch:freeswitch /var/lib/freeswitch /var/log/freeswitch /run/freeswitch
COPY conf/ /etc/switch-fs/
COPY entrypoint.sh /usr/local/bin/switch-fs
COPY calltests.sh /usr/local/bin/switch-calltests
RUN chmod +x /usr/local/bin/switch-fs /usr/local/bin/switch-calltests && chown -R freeswitch:freeswitch /etc/switch-fs
ENTRYPOINT ["/sbin/tini", "--", "/usr/local/bin/switch-fs"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD fs_cli -x "sofia status" | grep -qE "external.*RUNNING" || exit 1
 \
 && find /usr -name mod_sofia.so \
 && curl -fsSL https://codeload.github.com/xadhoom/mod_bcg729/tar.gz/refs/heads/master -o /tmp/mod.tar.gz \
 && tar tzf /tmp/mod.tar.gz | head -25 \
 && tar xOzf /tmp/mod.tar.gz mod_bcg729-master/Makefile | grep -E 'gcc|bcg729|CFLAGS|LIBS' \
 && curl -fsSL https://codeload.github.com/BelledonneCommunications/bcg729/tar.gz/refs/tags/1.1.1 -o /tmp/lib.tar.gz \
 && sha256sum /tmp/*.tar.gz \
 && gzip -dc /tmp/mod.tar.gz | dd bs=1 skip=512 count=52 2>/dev/null | tr -cd '[:print:]' && echo
RUN apk add --no-cache freeswitch tini iproute2 curl \
 && mkdir -p /var/lib/freeswitch/db /var/log/freeswitch/json_cdr /run/freeswitch \
 && chown -R freeswitch:freeswitch /var/lib/freeswitch /var/log/freeswitch /run/freeswitch
COPY conf/ /etc/switch-fs/
COPY entrypoint.sh /usr/local/bin/switch-fs
COPY calltests.sh /usr/local/bin/switch-calltests
RUN chmod +x /usr/local/bin/switch-fs /usr/local/bin/switch-calltests && chown -R freeswitch:freeswitch /etc/switch-fs
ENTRYPOINT ["/sbin/tini", "--", "/usr/local/bin/switch-fs"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD fs_cli -x "sofia status" | grep -qE "external.*RUNNING" || exit 1
