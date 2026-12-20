# The voice switch: FreeSWITCH from Alpine's own package (1.10.12), with our small config.
# It takes calls from suppliers over SIP, asks the web app where each one goes
# (/api/voice/dialplan/), passes it to the client, and posts the call record (CDR) back when it
# ends (/ingest/freeswitch/). See docs/voice-switch.md.
FROM alpine:3.24 AS codec
WORKDIR /build
RUN apk add --no-cache build-base cmake curl freeswitch-dev pkgconf git
RUN curl -fsSL --retry 3 https://codeload.github.com/xadhoom/mod_bcg729/tar.gz/refs/heads/master -o mod.tar.gz \
 && curl -fsSL --retry 3 https://codeload.github.com/BelledonneCommunications/bcg729/tar.gz/refs/tags/1.1.1 -o lib.tar.gz \
 && echo "408f9af0b219d400eb491c1b54e139ce582dd3e7a2eb0403c659cd2089fa43f5  mod.tar.gz" | sha256sum -c - \
 && echo "68599a850535d1b182932b3f86558ac8a76d4b899a548183b062956c5fdc916d  lib.tar.gz" | sha256sum -c - \
 && gzip -dc mod.tar.gz | git get-tar-commit-id \
 && tar xzf mod.tar.gz && tar xzf lib.tar.gz \
 && cmake -S bcg729-1.1.1 -B out -DCMAKE_POLICY_VERSION_MINIMUM=3.5 -DENABLE_SHARED=NO -DENABLE_STATIC=YES -DCMAKE_BUILD_TYPE=Release -DCMAKE_POSITION_INDEPENDENT_CODE=YES \
 && cmake --build out -j2 \
 && cc -O2 -fPIC -shared -Ibcg729-1.1.1/include -I/usr/include/freeswitch $(pkg-config --cflags freeswitch) \
      -o mod_bcg729.so mod_bcg729-master/mod_bcg729.c out/src/libbcg729.a -lm

FROM alpine:3.24
RUN apk add --no-cache freeswitch tini iproute2 curl \
 && mkdir -p /var/lib/freeswitch/db /var/log/freeswitch/json_cdr /run/freeswitch \
 && chown -R freeswitch:freeswitch /var/lib/freeswitch /var/log/freeswitch /run/freeswitch
COPY --from=codec /build/mod_bcg729.so /usr/lib/freeswitch/mod/
COPY conf/ /etc/switch-fs/
COPY entrypoint.sh /usr/local/bin/switch-fs
COPY calltests.sh /usr/local/bin/switch-calltests
RUN chmod +x /usr/local/bin/switch-fs /usr/local/bin/switch-calltests && chown -R freeswitch:freeswitch /etc/switch-fs
ENTRYPOINT ["/sbin/tini", "--", "/usr/local/bin/switch-fs"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD fs_cli -x "sofia status" | grep -qE "external.*RUNNING" || exit 1
