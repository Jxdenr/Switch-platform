# Switch platform

An SMS (and later voice) number platform: a CRM of suppliers and clients, their SMPP and HTTP
connections, billing groups of numbers from suppliers, allocation of those numbers to clients,
and a full record of every inbound SMS with rates, stats and exports.

The app is Django + PostgreSQL. SMPP is handled by [Jasmin](https://github.com/jookies/jasmin),
an open-source SMS gateway; this app configures Jasmin and receives every inbound SMS from it.

## How a message flows

1. A supplier delivers an SMS to one of your numbers, either over a bind they make to you
   (an **SMPP user**) or a bind you make to them (an **SMSC**).
2. Jasmin hands it to `POST /ingest/jasmin/`. The app records it, finds the number's billing group
   (rate in) and its current allocation (client and rate out), and checks blocking rules.
3. The `worker` process pushes it to the client's **HTTP endpoint**, retrying failures with back-off.
4. SMS records, stats (Due in / Due out / Margin) and exports read from the same table.

## Local, test and live copies

Changes go local → test copy → live, never straight onto the live switch. Test and local copies
show a yellow TEST/LOCAL stripe and can't reach real carriers, client endpoints or inboxes. Every
pull request runs the tests automatically. The whole flow, including `scripts/deploy.sh`, is in
[docs/environments.md](docs/environments.md).

## Run it locally

One command: `./scripts/local.sh`, then sign in at http://127.0.0.1:8000 as
`demo@example.test` / `local-demo-pass`. Or by hand:

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python manage.py migrate
python manage.py demo_data          # a "Demo Telecom" portal with fake suppliers, clients, numbers, SMS
python manage.py create_portal "Demo Telecom" you@example.com --site http://127.0.0.1:8000
python manage.py runserver
```

Open the printed link to choose a password, then sign in. Run the tests with `python manage.py test tests`.

## Run it on a server

1. A Linux VPS with Docker and a fixed public IP. Point a domain at it.
2. `cp .env.example .env` and change every value marked CHANGE (test copy:
   `deploy/staging.env.example`, see [docs/environments.md](docs/environments.md)).
3. `docker compose up -d --build`
4. Create the platform admin (only manages portals, must use an authenticator app):
   `docker compose exec web python manage.py createsuperuser`
5. Create your own portal and its owner login, and open the printed link to set the password:
   `docker compose exec web python manage.py create_portal "Your Company" you@example.com --site https://switch.example.com`
6. Put a TLS proxy (Caddy is simplest) in front of port 8000. Keep `TRUST_PROXY=1` behind it.
7. Open port 2775 to your suppliers' IPs only, for their SMPP binds.
8. After adding binds in the CRM: `docker compose exec web python manage.py sync_jasmin`.
9. Alerts: set `EMAIL_HOST`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `ALERT_FROM_EMAIL` and `SITE_URL` in `.env`
   (any SMTP account works, e.g. a free Brevo account). The `alerts` service checks every bind and process once a
   minute. Point an outside uptime checker at `https://your-domain/health/status/` (200 = all running, 503 = something
   stopped) and at TCP port 2775, so you also hear when the whole server is down.

## When something goes wrong

See [docs/RUNBOOK.md](docs/RUNBOOK.md) (also in the portal for the platform admin under Runbook).
The platform admin's Overview at `/platform/` shows every portal, bind, background service and error.

## Portals and logins

One switch serves several separate businesses (**portals**). Each portal has its own suppliers,
clients, numbers, traffic, statements, company and bank details, and logins, and can't see any
other portal. Your own business is a portal like any other.

| Login | Can do |
| --- | --- |
| Platform admin (`createsuperuser`) | Master admin pages: every portal's health, all binds, server and service health, errors, and the runbook. Create, rename, brand and suspend portals; invite or reset their owners. Sees health only (bind state, counts, error text), never a portal's SMS, numbers or money. Two-factor required. |
| Portal owner | Everything in their portal, including its logins and its company/bank details (Settings). |
| Team member | Only the areas the owner ticks (Customers, Numbers, SMS, Voice, Wholesale, Money), view-only unless allowed to make changes. |
| Client portal | One client account's own numbers, SMS, calls and statements. Never sees suppliers or buy rates. |

How isolation works (`core/tenancy.py`): every business table has a non-null `tenant` column, and
its default manager adds `tenant = <current portal>` when the query runs. A web request opens
exactly one portal (from the signed-in user); with none open, any query raises instead of returning
data. Saving a record into another portal, or pointing it at another portal's record, raises too.
Workers and management commands run across portals and narrow to one per message. New business
models must subclass `TenantOwned`. `tests/test_portals.py` checks that every URL needs a login and
that one portal can't read or write another's data.

Security: Argon2 password hashing, lockout after 5 failed sign-ins per email and IP (30 per IP),
optional authenticator-app two-factor for every login (required for platform admins, and for
owners too with `REQUIRE_2FA_ROLES=owner`), invite links instead of emailed passwords, 12-hour
sessions, secure cookies and HSTS when `DEBUG=0`. SMPP and HTTP bind credentials are separate
from web logins and never work as one.

Shared across all portals: SMPP bind usernames (one SMPP port), phone numbers (one route per
number), countries, currencies, payment terms and networks.

## Voice call setup

The voice switch is FreeSWITCH (`freeswitch` in `docker-compose.yml`, built from `deploy/freeswitch/`).
For every new call it asks `POST /api/voice/dialplan/` (mod_xml_curl) and gets back either a bridge to
the client's termination IPs or a refusal with a SIP code; when the call ends it posts the CDR to
`/ingest/freeswitch/`. The rules live in `voice/routing.py`. The same decision is available as JSON
for other switches:

```
GET /api/voice/route/?token=INGEST_TOKEN&uuid=${uuid}&to=${destination_number}&from=${caller_id_number}&ip=${sip_network_ip}
  -> {"action": "allow", "bridge": "sofia/external/447700900100@198.51.100.1|...", "targets": [...]}
  -> {"action": "reject", "reason": "Range is at its limit of 30 calls at once", "sip_code": 503}
POST /api/voice/hangup/?token=INGEST_TOKEN&uuid=${uuid}     (optional: the CDR arriving does the same)
```

Ports, test copy, testing and what a real carrier needs: [docs/voice-switch.md](docs/voice-switch.md).

## Status

| Area | State |
| --- | --- |
| CRM, contacts, addresses, bank details | Done |
| Bind-down alerts (email + webhook, debounce, flapping guard), connection history with reasons, platform process monitoring, `/health/status/` | Done, tested; **needs an SMTP account in .env for emails** |
| SMPP users, SMSCs, HTTP endpoints, prefixes, notifications | Done. Notification URLs get JSON events (bind up/down, limit reached, low balance); supplier prefixes check numbers as they're added |
| Optional limits (all off unless set): wholesale Prepaid / credit limit, daily and monthly message and spend caps, blocked destination countries; IP locks with ranges on binds, API keys and web logins | Done, tested |
| Voice call setup (`/api/voice/route/`): origination IP lock, A/B-number match, partial match, overlapping and max concurrent calls, termination IPs in order; ACD/ASR targets flagged in Voice stats; calls to any number carried on to Clients cheapest first with failover, max calls per second (Supplier) and at once (Client) | Done, tested |
| Voice switch (FreeSWITCH): takes calls on SIP 5060, routes them by number, bridges to clients, posts CDRs; real SIP test call on every PR ([docs/voice-switch.md](docs/voice-switch.md)) | Done, tested with pretend carrier and client; **not yet tried with a real carrier** |
| Billing groups with 3 payment-term rate slots | Done |
| Add numbers by range, pasted list or CSV | Done |
| Allocate / unallocate / move / block / delete, incl. "all matching" | Done, with confirm step |
| Inbound SMS ingest, routing, blocking, HTTP forwarding with retries | Done, tested |
| SMS records, column picker, CSV export, live ticker, resend | Done |
| SMS stats by supplier, client, bind, day | Done |
| Client portal (clients see only their own numbers and SMS) | Done |
| Colourways (Harbour, Graphite, Paper) and 3 navigation layouts | Done |
| Built-in SMPP server (`smpp_server`): suppliers bind to send, clients bind to receive | Done, tested with a real SMPP client; **test with one real supplier and one real client before go-live** |
| Supplier HTTP bind (`/api/sms/inbound/`), client HTTP delivery | Done, tested |
| Statements tab, monthly invoices (suppliers) and statements (clients), auto email | Done, tested |
| Email: one sender for invoices, invites, resets and alerts; provider set in `.env` (Postmark, Resend or any SMTP); every send logged; test email and failures at `/platform/email/` ([docs/email.md](docs/email.md)) | Done, tested; **needs a domain and a provider account before it can go live** |
| Dashboard: due in/out per currency, traffic, delivery rate (ASR/ACD for voice), unrouted traffic, top suppliers/clients | Done, tested |
| Bulk allocation: allocate a quantity (e.g. next 5,000 free), select all matching, page size up to 1,000, streaming CSV export | Done, tested (10k in ~1.5s on SQLite) |
| Blocking rules/limits per supplier, client or billing group, set from the group form or allocate step | Done, tested |
| Client portal: dashboard with their numbers and delivery health, Statements page (own statements + volumes) | Done, tested |
| Jasmin sync for binds we make out to supplier SMSCs (`sync_jasmin`) | Written, **needs testing against a live Jasmin** |
| REST API for clients | Next |
| AI assistant | After v1 (see docs/platform-knowledge.md) |
| Numbers for SMS, voice or both (uploaded once, allocated per channel) | Done, tested |
| Voice call records (FreeSWITCH CDR ingest), billing increments, voice stats, dashboard minutes | Done, tested; **needs testing against a live FreeSWITCH** |
| Live voice calls (routing calls to clients through FreeSWITCH) | Later |

Deliberately not included: fake ("random") delivery receipts and randomised call durations.

## Voice call records

Point FreeSWITCH's `mod_json_cdr` at `https://<host>/ingest/freeswitch/?token=<INGEST_TOKEN>` (one POST per call;
JSON or form-encoded `cdr=` both work). Each call is routed on the number's active **voice** allocation, billed with
the billing group's increments (e.g. 60/60), minimum and maximum duration (the allocation's own min/max override the
group's), and the per-minute voice rates are copied onto the call. Retries with the same call UUID are ignored.

