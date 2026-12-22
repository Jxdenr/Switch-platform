# The voice switch

The switch takes phone calls to our numbers from suppliers (carriers) and passes each one to the
client the number is allocated to, then records and bills the call. It is FreeSWITCH, running as
the `freeswitch` service in `docker-compose.yml`, built from `deploy/freeswitch/`.

## What happens on a call

1. A supplier sends a call (a SIP INVITE) to our server's IP on port **5060** (UDP or TCP).
2. FreeSWITCH asks the portal what to do with it (`POST /api/voice/dialplan/`, answered by the `voiceapi`
   service: the same app in its own processes on port 1+WEB_PORT, so busy portal pages never slow a call). It runs the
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
order: G.711 A-law (PCMA), G.711 µ-law (PCMU), G.729, G.722. DTMF as RFC 2833. Carriers send by IP: there
are no SIP registrations or passwords.

Override the list with `VOICE_CODECS`. The switch offers the Supplier’s codecs to the Client first,
then the configured list. A shared codec can pass through unchanged, while a G.729-only
Supplier can still reach a PCMA-only Client. The switch decodes and encodes audio when
the codecs differ. The image builds mod_bcg729 from a pinned revision with bcg729 1.1.1.

The [synthetic CI benchmark](https://github.com/Jxdenr/Switch-platform/actions/runs/50569182631)
used 0.211 CPU seconds for 100 seconds of G.729 encoding and decoding. That is roughly
470 simultaneous calls per core for the codec alone on that runner. Real capacity is lower.
The estimate excludes SIP, RTP, G.711 processing, scheduling and other traffic. Measure on
representative hardware before sizing trunks.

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
  It also calls 442079469999 (not ours: the pretend carrier's send-back code is 503, so it must get
  503, kept in Call records) and 442079460992 twice, which has a phone menu: the caller presses 1
  (passed to the pretend client, paid only for their part) and 9 (leaves a voicemail).
* GitHub runs the same script on every pull request ("Voice switch makes a real test call").

## Phone menus (IVRs)

Voice > Phone menus. A menu has a greeting (typed words read by the computer voice, flite, in the web
image; or an uploaded WAV/MP3), and a choice per key 0-9, *, # and "No key pressed": send to the
number's Client, another Client, a SIP address, another menu, a message then hang up, a voicemail, or
hang up. Put it on numbers (billing groups for Voice or Both). How a call flows: voice/ivr.py.

* Audio and voicemails are in the `voicemedia` docker volume, at /voicemedia in both the web and the
  freeswitch containers. Voicemails aren't in the database backup.
* Money in (Supplier) counts the whole call from when the menu answers. Money out (Client) counts from
  when a key passed the call to them (FreeSWITCH's bridge time), so time in the menu is margin.
* A menu call lasts until the caller hangs up (Jaden, 22 Dec 2026), even a looping "Please wait". Only the timer every call has applies: the range's Max duration, else the platform ceiling `VOICE_MAX_CALL_HOURS` for hang-ups that never reach us. A silent line is not ended (no media timeout on IVR calls).

## Voice rate cards

Each account's Rate card tab has SMS and Calls. The Calls card is per minute and prices calls whose
billing group has no voice rate (a full-stream country), the same way the SMS card does for SMS.

## Calls to any number (carrying calls on)

A Supplier that sends a full stream also sends calls for numbers that aren't ours. By default they go
back with the Supplier's send-back code. Tick **Carry their calls to numbers that aren't ours** on the
Supplier and they are carried on instead (`voice/onward.py`):

* Money in comes from the Supplier's **Calls rate card (Money in)**. A country not on it is sent back.
* Only Clients whose **What this Client is for** is *Wholesale route (carrier)* or *Both* can be picked.
  A *Numbers client* (the default) only ever gets calls and SMS for the numbers we gave them; the same
  rule keeps them out of SMS least-cost routing (`wholesale/engine.candidates`). Setting an account up as
  an SMS route makes it a wholesale route; giving a wholesale route numbers makes it *Both*.
* Clients with **Takes calls to any number** on, a **Calls rate card (Money out)** price for that country
  in the same currency, and a usable termination IP are tried cheapest first (up to 4 Clients, 3 IPs each).
  A Client dearer than the Money in is left out unless the Supplier has **Also use Clients that cost more
  than they pay** on (then they go last). A Client at **Max calls at once** is skipped.
* The switch tries the next Client only on failures that mean "try elsewhere" (503, 404, 408, 480, timeouts,
  codec mismatch...). Busy (486), rang out with no answer, or the caller hanging up end the call there.
  If every Client fails, the Supplier gets 503 so they can try their next route.
* The call record names the Client that took it (service "Carried on"), priced from both cards and
  rounded by the Supplier's **Billing increment for calls we carry on** (1/1 by default).
* **Max new calls per second** on a Supplier refuses calls above it with 503 (counted across all app
  processes). **Max calls at once** on a Client counts every call we send them.

The GitHub "voice" job makes a real call to France through it: the cheapest Client is a dead address,
so it must fail over to the pretend client and be billed.

## Going live with a real carrier

The first real call needs, from the carrier (supplier) side:

1. Their **signalling IPs** (where their calls come from). Add them as the supplier's Origination IPs.
2. A few of their **numbers** (DIDs) pointed at us, uploaded into a voice or SMS & voice billing group
   and allocated to a client.
3. That they send calls to **15.235.120.18, port 5060, UDP**, numbers in international format
   (e.g. 447700900123), codecs G.711 A-law or µ-law.

From the client side: their **termination IP** (and port, if it isn't 5060), and that they accept
calls from 15.235.120.18.

On our server, the firewall must let in SIP 5060 and audio 16384-32767 (UDP). `python manage.py
voice_firewall` (in the web container) prints the ufw lines: SIP only from every account's Origination
and Termination IPs, audio from anywhere (carriers often send audio from other IPs; the switch only
takes audio on ports it gave out). Run it again whenever a carrier's IPs change.

## Handy commands (on the server, in the copy's folder)

```bash
docker compose exec freeswitch fs_cli -x "sofia status"          # is SIP listening (RUNNING)?
docker compose exec freeswitch fs_cli -x "show calls count"      # calls up right now
docker compose exec freeswitch fs_cli -x "sofia global siptrace on"   # print SIP messages to the log
docker compose logs --tail=100 freeswitch                        # refused calls say why
```

## Choosing a Client for carried calls

Open Route plans → Voice plans to preview a number or set an order for one Supplier and country.
Optional prefixes include the country code. The longest matching prefix wins, with a matching
network preferred over an unrestricted plan at equal length. A block in any matching plan wins.
Our own numbers stay on their allocation path.

Without a plan the cheapest eligible Client goes first. Priority uses lower numbers first,
breaking ties by price and keeping unlisted Clients as least-cost fallback. Split picks the
first Client in proportion to available weights, then tries the others cheapest first.
No available weight means least cost. The call attempt limit applies after ordering.
Deleting a plan removes its blocks too. A preview samples the split once without placing a call.

## CDR credentials and logs

FreeSWITCH and its retry loop send the ingest token as the password for HTTP Basic user
`cdr`. Keep this traffic on the private service network. The receiver still accepts the old
query parameter during rollout. Avoid printing URLs, Authorization headers or expanded configuration.
The dialplan lookup is unchanged. The console log forwarder and pre-deploy archive filter remove
the remainder of lines from a token parameter onward, including output from older containers.

**After this ships, Claude and Jaden should rotate INGEST_TOKEN** across the senders and receivers
together. Treat earlier logs and compressed archives as sensitive. The filter cannot clean old copies.

## Rotate INGEST_TOKEN

The web receiver reads `INGEST_TOKEN` for call records and inbound Jasmin SMS. The voice API also
reads it for switch requests. FreeSWITCH receives it through `deploy/freeswitch/entrypoint.sh`
for the dialplan, hangup notifications, CDR HTTP Basic credentials and the CDR retry loop.
The `bindstatus` service runs `sync_jasmin`, which puts it in the Jasmin HTTP callback URL.
The receivers (call records, dialplan and hangup requests, inbound Jasmin SMS) accept
`INGEST_TOKEN` and, while it is set, `INGEST_TOKEN_PREVIOUS` (`core/ingest_token.py`). Senders always
use `INGEST_TOKEN`. The overlap means no record or callback is **refused** during a rotation. It does
not keep the services up: there is one FreeSWITCH (host network), so recreating it ends the calls
on it, like any FreeSWITCH restart.

Claude and Jaden schedule the rotation together, outside any live freeze, at a quiet time, with
calls drained first.

1. In the shared environment set `INGEST_TOKEN_PREVIOUS` to the current token and `INGEST_TOKEN`
   to a new long random value. Don't print either.
2. Pause new calls first (Suppliers told, or their origination IPs paused): new calls need the voice
   API to answer while it restarts. Recreate the receivers (web, voice API) so they accept both.
   Wait until `fs_cli -x "show calls count"` is 0. Only then recreate FreeSWITCH,
   then `bindstatus` and the other app services, so they send the new token. Restarting existing
   containers keeps their old environment: recreate them.
3. Refresh the Jasmin `switchapp` HTTP connector with `sync_jasmin` (it replaces the callback when
   the token changes). Check the connector and default route.
4. Wait until the CDR retry folders (`json_cdr/` and any top-level `*.cdr.json`) are empty and
   Jasmin has no queued deliveries to the old callback. Records still sent with the old token are
   accepted in the meantime.
5. With Jaden's approval, place a synthetic test call and confirm its record appears once in Call
   records, with no 403 responses on `/ingest/freeswitch/`. Verify a synthetic inbound SMS too.
6. Resume calls (un-pause the Suppliers' origination IPs) only after step 5 passes.
7. Clear `INGEST_TOKEN_PREVIOUS` and recreate the receivers (pause calls again for the voice API
   restart). From then on only the new token works.

Old logs and pre-rotation archives may contain the old token. Keep them restricted and handle
them as sensitive. Avoid copying token-bearing URLs, headers or expanded configuration into tickets.
