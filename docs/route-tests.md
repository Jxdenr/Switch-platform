# Route tests: "Send test SMS" and "Place test call"

One real test on one exact client connection, from the portal, with the real result. For checking a
connection works before sending real traffic over it (e.g. moving migrated routes live one at a time),
and for support.

Where: on a client's page, **Test** next to each connection, or **Send test SMS** on an outbound client
bind. Or on **Customers > Route tests** (`/tests/`): **Start a test** lists every Client connection the login
may test (pick a Client, then a connection), and `/tests/start/?connection=<kind>:<id>` opens the same
prefilled form. Supplier connections are not listed: they send traffic to us, so they can't be tested
from our end. The page also lists all past tests.

| Connection | What goes out | Who sends it | What comes back |
|---|---|---|---|
| Outbound client bind (we bind to them) | submit_sm on that bind only, no route plan or failover | `router` (wholesale/router.py) | submit_sm_resp code + time, their message ID, delivery receipt (stat/err) + time |
| Client SMSC (we bind to their server) | submit_sm on that link | `smpp` (sms/client_push.py) | submit_sm_resp code + time |
| Client's SMPP bind to us | deliver_sm on their bind | `smpp` (sms/smpp_server.py) | deliver_sm_resp code + time |
| Client's HTTP endpoint | the same request a real SMS makes | `web`, straight away | HTTP status + time |
| Termination IP (voice) | a SIP call from the voice switch straight to that IP | `freeswitch` (deploy/freeswitch/calltests.sh) | SIP answer, Q.850 cause, post-dial delay, talk time, MOS (from the call's CDR) |

Rules:
* Tests are not traffic: no SMS records, outbound messages, call records, stats, statements or invoices.
  We charge nobody; the client may charge us for a real message or call.
* Test copies only reach local/private addresses, like everything else there.
* Not connected = the bind wasn't up within 45 s (outbound: 10 s), so nothing was sent (`net:down`).
* Supplier-side connections can't be tested from here: suppliers send traffic to us.

Test calls: the web app writes `jobs/<id>.job` (plain key=value lines) into the `calltests` volume
shared with `freeswitch`; `calltests.sh` re-checks every value, runs `fs_cli originate` (ring up to 30 s,
then stay on 5-60 s) and writes `state/<id>.json`. The call's CDR comes back through
`/ingest/freeswitch/` like any call, and is filed with the test by its UUID. CI places a real one
(`manage.py route_test_call`).