## Binds: sending and receiving

| | SMPP | HTTP |
|---|---|---|
| Supplier sends SMS to us | Binds to our SMPP server (port 2775) with an SMPP user, role "Supplier sends", and uses submit_sm. Or we bind out to their SMSC (Jasmin). | Calls `/api/sms/inbound/` with their HTTP user's key and `to`, `from`, `message`. |
| Client receives SMS from us | Binds to our SMPP server with an SMPP user, role "Client receives", and gets deliver_sm. | We POST/GET to their HTTP endpoint. |

### Bind captures (PCAP)

Press **Capture** next to a bind to record its SMPP traffic for a few minutes, read a plain-English diagnosis
and download a `.pcap`. tcpdump runs only in the `capture` service (`captures/agent.py`), which has the host's
network and `NET_RAW` but no database access or secrets. The web app and it share the `captures` volume:
the web app drops a job, the agent captures, cuts the capture down to that one bind, masks passwords and
message text (by default), deletes the raw file, and leaves the result. Files are deleted after
`CAPTURE_KEEP_HOURS` (24). Set `CAPTURE_INTERFACE` if the default-route interface is the wrong one.

If a client has both, HTTP is used. Known v1 limits of the SMPP server: multi-part (UDH) messages are stored one
record per part, and delivery receipts are not yet sent back to suppliers.

