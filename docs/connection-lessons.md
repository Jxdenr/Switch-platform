## Connection lessons (problems real carriers hit, and the check for each)

Every new Supplier or Client so far found a problem nobody had hit before, because each used a way of
connecting that no live connection had used yet. This list is the memory of those problems. The AI help
reads it, and each lesson names the check that now catches it (`manage.py check_connection`, the
`preflight` run on the test copy and in CI, or a test). Add an entry whenever a new carrier finds a new
problem: symptom, cause, fix, check.

The connection types, and which have carried real traffic on live (Dec 2026):

| They are | How we connect | Way | Real traffic on live? |
| --- | --- | --- | --- |
| Supplier | They bind to us | SMPP | Yes (Core, MMD) |
| Supplier | We bind to them (Jasmin) | SMPP | Bound since 17 Dec (Febo), no SMS seen yet |
| Supplier | They post to us | HTTP | No |
| Supplier | They send calls to us | SIP | No (SIP closed on live) |
| Client (numbers) | They bind to us | SMPP | No real Client yet |
| Client (numbers) | We bind to them | SMPP | Yes (Dream) |
| Client (numbers) | We post to them | HTTP | No |
| Client (wholesale route) | We bind to them (router) | SMPP | No (only the ZZ TEST route) |
| Client | We send calls to them | SIP | No |

