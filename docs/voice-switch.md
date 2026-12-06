# The voice switch

The switch takes phone calls to our numbers from suppliers (carriers) and passes each one to the
client the number is allocated to, then records and bills the call. It is FreeSWITCH, running as
the `freeswitch` service in `docker-compose.yml`, built from `deploy/freeswitch/`.

## What happens on a call

1. A supplier sends a call (a SIP INVITE) to our server's IP on port **5060** (UDP or TCP).
2. FreeSWITCH asks the portal what to do with it (`POST /api/voice/dialplan/`). The portal runs the
   same rules as always (`voice/routing.py`):
   * Is the number dialled one of ours? (Or the caller's number, for an origination IP set to
     "Caller's number (A-number)".) Partial matches only where the billing group allows them.
   * If the supplier has Origination IPs, did the call come from one of them?
   * Is the number or billing group blocked, or SMS-only?
   * Is it allocated to a client for calls, and does the client have a termination IP?
   * Optional limits on the billing group: overlapping calls and max concurrent calls.
3. The portal answers either **send it on** (to the client's termination IPs, in their order: if
   the first fails, the second is tried) or **refuse it with a real SIP code**:

   | SIP code | Why |
   | --- | --- |
   | 404 Not Found | Not one of our numbers, or not allocated to a client for calls |
   | 403 Forbidden | From an IP that isn't one of the supplier's origination IPs; number or range blocked; SMS-only range |
   | 480 Temporarily Unavailable | The client has no usable termination IP |
   | 486 Busy Here | "Restrict overlapping calls" and the number is already on a call |
   | 503 Service Unavailable | The range is at its "Max concurrent calls"; or the portal didn't answer in 4 seconds |

4. When the call ends, FreeSWITCH posts its record (CDR) to `/ingest/freeswitch/`. The portal bills
   it with the billing group's increments and rates and shows it in Call records and Voice stats,
   with the SIP code and hang-up cause. Refused calls to our numbers are recorded too (billed 0).
   Calls to numbers nobody has are not recorded.

If the portal can't take a record (restarting, deploying), FreeSWITCH keeps it on disk (`voicecdrs`
volume) and sends it again every 2 minutes. A record that arrives twice is only counted once.

The audio (RTP) goes through our server, on UDP ports **16384 to 32767**. Codecs offered, in
order: G.711 A-law (PCMA), G.711 µ-law (PCMU), G.722. DTMF as RFC 2833. Carriers send by IP: there
are no SIP registrations or passwords.

## Live and test copies

| | Live | Test copy (same server) |
| --- | --- | --- |
| SIP | public IP, port 5060 | 127.0.0.1 only, port 5062 |
| Audio | 16384-32767 | 40000-40999, 127.0.0.1 only |
| Control (fs_cli) | 127.0.0.1:8021 | 127.0.0.1:8022 |
| Sends calls to | the client's termination IPs | only this machine and private addresses |
| Pretend client | off | on, 127.0.0.1:5092 |

Nothing needs adding to either `.env`: the copy's `APP_ENV` picks these. Any of them can be
changed with the `VOICE_*` lines in `.env.example`.

## Testing

* `python manage.py test tests.test_voice_switch`: the call setup answers.
* `./scripts/voice-test-call.sh` (test or local copy, from its folder): two real SIP calls through
  the switch. A pretend carrier calls 442079460990, the switch sends it to a pretend client that
  answers for 3 seconds; then 442079460991, which must be refused with 404. It checks both call
  records, the routing and the billing. They appear in the "Voice switch test" portal.
* GitHub runs the same script on every pull request ("Voice switch makes a real test call").

## Going live with a real carrier

The first real call needs, from the carrier (supplier) side:

1. Their **signalling IPs** (where their calls come from). Add them as the supplier's Origination IPs.
2. A few of their **numbers** (DIDs) pointed at us, uploaded into a voice or SMS & voice billing group
   and allocated to a client.
3. That they send calls to **15.235.120.18, port 5060, UDP**, numbers in international format
   (e.g. 447700900123), codecs G.711 A-law or µ-law.

From the client side: their **termination IP** (and port, if it isn't 5060), and that they accept
calls from 15.235.120.18.

On our server, the firewall must let in SIP 5060 and audio 16384-32767 (UDP). Best: only from the
carriers' and clients' IPs.

## Handy commands (on the server, in the copy's folder)

```bash
docker compose exec freeswitch fs_cli -x "sofia status"          # is SIP listening (RUNNING)?
docker compose exec freeswitch fs_cli -x "show calls count"      # calls up right now
docker compose exec freeswitch fs_cli -x "sofia global siptrace on"   # print SIP messages to the log
docker compose logs --tail=100 freeswitch                        # refused calls say why
```