## Statements and invoices

Each account has a **Statement** tab: SMS and voice volumes and amounts for any date range, broken down by month, day,
billing group, country or number, with CSV export. Suppliers get an **invoice** (what they owe us, from Due In);
clients get a **statement** (what we owe them, from Due Out). Add a billing email and tick "Email monthly statement /
invoice automatically" on the account, and `send_statements --loop` emails last month's document on
`STATEMENT_SEND_DAY` (HTML in the email + a daily CSV). A sent document is frozen and never sent twice. Set
`COMPANY_NAME`, `COMPANY_DETAILS` (address, VAT number, bank details) and the `EMAIL_*` settings first.

Client-portal users get a **Statements** page with their own monthly statements and volumes. They cannot see
invoices, other accounts, or a breakdown by billing group.

## Dashboard

Money in different currencies is never added together. The headline shows the currency with the most traffic
in the period (labelled, e.g. GBP), lists any others underneath, and the chart and top lists use the headline
currency. `DEFAULT_CURRENCY` (default GBP) is used when there is no traffic. "Delivered" is the share of routed
SMS that reached the client; "Unrouted" counts SMS and calls to numbers with no client (blocked SMS are listed
separately).

## Wholesale SMS

Customers bind to the SMPP server (role "Wholesale customer") or use `POST /api/wholesale/send/`; the
`router` service (`manage.py wholesale_router`, run exactly one) binds out to vendors, sends with failover
and passes the vendors' real receipts back. Rules are in `docs/platform-knowledge.md` (Wholesale section).
`manage.py demo_wholesale` adds fake example customers, vendors and a week of traffic.
| Help on every page: one-line summary, a "Show key" panel of the words used, next-step buttons, (i) tooltips on jargon, empty states with a button to the fix, and a self-ticking "Get set up" checklist on the dashboard | Done, tested |
| Outbound SMS: split traffic by percentage between vendors, daily message cap, duplicate refusal, low-delivery warning per customer, peak rate, per-destination results, failure codes per customer and vendor | Done, tested |