Rule: every pull request runs `manage.py preflight` in CI (job "Every way of connecting, against pretend
carriers"): pretend Suppliers and Clients of every SMPP and HTTP type above, both ways, with plain, Unicode,
long and long Unicode SMS, receipts, send-backs, route failover, handset replies, and broken Clients holding
queued SMS. SIP both ways runs in the voice job. Before the first real carrier of a type in the "No" rows goes
live, run it on the test copy too (`docker compose exec -T web python manage.py preflight`), then
`manage.py check_connection` on live right after adding them.

### 1. Core: SMS for numbers we don't hold were accepted and dropped (14 Dec)
- Symptom: Core sent 32 SMS to numbers we don't hold. We answered 0x00 (accepted), so Core thought they
  were delivered.
- Cause: the SMPP server accepted everything it could parse.
- Fix: PR 47. Numbers that aren't ours are refused with the Supplier's send-back code (default 0x0B,
  HTTP 404), and the Status column shows the real code.
- Check: smoke_test step 6 (send-back), `check_connection` shows each Supplier's send-back code.

### 2. Core: Arabic/Unicode SMS arrived as garbage (14 Dec)
- Symptom: UCS-2 SMS showed as Chinese-looking characters.
- Cause: some senders label UTF-8 text as UCS-2 (data_coding 8).
- Fix: PR 47, `decode_text` spots mislabelled UTF-8.
- Check: tests in tests/test_status_codes.py. The same reading now also applies to SMS from binds we make
  (lesson 9).

### 3. SMPP passwords longer than 8 characters
- Symptom: a carrier's login is refused, or works on one side only.
- Cause: SMPP allows at most 8 characters of password and 16 of System ID; some platforms cut longer ones
  silently, others refuse them.
- Fix: the portal refuses longer values; the Capture explains "sent 10 characters, SMPP allows 8".
- Check: `check_connection` checks lengths on every login, Supplier and Client.

### 4. MMD: bound with the login we asked them to create for us (14 Dec)
- Symptom: MMD's binds refused with 0x0F (unknown System ID) for a day.
- Cause: our Supplier form asked for a login on THEIR side (for us to bind to them). MMD read it as the
  login to use on OUR side and bound to us with it. Refusals for unknown usernames were only in the logs.
- Fix: created that login for MMD on our side. Forms must say plainly which way the bind goes.
- Check: `check_connection` lists recent refused binds for a login; for unknown usernames read the smpp
  log (`docker compose logs smpp | grep "Bind refused"`). Ask every new carrier: "do you bind to us, or
  do we bind to you?" before creating anything.

### 5. MMD: the send-back code their system re-routes on (16 Dec)
- Symptom: we refused non-ours SMS with 0x1F7 ("503" as asked); MMD's screen showed "Undelivered", so
  they did not re-route.
- Cause: every platform maps refusal codes differently. 0x0B showed as "Route failed / ESME_RSUBMITFAIL",
  which is what MMD wanted.
- Fix: per-Supplier send-back code (PR 84/85), MMD set to 0x0B. 0x0B is the default; 503 is for SIP.
- Check: with each new full-stream Supplier, send one test SMS to a number we don't hold and ask what
  their screen shows. A Supplier's words describe what they SAW, not the code to send.

### 6. Dream: their platform only takes SMS if we bind to them (14 Dec)
- Symptom: Dream couldn't receive SMS over a bind to us.
- Cause: we had no way to bind out to a Client.
- Fix: PR 48, Client SMSC (sms/client_push.py inside the smpp process).
- Known gap: receipts Dream sends on that bind are acknowledged and dropped.
- Check: `preflight` "We bind to the Client" pushes an SMS to a pretend Client server.

### 7. Deploys: services started before the database was ready (14 Dec)
- Symptom: smpp crashed once on deploy.
- Cause: services started before migrations had run.
- Fix: PR 49, every service waits for migrations.
- Check: CI starts the stack the same way.

### 8. Deploys: two changes added the same migration number; a stale deploy rolled live back
- Symptom: main wouldn't migrate (PRs 30 and 31 both added crm 0009); on 8 Dec an old prepared deploy
  command rolled live back for a minute.
- Fix: merge migration (PR 32); deploy only current main, after checking live's commit.
- Check: CI runs `makemigrations --check`; `scripts/deploy.sh` refuses commits not on main.

### 9. Febo: no bind we make to a Supplier was ever pushed (17 Dec)
- Symptom: Febo stayed down for hours. Jasmin refused to create its inbound HTTP connector every minute.
- Cause: Jasmin only accepts connector URLs whose host has a dot; ours was http://web:8000. The refused
  jCli block stayed open and swallowed every later command, so no bind was pushed and Jasmin's config was
  never saved to disk. No live connection had used this path before; the test copy can't bind to real
  carriers, so it never ran there either.
- Fix: PR 102 (alias switchapp.internal, abandon refused blocks, stop if the connector is refused).
- Found in the follow-up crawl: Unicode SMS from these binds were read from Jasmin's raw `content`
  instead of its hex `binary`, so Arabic/Chinese would have arrived as garbage (or crashed on a NUL byte).
- Check: `preflight` "We bind to the Supplier" runs real Jasmin against a pretend Supplier and needs a
  Unicode SMS to arrive intact. `check_connection` on an SMSC checks the Jasmin connector, MO route and
  bind state.

### 10. Load test: duplicate receipts and a crash under overload (15 Dec)
- Symptom: at ~45/s, 31 duplicate receipts and a KeyError in the SMPP server.
- Cause: Supplier acks read late, 30 s timeout, resend; `dict.pop` without a default.
- Fix: PR 67 (several SMPP processes, receipts claimed once, late answers accepted).

### 11. Crawl, 17 Dec: one failure stopping everything after it
Found by reading every background loop, before any carrier hit them:
- Retry waits were checked after reading the oldest 50/200 rows. One Client's server down long enough to
  pile up 50 failures (10 for a bind we make) and every other Client's new SMS stopped too. Now the wait is
  part of the database query (core/backoff.py), for SMS to Clients (HTTP, their bind, our bind to them),
  wholesale receipts and webhook notifications.
- One wholesale message the router couldn't plan stopped the whole queue every 0.2 s. Now it is refused
  on its own.
- One SMS that crashed HTTP forwarding stopped all forwarding and all HTTP receipts.
- One account's error stopped every other account's invoices, every hour.
- One failing alert step (traffic check) stopped bind-down alerts.
- Deploys threw away all logs from before the deploy; `scripts/deploy.sh` now saves 3 days of logs first.

### 12. Break-it tests, 17 Dec: database restart, stuck and slow partners
- Database restart: every background service (SMPP server, router, worker, alerts, invoices, AI help) kept
  failing with "connection already closed" until it was restarted by hand. Django only drops broken
  connections at the start of a web request. Fix: core/dbhealth.py `heal()` at the top of every loop;
  proven by restarting PostgreSQL under running services and running the pretend-carrier checks.
- Heartbeat task died on a database blip, so a working SMPP server or router would show as down for good.
- A partner that stops reading could freeze deliveries to every partner in that SMPP process (writes wait
  forever once their buffer fills), and one that never answers got 50 more deliver_sm every second. Now:
  at most 50 unanswered per connection, a 10 s write timeout that closes only that connection, and each
  partner's delivery round is capped at 20 s.
- One dead HTTP URL cost a 10 s timeout per queued item, one item at a time, so 200 items held up every
  other Client's SMS, receipts and webhooks for over 30 minutes. Now, after one network failure, that
  partner's items wait for the next pass, and no partner gets more than 25 items per pass.
- Route Clients that count message ids from 1 again after a restart: receipts now go to the message still
  waiting for one, not an old finished message with the same id.
- A NUL byte in an SMS (raw bytes from a partner's platform, or %00 over HTTP) made PostgreSQL refuse the
  record, so that SMS failed every time it was resent. NULs are now dropped before saving.
- One login opening hundreds of connections (a reconnect loop) slowed every partner on that SMPP process.
  Now at most SMPP_MAX_SESSIONS (20) per login per process; others are refused with 0x0D and a reason.
- SMS from Suppliers we bind to (Jasmin) were retried 3 times 30 s apart; a deploy that kept web down for
  2 minutes lost them. Jasmin now retries every 15 s for 15 minutes.

### 13. Fair turns and stuck queues, 17 Dec
- Symptom (found by test, not yet seen live): one Client with a backlog (a flood, or a URL that's slow or
  down) kept every other Client's SMS, receipts and webhooks waiting, because each pass took the oldest 200
  items and they were all that Client's.
- Fix: each pass now takes every partner's oldest items in turn (`core.backoff.fair`, at most 25 each).
  The router's queue gets the same treatment in the capacity work.
- A service can keep its heartbeat while its work is stuck. The alert checker now also looks at the work:
  incoming SMS for Clients' URLs nobody has tried for 10 minutes, and outgoing SMS left in the queue past
  its time limit, alert the platform admin.
- Clearing old records deleted a whole month in one go, which at volume loads millions of rows into memory.
  It now deletes in batches of 5,000 (RETENTION_DELETE_BATCH).
- AI help answered chats one at a time, so one long answer (many tool calls, slow API, retries: minutes)
  held up every portal's chats, and a Telegram failure stopped web chats too. Now up to ASSISTANT_WORKERS
  (4) chats are answered at once, and Telegram, briefings and chats each run on their own.
- Container logs had no size limit (only the voice switch's did), so months of traffic logs would fill the
  disk and stop the database. Every service now keeps at most 5 x 20 MB, and a disk over 90% full alerts
  the platform admin (it was only shown on the status page before).
- Check: `manage.py check_connection --all`, and the Alerts page for "not sent on" / "left in the queue".

### 14. Preflight, 17 Dec: Unicode SMS from binds we make were lost
- Symptom (pretend Supplier against real Jasmin 0.11): Jasmin bound and answered the Supplier 0x00, but no
  Unicode SMS ever reached us. Jasmin retried, then dropped them. Any GSM SMS with "@" in it went the same way.
- Cause: Jasmin posts `coding` as the raw data_coding byte ("\x08"), not "8". Reading it as digits failed,
  so we fell back to the raw `content`, which holds NUL bytes (UCS-2, and "@" is byte 0x00 in GSM). The
  database refused it, we answered 500.
- Fix: `jasmin_coding()` reads either form; NUL bytes are removed before saving, so an SMS is never lost over one.
- Check: `preflight` sends plain (with "@"), Unicode, long and long Unicode SMS from a pretend Supplier
  through Jasmin to every kind of Client.

### 15. Preflight, 17 Dec: changing a bind we make (IP, port, password) didn't reach Jasmin
- Symptom: after editing the pretend Supplier's port, Jasmin kept dialling the old one.
- Cause: Jasmin answers an update with "Restarting connector ... for updates to take effect ..." and only
  then "jcli : ". Our jCli client took the "..." for a prompt, so from then on every command read the previous
  command's answer. A second update in the same session (two Suppliers we bind to, or two edits) landed outside
  its block and was refused, and the refusal was read too late to be reported.
- Fix: only "jcli : " and "> " are prompts (sms/jcli.py).
- Check: tests/test_jcli.py; `preflight` changes the pretend Supplier's port on every run.

### 16. Preflight, 17 Dec: a Client saying "slow down" held SMS for minutes
- Symptom (pretend Client answering 0x58 to its first 5 SMS): those 5 arrived only after 2+ minutes.
- Cause: "slow down" (0x58, and 0x14 "queue full") was treated as a failed delivery, so the SMS waited the
  failure back-off (2, 4, 8... minutes). An OTP that arrives minutes late is a lost OTP.
- Fix: the SMS goes back in the queue without using up a try (`delivery_throttled`), and a bind we make pauses
  1 s. Same on a Client's bind to us.
- Check: `preflight --only faults` (a Client server and a Client bind that both say "slow down" first).

### 17. Preflight, 17 Dec: a changed inbound address or token never reached Jasmin
- Cause: `sync_jasmin` only created Jasmin's HTTP connector (where inbound SMS from binds we make are posted)
  when it was missing. Jasmin can't update one, so a new INGEST_TOKEN or address kept the old one: every inbound
  SMS from those binds refused (403) or sent nowhere, and lost after Jasmin's retries.
- Fix: when the URL differs, the connector and its route are replaced.
- Check: tests/test_smpp_limits_and_smsc_push.py.

### 18. Preflight, 17 Dec: long SMS went to Clients as one oversized message
- Cause: a long SMS (joined from the Supplier's parts) went to the Client as one PDU: up to 254 bytes in
  short_message (over the 160/140 an SMS holds), longer in a message_payload TLV. Many platforms refuse both
  or cut the text; phones and every SMSC expect concatenated parts.
- Fix: over 160 GSM / 70 UCS-2 characters, it goes in parts of 153 / 67 with a user data header, on Clients'
  binds to us and binds we make (never splitting an emoji). The SMS counts as delivered once every part was
  taken; the first part refused (or "slow down") decides the result.
- Check: `preflight` checks every PDU a Client gets fits in one SMS; tests/test_client_push.py.

### 19. Preflight, 17 Dec: SMS for a Client that can't be reached waited for ever
- Symptom: a Client whose server stays down, or who never binds to us, kept its SMS as "Received" with no
  end. The record never went final and the Supplier never got a receipt, so they couldn't re-route.
- Cause: retries only count when we actually try; with no connection nothing is tried, so nothing gives up.
- Fix: the worker gives up on SMS no Client took within `SMS_DELIVERY_TIMEOUT_HOURS` (default 24, `0` = never):
  failed with code net:expired, EXPIRED receipt to the Supplier, query_sm answers EXPIRED (sms/expiry.py).
  Wholesale already did this (wholesale.engine.expire_unanswered).
- Check: `preflight` (numbers part) and tests/test_sms_expiry.py.

### 20. Break-it rounds, 24-25 Dec: bad input that changed what was sent
- Symptom: a destination with a letter (`44770090O123`) was sent and charged to a different, shorter number; an
  HTTP request with `to` given twice sent only to the last number; a sender in Arabic digits reached Clients
  as `????`; a rate card price of 0.000004 was saved as 0 (a free route) and one of 123456 crashed the upload.
- Fix: refuse instead of guessing. Destination: ASCII digits plus `+`, spaces, `-`, `.`, brackets only (#375,
  #378). HTTP send API: one recipient per request (#392). Senders made only of digits in any script go out as
  ASCII digits (#379). Rate card prices must be from 0.00001 to 99999.99999, or 0 (#381, #388).
- Check: tests/test_destination_letters.py, test_inbound_destination_letters.py, test_http_one_recipient.py,
  test_sender_unicode_digits.py, test_rate_card_big_price.py.

### 21. HTTP delivery, 24 Dec: one slow partner made everyone wait
- Cause: SMS to Client URLs, receipts, replies and webhooks were sent one request at a time for everybody.
- Fix: different partners go side by side (`FORWARD_WORKERS`, default 4), still one request at a time and in
  order for each partner, with the per-pass time budget from #365 (#372).
- Check: tests/test_parallel_delivery.py.

### Voice trunks

Use a separate account for each Supplier or Client. The Supplier sends calls to us. We send calls
to the Client. Use the portal that owns the numbers and accounts.

**Supplier — calls coming to us**

1. Open the Supplier account and add its Origination IPs. An IP identifies one portal, so do not
   reuse it in another portal. Set whether the trunk identifies our number by the dialled number
   (B-number) or caller ID (A-number).
2. Set Strip prefix if the Supplier adds one. It is removed once. Choose International or National
   number format. National requires the country used to interpret local numbers.
3. Set Max calls at once from this Supplier if agreed. It counts calls across all their trunks,
   including calls to our numbers and calls carried on. Max new calls per second limits new calls
   in each second. The billing group's concurrent call limit applies to its numbers separately.
   Choose the Calls send-back code agreed with the Supplier. By default, numbers that aren't ours
   go back with that code. Enable carrying calls to numbers that aren't ours only if approved.
   Carried calls need a Supplier rate and an eligible wholesale Client with a rate and termination IP.

**Client — calls going to them**

1. Add Termination IPs in the order they should be tried, with lower priority numbers first.
   Enter the agreed address and port if needed. Set the tech prefix, number format and caller ID
   format for each address. Choose UDP (default) or TCP. TLS is not available here.
2. Set Max calls at once if agreed. A Numbers client receives calls only for numbers allocated to
   it. A wholesale route is a separate product for calls carried on to other numbers.

**Numbers and plans**

1. Create a Voice or SMS & voice billing group under the Supplier. Upload the DIDs through
   Numbers → Add. Allocate them to the Client for Voice from Numbers → Bulk or Allocate.
2. For a phone menu, create it under Voice → Phone menus, set the greeting and key choices, then
   put it on the number. A menu answers before passing the call to its chosen destination.
3. For carried calls, open Route plans → Voice plans. Choose the Supplier and country, and add
   a prefix if needed. The longest matching prefix wins, and a block wins over other plans.
   Priority tries lower numbers first. Split picks the first Client by weight. Use Explain route
   to preview the choice for a number. Our allocated numbers follow their allocation path.

**Firewall and checks**

- `python manage.py voice_firewall` prints firewall rules for listed carrier addresses. It does
  not apply them. Keep live SIP and RTP closed until Jaden explicitly says “open voice on live”.
  Do not run the printed rules as part of setup checks.
- In an approved local test environment, use Place test call and inspect its test result.
  These calls are kept with the test and do not appear in ordinary Calls records.
- For a separate approved synthetic end-to-end call, inspect the Calls record for the Supplier,
  Client, SIP response and Q.850 cause. SIP 404 means Not Found, 403 means Forbidden and 503
  means Service Unavailable. Q.850 describes the telephony cause. Confirm Money in and Money out
  on the record for a connected call.

### All calls refused: what to check

1. Under Customers → Supplier → Origination IPs, check the address the Supplier sends calls from. An
   address and a number that isn't ours use the default send-back code 404 if we cannot identify
   the Supplier. An identified Supplier can have a different send-back code. For a number we own,
   an address outside its Supplier's configured origination IPs is refused with 403.
2. Check the dialled number against Numbers. On the Supplier trunk, check Strip prefix and number
   format (International or National with the correct country). For numbers we don't hold, check
   whether the Supplier is approved to carry calls on.
3. For our numbers, check that the number is allocated to a Client for Voice. Check the Client's
   termination IPs and the trunk used. A blank trunk means Main.
4. Check the Supplier's new calls per second and maximum calls at once, the Client's channel limit,
   and the billing group's concurrent call limit.
5. In Call records, look at the Status code column. The web log can show
   `Call ... refused: <code> <phrase> (<reason>)` for a refusal by our switch. The Q.850 telephone
   cause can also help: 403 → 21 (forbidden), 404 → 1 (number not found), 480 → 18 (no response),
   486 → 17 (busy), and 503 → 34 (service unavailable). A Client can also return a SIP code, so
   check the reason before treating it as our refusal.
6. If the code is 503 with cause 34 and the reason mentions the database, check the app/database
   outage path described in #248. A 503 alone does not establish a database outage.
