# SWITCH PLATFORM — MASTER PROJECT HANDOVER

18 Dec 2026 · Prepared by Claude for Jaden. Living copy: https://claude.ai/artifact/49FcaSE5mLEuYh8Z9acYMt

## 0. How to read this document

This is a context transfer from Claude (project coordinator since November 2026) to Codex. The repository at github.com/Jxdenr/switch-platform is the authority on what is implemented; this document is the authority on why, for whom, and what has already been decided.

**Sources used**

- Claude’s project memory: about 50 notes written by many parallel Claude work threads between 12 Nov and 18 Dec 2026, plus Jaden’s recorded decisions.
- A read-only look at `main` at commit `8794fab` (PR 108, 18 Dec 2026): README, `docs/`, `docker-compose.yml`, `requirements.txt`, `switch/settings.py`, `.github/workflows/tests.yml`, the app list, management commands, and the open pull requests. No new audit was run and no code was executed.
- Linked planning docs (Claude Docs/Artifacts) are listed in the appendix. Codex may not be able to open them; their key content is summarised here.

**Confidence labels used throughout**

| Label | Meaning |
| --- | --- |
| **Verified** | Checked against `main` at `8794fab` while writing this document. |
| **From PR notes** | Recorded by the Claude thread that built or merged it. Usually right, but not re-checked here. |
| **Unverified** | Belief or plan without a code check. Treat as a lead, not a fact. |
| **Conflict** | Two sources disagree. Both are stated; neither was silently picked. |

**State at time of writing (18 Dec 2026, 04:00 UTC)**

- The coordinator reported live on `8a3e857` at 19 Dec 05:01 UTC. Rollback: `./scripts/deploy.sh --live --rollback 9fc4331`.
- At the 18 Dec 03:35 UTC deployment, live and test ran `8794fab` (through PR 109). The rollback command for the previous commit was `./scripts/deploy.sh --live --rollback 7c53ae0`.
- Open PRs: #65 (Setup API), #39 (Interconnect forms Word versions), #2 (demo data fix). See Conflicts in section 5.
- No secrets, passwords or API keys appear in this document. They live in `.env` files on the server and on Jaden’s Mac.

## 1. Overall project understanding

### 1.1 What Switch is

Switch is a multi-tenant SMS and voice switching, routing, billing and CRM platform for telecom carriers and wholesalers. One deployment hosts many separate businesses called **portals**. Each portal has its own Suppliers, Clients, connections (binds), numbers, rates, traffic records, invoices and logins, and cannot see any other portal. A platform admin sits above all portals.

It carries three kinds of traffic (verified in `core/platform_stats.py` docstring and app layout):

1. **Numbers traffic (DID/DDI business).** SMS and calls arriving on phone numbers the portal holds. The Supplier who sends the traffic pays per SMS or minute (Money in); the Client the number is allocated to receives it and is paid (Money out).
2. **Wholesale traffic (A2P SMS termination and voice carry-on).** A Supplier sends SMS or calls to any destination; the switch picks a Client route by least cost, with failover, and passes real delivery receipts back.
3. **Voice** on both of the above, through a FreeSWITCH call switch with IVRs and voicemail.

Around that core: an AI assistant inside the portal, a Claude connector (remote MCP) so customers’ own Claude can operate their portal, import of a customer’s old-platform data, bind diagnostics (PCAP capture, test SMS/call), margins, bill reconciliation and a master admin back office.

The product has no final brand name. “Switch” and “switch-platform” are working names (see section 5, Branding).

### 1.2 The problem it solves

Small and mid-size carriers run on third-party switch platforms that are hard to configure, opaque when a bind or route fails, and slow to onboard new interconnects. Jaden’s view, from operating one: every new connection hits a new problem, nobody can see why, and moving to a new platform is so painful that operators stay put.

Switch aims to fix that with (a) plain-English screens where every field explains itself, (b) honest real telecom status codes at every hop, (c) built-in diagnostics, (d) AI help that can diagnose and prepare changes, and (e) migration from an old platform as a service.

### 1.3 Intended purpose and vision

- **Now (Jaden, 11 Dec 2026):** carry Jaden’s own traffic only, as a feasibility build that proves things work. Outside portal customers are not being onboarded yet.
- **Next:** sell portals to carriers. First target is Core Telecom, whose CEO Jaden knows and who wants more control. Pitch at two levels: CEOs (relationships, new business, revenue, peace of mind) and their managers (day-to-day control).
- **Commercial model (direction, not final):** no subscription or minimum; per-SMS and per-minute volume pricing (0.0002 GBP/SMS floated, not final); AI usage passed through on each portal’s bill; an optional paid migration (about $500) waived for the first \~10 “founding partner” customers.
- **Differentiators Jaden cares about:** AI support agent, AI-assisted migration (“shadow migration”: import everything not live, switch routes over one by one), interconnect onboarding by form, per-login Claude connector with privacy masking, Telegram briefings.
- **Scale:** \~20M messages per month ceiling for now (mid-size carriers do 5-10M). One server now; later a standby server with both IPs whitelisted by carriers.

### 1.4 Switch versus KonektaTel

|  | Switch (the platform) | KonektaTel (first use case) |
| --- | --- | --- |
| What it is | Multi-tenant software product | Jaden’s existing telecom business (company name in code: Konekta Tel Ltd) |
| Where it lives | This repo; one OVH server | One portal named “Konektatel” on live; login username `Konektapanel` |
| Scope | Any carrier’s SMS, voice, wholesale and numbers business | Mainly a numbers business (DIDs with revenue share) plus test wholesale traffic |
| Old platform | n/a | konektatel.iprs.co, a third-party PHP Yii2 + FreeSWITCH + SMPP platform Jaden still has an admin login on |

Rules for keeping them apart:

- Jaden’s own portal is “the same as any customer’s” (his words, 27 Nov). No KonektaTel-only behaviour should be hardwired. Anything specific to his carriers (MMD’s send-back code, Febo’s bind) is per-account configuration.
- The original v1 (12 Nov) was a clean-room rebuild of the KonektaTel platform’s UI behaviour (billing groups, terms, allocation). That origin explains vocabulary such as “billing group” and the inbound-number-centric dashboard. It is not a limit on what Switch is for.
- **Known leakage (verified):** `TERMS_COMPANY` defaults to Konekta Tel Ltd; the README describes the numbers business as “the” product; `docs/platform-knowledge.md` uses old KonektaTel wording (“Due In/Due Out”). These are KonektaTel-era assumptions to clean up, not product rules.

## 2. Business and operational context

### 2.1 People and stakeholders

| Who | Role | Notes |
| --- | --- | --- |
| Jaden (GitHub `Jxdenr`) | Owner, sole decision maker, operator of KonektaTel | Not a software engineer. Decides product and business questions; does not review code. Struggles with hidden Terminal password prompts, so avoid steps that need him to type into one. |
| Claude | Coordinator plus many parallel build threads | Has written almost all code to date. |
| A partner | Joining the business | Name and role not recorded. **Gap.** |
| A developer friend | Informal adviser | Suggested Supabase, Railway, repo split and UI skills in early Dec; recommendations recorded in section 5. |
| Codex | New engineering resource | This document. |

### 2.2 Vocabulary (firm rules from Jaden)

- **Supplier** = anyone who routes traffic TO us (above us). **Client** = anyone we send traffic to (below us). Used everywhere on screen; never “vendor” or “customer” in UI. Code still has `wholesale.Customer` (a Supplier) and `wholesale.Vendor` (a Client); do not “fix” model names without a migration plan.
- A Client is either a **numbers Client** (only gets traffic for DIDs allocated to it) or a **Wholesale route** (LCR termination). `Account.client_kind` = numbers / route / both (PR 97). Never mix these product lines; wholesale Supplier traffic can still land on our own DIDs.
- **Money in / Money out** instead of revenue/cost/charged labels.
- **Full stream**: a Supplier sends a whole country’s traffic on one bind; we keep what lands on our numbers and **send back** the rest with the reply code that Supplier asked for, so they reroute. Jaden says this is how most Suppliers send.
- **Portal** = one business’s private space on the switch (white-label).
- **Own use** billing groups: Money in, never Money out.

### 2.3 Operational model of the first implementation (KonektaTel)

KonektaTel holds phone-number ranges (DIDs/DDIs). Suppliers send SMS and calls to those numbers and pay per unit; KonektaTel allocates numbers to Clients and pays them per unit. The margin between the two is the business. Revenue share on some destinations is quoted in EUR (example: Egypt \~€3; the unit was never confirmed). Traffic is largely OTP/A2P. Jaden states route test traffic from apps is normal industry testing billed upstream; this is settled (section 5).

KonektaTel also wants to carry wholesale traffic (A2P SMS termination, voice carry-on) and to sell portals to other carriers.

### 2.4 Live carriers on the Konektatel portal (as of 17-18 Dec)

| Partner | Side | How connected | Status |
| --- | --- | --- | --- |
| Core Telecom | Supplier (numbers) | They bind to our SMPP server | Bound. In Dec they pushed outbound A2P traffic into a numbers bind; now refused with 0x0B. Also the first sales target. |
| MMD | Supplier, full stream (Egypt tests) | They bind to us | Bound since 15 Dec. Send-back code 0x0B (“Route failed” on their side). No delivery receipts wanted. |
| Dream SMS | Client (numbers) | We bind out to their SMSC and push submit\_sm (PR 48) | Bound. Has no real numbers yet; waiting on Jaden for range and rate. |
| Febo | Supplier | We bind out to their server; their MO comes in through Jasmin | Bound since 17 Dec. No real SMS seen yet. Legal name and billing email missing. |
| “ZZ TEST” accounts | Test | Various | Test data on live; cleanup outstanding. |

IPs, logins and passwords are on the server and in project memory, deliberately not here.

### 2.5 Commercial workflows

1. **Interconnect onboarding:** one-page fillable PDF/Word interconnect forms (Supplier and Client) collect bind details and billing/technical contacts; a CLI reader (`scripts/interconnect/`) turns a returned form into an Import workbook. Known flaw: the Supplier form gives every Supplier the same login name, but SMPP usernames are unique platform-wide.
2. **Rates:** per-account rate cards (versions, publish with start date, Excel/PDF export in Jaden’s template) for numbers traffic; separate Outbound SMS sell/buy rates for wholesale, with no effective dates.
3. **Billing:** invoices (to those who pay us) and statements (to those we pay), weekly or monthly by payment terms, cut in each account’s billing time zone, emailed automatically when email is configured. Invoices page tracks paid date.
4. **Reconciliation:** Financials > Check a bill compares a partner’s bill/CDRs or old-platform records with ours.
5. **Margins:** SMS and voice margins per route, folded away and opt-in, because carriers run some routes at a loss on purpose.
6. **Sales:** 10-minute demo calls, LinkedIn automation, cold email from Jaden’s contacts, founding-partner offer. Content not yet scripted.

### 2.6 External dependencies

| Dependency | Used for | Status |
| --- | --- | --- |
| OVHcloud VPS-3, Canada East (Beauharnois) | Hosts live and the test copy | Live since 2 Dec. UK region was preferred but sold out. |
| Carriers’ SMPP/SIP systems | All traffic | See 2.4. |
| Jasmin SMS Gateway 0.11 (+ Redis, RabbitMQ) | Binds we make OUT to Suppliers’ SMSCs (MO in) | Running. Jasmin acks SMS itself, so per-Supplier send-back is impossible on this path. |
| FreeSWITCH 1.10.12 | Voice | Running on live; SIP/RTP closed in the firewall until a real voice carrier exists. |
| Anthropic API | AI help, import mapping | Jaden’s own key on test and live (expires \~14 Jan 2027). Default plan Haiku 5.5. |
| Telegram Bot API | Alerts, per-login AI chat, 08:00 briefing | Built; no bot token on live yet, so alerts reach nobody. |
| Email provider | Invoices, invites, resets, alerts | Off on live. Waits for Jaden to buy a domain. Bottom priority. |
| OVH Object Storage | Off-server backups | Not set up; Jaden must create a Public Cloud project and keys. |
| GitHub Actions | CI | Running on every PR. |
| Jaden’s Mac (Remote Control) | Only route to the server for Claude | See section 4.10. |

## 3. Functional understanding

Status key: **Implemented** = merged and deployed to live (through PR 109). **Partial** = built but with a known gap, off by default, or never exercised by real traffic. **Planned** = Jaden asked for it, not built. **Proposed** = Claude suggested it, no decision. Feature status is from PR notes unless marked verified; “works with real carriers” is only claimed where a live carrier has used it.

### 3.1 Tenancy, logins and admin

| Feature | Status | What it does and why | Depends on / limits / plans |
| --- | --- | --- | --- |
| Portals (multi-tenant) | Implemented | Each business gets an empty, isolated portal; one shared deployment. Jaden’s own business is an ordinary portal. | `core/tenancy.py` TenantOwned (verified file exists). Shared across portals: SMPP usernames, phone numbers, countries, currencies, payment terms, networks. |
| Roles | Implemented | Platform admin (superuser, TOTP 2FA); portal owner; team member with ticked sections (Customers, Numbers, SMS, Voice, Wholesale, Money) and view-only or can-change; client login for one account; sender view for outbound-only senders (`/my/sent/`). | Clients cannot create their own sub-logins. Clients cannot edit their own webhook. |
| Sign-in | Implemented | Username or email; session hours; optional 2FA for owners (`REQUIRE_2FA_ROLES`, verified in `.env.example`). Terms page with recorded “I agree” on first login. | API-only customers never see Terms; sign at onboarding. |
| Master admin | Implemented | Overview, Portals, All binds, Errors, Runbook, Email test, Lists (currencies, payment terms, networks), per-portal traffic and money, AI bill per portal. Never SMS text or phone numbers. | README contradicts this on money (section 5, Conflicts). No live platform admin login was recorded as created. |
| Activity log | Implemented | Before/after per field for changes (`/settings/activity/`). |  |

### 3.2 Connections (binds)

| Feature | Status | What it does and why | Depends on / limits / plans |
| --- | --- | --- | --- |
| SMPP server (they bind to us, port 2775) | Implemented, real carriers | Own asyncio SMPP server, `SMPP_WORKERS=4` processes (verified in settings). Supplier logins submit; Client logins receive deliver\_sm. Lockout after 10 failed binds in 10 min; max sessions per login. | Login names max 16 chars, passwords max 8 (SMPP). Unknown-username refusals only appear in container logs, which reset on recreate. |
| IP lock on port 2775 | Partial (off) | `SMPP_ONLY_KNOWN_IPS` accepts only IPs listed on a portal login. Docker publishes 2775 past ufw, so this is the real lock. | Off on live until Jaden types the go-ahead. |
| SMSC binds we make OUT to a Supplier | Implemented (Febo) | Through Jasmin; MO posted to `/ingest/jasmin/`. | Jasmin acks first, so no send-back codes. Jasmin had no connectors on live until PR 102 (17 Dec). |
| Client SMSC (we bind out and push submit\_sm) | Implemented (Dream) | `sms/client_push.py` in the smpp process. | **Verified by Codex at `e30d45e` (#112): still discarded on the numbers path.** Incoming deliver\_sm is acknowledged and its payload ignored (`sms/client_push.py` L184-222); a successful submit\_sm\_resp for every part marks the SMS forwarded, and if the Supplier asked for receipts it gets DELIVRD from that, which a later negative receipt can't change. Wholesale has its own receipt handler. **Decided by Jaden (18 Dec): this is intended.** The Supplier gets DELIVRD as soon as the Client accepts the SMS (submit\_sm\_resp OK); a Client rejection goes back up as rejected; failed is failed. Don't change it. |
| HTTP in / HTTP endpoints out | Implemented | Supplier HTTP API `/api/sms/inbound/`; Client HTTP endpoints with configurable params; `worker` forwards with back-off. | Numbers HTTP and wholesale HTTP (`/api/wholesale/send`) are still separate endpoints. |
| Bind status, history, alerts | Implemented | Status every minute; BindEvent history; Needs attention box shows only real problems. | Alerts reach nobody on live (no email, no Telegram bot). |
| PCAP capture | Implemented | Capture a bind’s traffic 1-10 min, plain verdict (their side / our side / settings mismatch), `.pcap` download, passwords and text masked, deleted after 24 h. | `capture` compose service. |
| Send test SMS / Place test call | Implemented | On one exact Client connection, with real codes and a record. |  |
| check\_connection / preflight | Implemented | `check_connection` is read-only and safe on live. `preflight` runs \~99 checks with pretend carriers (test/local and CI only). | Lessons file `docs/connection-lessons.md` (verified, 19 entries) must get an entry for every new carrier incident. |

### 3.3 Numbers traffic (SMS and voice on our DIDs)

| Feature | Status | What it does and why | Depends on / limits / plans |
| --- | --- | --- | --- |
| Numbers inventory, billing groups, allocation | Implemented | Numbers uploaded once (SMS, voice or both); grouped by Supplier billing group (rate in); allocated per channel to Clients (rate out). | `Number.number` unique platform-wide (cross-portal clash risk). Day/evening/weekend time bands hidden (never billed). |
| Stream split | Implemented | `sms/streams.py`: if the number is ours, it is numbers traffic; if not and `sms_onward` is on, carry it as wholesale; else send back. Supplier traffic page with stream filters. | `sms_onward` off by default. **Depends on the entry point (Codex, #112):** on SMPP a login with the wholesale role carries numbers we don't hold even with `sms_onward` off; test binds skip real numbers; HTTP numbers and Jasmin call `receive` directly, and Jasmin gets an acknowledgement even for a number we don't hold. The separate HTTP wholesale route ends in a slash (`switch/urls.py` L129). |
| Send-back codes per Supplier | Implemented, real carrier (MMD) | SMPP (default 0x0B), HTTP and SIP codes chosen per Supplier; option to send back undeliverable too; optional per-SMS record, otherwise daily counts in SentBack. Grey “Rejected” pill, not an error. | Not possible on the Jasmin path. |
| Long SMS, Unicode, receipts | Implemented | Parts joined (`sms/parts.py`); GSM-7 and UCS-2 handled; optional receipts back to Suppliers (`send_receipts`, off); expiry after 24 h with EXPIRED receipt. | MMD wants no receipts. |
| Rate cards | Implemented | Per account, per side, per channel (SMS/voice), versioned; fallback when the billing group has no rate. | No automatic apply job; “in use” = latest published with a passed date. |
| Voice on DIDs | Partial | FreeSWITCH asks `/api/voice/dialplan/` (voiceapi service) per call; routes to the allocated Client’s termination IPs; refusals with real SIP codes; CDRs billed per increment. | SIP 5060 and RTP 16384-32767 closed on live; no real voice carrier yet. Only tested in CI and on the test copy. |
| IVRs and voicemail | Partial | Per-number menus, TTS via flite, key options, voicemail pages. | Same: never used by a real caller. |

### 3.4 Wholesale traffic

| Feature | Status | What it does and why | Depends on / limits / plans |
| --- | --- | --- | --- |
| Wholesale A2P SMS | Implemented, simulator-tested | Senders submit to any number; `wholesale/engine.py` prices, applies optional caps and credit; `wholesale_router` picks Client routes by cost and delivery stats with failover; receipts mapped back under our ID. Optional per-Supplier retry on no answer (default: don’t resend, honest UNKNOWN). | Never invent DLRs. Outbound sell/buy rates have no effective dates or history; a missing rate refuses with 0x0B. No HLR/MNP, no per-Client tech prefix/CLI handling. No Client-side reconciliation statement. Only ZZ TEST is a wholesale route on live. |
| Voice carry-on (A-Z termination) | Partial | `voice/onward.py`: up to 4 Clients, cheapest first, continue on failure, final 503; per-Supplier CPS and allow-loss options. | Proven with real SIP in CI only. No voice rate decks with dates. No G.729. |
| Handset replies | Implemented | Replies to wholesale SMS reach the sender (reply\_url). |  |
| Optional limits | Implemented (all off) | Credit off/prepaid/limit, message caps, spend caps, blocked countries, IP locks, notification webhooks. | Nothing on by default, by decision. |

### 3.5 Money and reporting

| Feature | Status | What it does and why | Depends on / limits / plans |
| --- | --- | --- | --- |
| SMS/call records, stats | Implemented | Status word (Accepted / Rejected / Routed) plus a real code column; full standard code lists in `core/codes.py` (SMPP, DLR stat, MAP, SIP, HTTP, Q.850); `/codes/` reference. | Every list must be the complete standard (Jaden’s rule). |
| Invoices and statements | Implemented | Per payment terms; billing time zone per account (default UTC); VAT per portal/account; wholesale on statements; Invoices page with paid date. | Not emailed on live (email off); waits and sends once on. |
| Margins (SMS and voice) | Implemented | Per route Supplier > country > Client; What-if; never converts currencies. Folded away by design. |  |
| Check a bill | Implemented | Compare a partner’s bill or CDRs, or old-platform records, with ours. | Differences cannot be saved as disputes. |
| Dashboard, search, date ranges | Implemented | Command-centre dashboard, money wave, donut, global search, custom date range on every period page. | Top lists count main currency only; outbound-only portals get an inbound-centric dashboard. |
| Record retention | Implemented | `keep_records_months` per portal (default 12), monthly totals kept, invoices frozen. |  |

### 3.6 AI, automation and integration

| Feature | Status | What it does and why | Depends on / limits / plans |
| --- | --- | --- | --- |
| AI help (Ask anything box) | Implemented, on for Konektatel | Anthropic Messages API with read-only look-ups scoped to the login; prepares changes that a human confirms (ChangeRequest, 24 h expiry, undo, logged). Plans Basic (Haiku 5.5, default), Standard (Sonnet), Premium (Opus); usage recorded per portal for billing pass-through. | Jaden’s rule: AI optional, platform must work without it. Routing changes only with per-portal opt-in (`ai_routing_changes`, on for Test portal only), propose + confirm. Never put per-turn values in the system prompt (broke thinking-block replay once). |
| Claude connector (remote MCP) | Implemented (on test; status on live **unverified**) | `/mcp` with OAuth 2.1 (DCR, PKCE), per-login, numbers masked and SMS text hidden by default, read-only modes, prepare/confirm. | Same login can prepare and confirm; no `/mcp` rate limit; connector default ON; connector can change prices through import while AI help cannot (policy mismatch). |
| Telegram agent | Partial | Per-login chat, read-only AI, 08:00 briefing, alerts. | No bot token on live. WhatsApp explicitly not wanted. |
| Import data (migration) | Implemented | Excel template (9 sheets) or raw old-platform exports incl. .xls, .docx tables, Numbers, .ods; AI maps columns; dry run in a rolled-back transaction; imported connections start switched off. | No voice IPs, bank details. Crawler for old platforms: idea only. Paid migration service: proposed, not productised. |
| Setup REST API | **Conflict**: notes say built; PR #65 is still open and unmerged | `/api/v1/` keys, resources, check-only, all-or-nothing writes. | Verified: no `setupapi` app on `main`. Needs a rebase decision. |
| Platform knowledge file | Implemented | `docs/platform-knowledge.md` is the AI’s instructions; keep in sync with behaviour. | Contains outdated wording (Due In/Out). |

### 3.7 Operations

| Feature | Status | Notes |
| --- | --- | --- |
| Environments | Implemented | `APP_ENV` production / staging / local; non-production blocks outbound connections except allowed hosts and redirects email; yellow TEST stripe. |
| Deploy script | Implemented | `scripts/deploy.sh` supports test and live deploys, with backups, health checks and explicit `--rollback` for older live commits. |
| Nightly backups | Partial | `backup` service and weekly restore test exist; backups stay on the same server until OVH Object Storage keys exist. Jaden wants 90 days kept. |
| Runbook | Implemented | Source `core/runbook.py`, generated `docs/RUNBOOK.md` (verified), test fails on drift. |
| Load test | Implemented | `manage.py load_test` on test/local only. |

## 4. Technical understanding

### 4.1 Stack (verified at `8794fab`)

- Python, **Django 5.1.4**, server-rendered templates (no separate frontend, no SPA), WhiteNoise for static files.
- **PostgreSQL 16** (psycopg 3.2.3), in docker compose on the same server.
- **gunicorn** (web: gthread, `WEB_WORKERS` 3 x `WEB_THREADS` 4; voiceapi: 4 workers, 10 s timeout).
- **Jasmin 0.11** with Redis and RabbitMQ, only for binds we make out to Suppliers.
- **FreeSWITCH 1.10.12** (Alpine package, host network), driven by `mod_xml_curl` and `mod_json_cdr`.
- Own asyncio SMPP server (`sms/smpp_server.py`) and own asyncio SMPP client for wholesale routes (`wholesale/router.py`). `smpplib` is used in tests only.
- `anthropic==2.16.0` SDK called directly from `assistant/engine.py` and `imports/ai.py` (no provider adapter, per the AI audit).
- openpyxl, xlrd, numbers-parser, pypdf, reportlab for import/export and interconnect forms; qrcode for TOTP.
- Caddy on the host for TLS in front of 127.0.0.1:8000 (from server notes).

### 4.2 Django apps (verified `INSTALLED_APPS`)

| App | Responsibility (from PR notes) |
| --- | --- |
| `core` | Tenancy, access/roles, codes, audit log, retention, environment guard, hot cache, DB pool, back-off, params/validators, runbook, Terms, platform stats |
| `crm` | Accounts (Supplier/Client), SMPP users, SMSCs, HTTP users/endpoints, billing groups, payment terms, documents (invoices/statements), statements loop |
| `inventory` | Numbers, allocations, rate cards, networks seed |
| `sms` | Messages, streams, parts, expiry, SentBack, SMPP server, Jasmin sync and ingest, forwarding, preflight, smoke test, pretend carrier |
| `voice` | Calls/CDRs, dialplan, routing, onward (carry-on), IVRs, voicemail, voice margins |
| `wholesale` | Customer (=Supplier), Vendor (=Client route), sell/buy rates, route plans/entries, engine, router, replies, usage, sender views, load test |
| `monitor` | BindEvent, ServiceBeat, SystemEvent, alerts |
| `assistant` | AI help conversations, change requests, AI usage, Telegram |
| `connector` | MCP endpoint and OAuth |
| `imports` | Import engine, AI column mapping, import batches |
| `reconcile` | Check a bill |
| `routetests` | Test SMS / test call |
| `captures` | PCAP capture agent and results |
| `emails` | Single sender, EmailLog |

No `setupapi` app exists on `main` (verified), despite notes describing one (PR #65 open).

### 4.3 Runtime services (verified `docker-compose.yml`)

| Service | Runs | Notes |
| --- | --- | --- |
| `db` | PostgreSQL | volume `pgdata` |
| `web` | migrate, seed\_lookups, seed\_networks, gunicorn | Only service that migrates; the others `wait_for_migrations` |
| `voiceapi` | gunicorn for FreeSWITCH call setup | Port `1${WEB_PORT}` per notes (18000 live / 18001 test) |
| `smpp` | `smpp_server` | 1 parent + `SMPP_WORKERS` processes |
| `router` | `wholesale_router` | DB work in `WHOLESALE_ROUTER_DB_PROCESSES=4` processes (PR 109); notes say run one copy only |
| `worker` | `forward_pending --loop` | HTTP delivery to Clients; also once-a-minute expiry |
| `assistant` | `run_assistant --loop` | AI chats, Telegram polling, briefings |
| `statements` | `send_statements --loop` | Invoices/statements, retention clearing |
| `bindstatus` | `sync_jasmin --status` every 60 s | Pushes config to Jasmin, reads bind state |
| `alerts` | `check_alerts --loop` | Binds, service heartbeats, queues, disk |
| `capture` | `captures.agent` | Packet capture |
| `backup` | nightly dump, optional rclone off-server |  |
| `freeswitch`, `jasmin`, `redis`, `rabbitmq` | third-party |  |

Live ran 16 services after PR 95 (per deploy notes).

### 4.4 Data model and key relationships (from PR notes, not schema-verified)

- `core.Tenant` is the portal. Every business model subclasses `TenantOwned` (non-null tenant FK; the filter is applied when SQL compiles; no portal selected means queries raise; cross-portal saves raise). A Dec 11 fix made bulk deletes portal-scoped too. **Rule:** any new model must subclass TenantOwned, and any new bulk write path needs a cross-portal test.
- `crm.Account` is a company, Supplier and/or Client, with `client_kind`, send-back settings, `sms_onward`, `send_receipts`, `billing_time_zone`, `vat_rate`. Connections hang off it: `SmppUser` (username unique platform-wide), `Smsc`, HTTP users, HTTP endpoints.
- `inventory.BillingGroup` and its rates (`inventory/models.py` L20-89; corrected by Codex, it is not in crm) (a Supplier’s group of numbers, rate in, terms, `own_use`) contains `inventory.Number` (unique platform-wide); allocations link numbers to Client accounts per channel with rate out.
- `inventory.RateCard` / `RateCardLine` per account, side and channel.
- `sms.Message` carries `supplier_code`, `client_code`, outcome; `sms.SentBack` holds daily counts per day/country/code.
- `voice.Call` with `sip_code`, `country`; `voice.Ivr`, `IvrOption`, `Voicemail`.
- `wholesale.Customer`, `Vendor`, `VendorBind`, `SellRate`, `BuyRate`, route plans and entries, `Reply`, `CustomerUsage` (running totals for caps). Networks and their prefixes also live in wholesale (`wholesale/models.py` L29-56, seeded by `wholesale/.../seed_networks.py`).
- `core.ServiceBeat` and `core.SystemEvent` (`core/models.py` L265-285); `monitor.BindEvent` (`monitor/models.py` L141).
- `crm.Document` (invoices/statements, paid date), `crm.RecordTotal` (kept after retention).
- Migration counts per app at `8794fab` (verified): core 14, crm 26, inventory 9, sms 13, voice 9, wholesale 13, monitor 7, assistant 4, captures 2, imports 2, connector 1, routetests 1, reconcile 1, emails 1.

### 4.5 Processing flows (from PR notes and README)

**Numbers SMS:** Supplier submits on a bind to us, through Jasmin from a bind we made, or over HTTP. `sms/streams.py` checks the number. Ours: record a Message priced from the billing group (else rate card), find the allocation, check block rules, deliver by the Client’s bind to us (deliver\_sm), Client SMSC (submit\_sm via `client_push`), or HTTP endpoint (`worker`). Not ours: carry on as wholesale if `sms_onward`, else answer the Supplier’s send-back code.

**Wholesale SMS:** submit, then `wholesale/engine.accept` (rates, caps, credit), then `wholesale_router` picks candidates by cost and delivery stats with fair queuing per Supplier (`core/backoff.fair`), retries/failover on SMPP errors, maps receipts back. UNKNOWN after 72 h with no receipt. Hot config cached 5 s (`core/hotcache.py`); money is never cached.

**Voice:** FreeSWITCH asks voiceapi `/api/voice/dialplan/` per call. Authorise by origination IP and number, then bridge to the allocated Client, an IVR context, or carry-on routes. If the app is silent for over 4 s, a static dialplan returns 503. CDRs post to `/ingest/freeswitch/` (A-leg only; failed posts retried from a volume).

### 4.6 APIs and integrations

- Inbound: `/api/sms/inbound/` (numbers), `/api/wholesale/send` (wholesale), `/ingest/jasmin/` (token), `/ingest/freeswitch/`, `/api/voice/dialplan/`, `/api/voice/route/`, `/health/`, `/health/status/` (200 all running / 503). `/health/deploy/` checks database and migrations for deployment readiness.
- `/mcp` with OAuth for the Claude connector.
- Outbound: Anthropic API, Telegram Bot API, email provider (Postmark/Resend/SMTP/off via `.env`), notification webhooks (bind.up/down, limit.reached, balance.low).
- Setup REST API `/api/v1/`: only on unmerged PR #65.

### 4.7 Authentication and permissions

Django auth with Argon2; platform admin must use TOTP. Access is by role and ticked sections (`core.access`, `see.<section>` and `can_change` in templates; `core/templatetags/guide.py` AREAS map for new page prefixes). Machine endpoints use tokens/keys. SMPP auth by username, password and optional IP list. Django’s raw `/admin/` is off in production (`DJANGO_ADMIN=0`). Bind passwords are not encrypted at rest; Jaden dropped that work (“logins are protection enough”).

### 4.8 Billing logic

- Per-SMS and per-call rates in and out, from the billing group, else the rate card; voice billed per increment.
- Dated voice prices exist (Codex, #112): carried-on calls use published Calls rate cards on both sides (`voice/onward.py` L75-100). Rate-card lookups near the current time are cached 30 s, so a price can carry across an effective date for up to 30 s (`inventory/ratecards.py` L64-89). Wholesale SMS sell prices have their own cache, normally 5 s (`HOT_CACHE_SECONDS`). The credit check re-reads the locked balance, so money itself is never cached.
- Currencies: \~150 loaded; each portal and account has one; amounts are never converted. Statements separate totals by currency, suffix currencies other than the account currency, and freeze sent amounts. Legacy mixed-currency sent periods are not billed again (#118).
- Carried-on voice is missing from Supplier invoices and monthly kept totals (issue #119): those calls have no inventory number and the Supplier queries require one.
- Payment terms: weekly or monthly cycle plus pay-within days; due date = period end + interval. Documents cut in the account’s billing time zone.
- Wholesale billing basis per Supplier: on Client accept (default) or delivered-only. Prepaid/credit options off by default for new accounts.
- AI usage recorded per call (`assistant.AiUsage`) with optional markup; no automatic portal invoicing.
- No platform fee charged to portals yet.

### 4.9 Testing and quality (verified)

- `python manage.py test tests` (85 files, \~811 test functions by grep). GitHub Actions jobs: full suite on PostgreSQL 16 plus `makemigrations --check`; crawl job (`@tag("crawl")`, every page as every login plus portal isolation); image build and settings start; voice job with real SIP calls (`scripts/voice-test-call.sh`) and SMS end to end over real SMPP; preflight job with Jasmin against pretend carriers.
- `manage.py smoke_test` (9 SMS checks), `preflight`, `load_test`, `check_connection`.
- Known flakiness: an EndToEnd failover test using real sockets (noted 3 Dec).
- Local Docker cannot build the FreeSWITCH image in Claude’s sandbox; real SIP tests run only in GitHub.

### 4.10 Infrastructure and deployment

- Server: OVHcloud VPS-3, Ubuntu, host `vps-ace8eca2.vps.ovh.ca`. Live in `/opt/switch` behind Caddy on 443; test copy in `/opt/switch-test` (own DB, own Jasmin, fake data, `:8443` and an sslip.io alias, SMPP on 127.0.0.1:2776). ufw allows 22/80/443/2775 (+8443); SIP/RTP closed.
- SSH is key-only. Claude’s cloud sandbox cannot SSH; every server action goes through a Remote Control session on Jaden’s Mac using the `switch` host alias. Jaden’s Mac refuses live actions without his typed go-ahead in that thread.
- Deploy: merge to `main`, then follow the test and live process in `docs/environments.md`. Live deploys back up the database first and check `/health/deploy/` and core services. Older live commits require `--rollback`. Stuck queues produce warnings. Deploys are logged in `~/deploys.log`.
- Measured capacity: before PR 109, \~33-35 msg/s end to end on the test copy (router bound). After PR 109, local 4-core runs reached 100/s on one bind and 200/s over 3 binds. **Not yet measured on the server** (status of the test-copy load test after the 18 Dec deploy is unknown). Target: \~20M/month, \~8/s average and \~40/s peaks.

## 5. Previous decisions and discussions

These are settled unless new technical evidence justifies reopening them. When Codex disagrees, bring the evidence to Claude and Jaden as a written recommendation; do not change behaviour in a PR first.

### 5.1 Architecture and hosting

| Decision | Date | Reasoning | Rejected alternatives |
| --- | --- | --- | --- |
| Django + PostgreSQL + Jasmin, docker compose, one repo | 12 Nov | Fast to build server-rendered admin screens; Jasmin is mature open-source SMPP | Splitting backend/frontend repos (no separate frontend exists) |
| Own asyncio SMPP server and wholesale client instead of Jasmin for most paths | Nov | Needed per-Supplier reply codes, receipts mapping and send-back that Jasmin cannot do (it acks first) | Jasmin everywhere |
| OVHcloud VPS, one server for now | 2-3 Dec | Fixed public IP and port 2775 that carriers whitelist; cheap | **Railway** (no static inbound IP, random TCP proxy port, no 2775). **Hetzner** (prices up 113-173% in Jun 2026, sold out). UK region sold out, Canada chosen; move to London later if it frees up |
| Keep PostgreSQL on the VPS | 3 Dec | Wholesale SMS needs \~42 DB round trips per message; +2 ms RTT took intake from 46 to 14 msg/s in a test | **Supabase**: adds latency and an outside failure point; Auth/RLS would duplicate Django logins and TenantOwned |
| Test copy on the same server | 3 Dec | Free | Separate staging VPS (recommended by Claude); revisit when real customer traffic starts |
| Multi-tenant, one shared deployment | 27 Nov | Sell portals cheaply; Jaden’s own business is just a portal | Single-tenant per buyer (cost model assumed it earlier) |
| Scale by processes, not threads | 14-17 Dec | Thread pool for SMPP DB calls gave no gain (GIL); several processes did | Thread pool |
| FreeSWITCH as the call switch | 6 Dec | Jaden confirmed a real call switch is required |  |
| Standby server later, both IPs whitelisted by carriers | 3 Dec | Simple failover carriers accept |  |

### 5.2 Product rules (firm, from Jaden)

1. **Every field, dropdown option, checkbox, button, header and key has a short plain-English explanation.** No raw codes in dropdowns (TON: Auto/International/National/Alphanumeric). Sensible defaults (Transceiver on).
2. **Reference lists are complete standards**, never samples (all 245 countries, \~150 currencies, full SMPP/SIP/Q.850/MAP/HTTP lists, 2,285 MCC-MNC networks). Triggered by finding only 38 countries loaded.
3. **Real telecom codes** at every hop, never invented words like “forwarded”. The Status column shows a plain word plus a separate real code column (PR 89 replaced code-only, which Jaden found too complicated).
4. **Never fake delivery receipts** on real traffic. Jaden once asked for “set 90/95% to delivered”; it was declined. Alternatives offered: test-mode binds, quality-based failover, contractual guarantees from real receipts.
5. **Supplier/Client naming**, **Money in/Money out** wording (section 2.2).
6. **Limits and fraud controls are optional and off by default.** Switch is the middle man; fraud is the customer’s responsibility.
7. **Do not raise UK/EU law, compliance, KYC/AUP, fraud or “grey traffic”.** Jaden (11 and 14 Dec, firm): this is a feasibility build; app route-testing traffic is normal and billed upstream. Liability is handled by Terms with a low-key prohibited-content clause that users accept once.
8. **Margins are opt-in and folded away**, neutral wording (“below cost”), never pushed on login; carriers run some routes at a loss deliberately.
9. **Desktop first.** Phone gets core things only, later.
10. **UI changes come from the design skills Jaden named** (UI UX Pro Max, Unslop), not invented styling. Look picked: Harbour (light) and Midnight colourways; boxed tabs; numbered form sections. Plain system fonts. Hardening sprint since 17 Dec: **no new screens**.
11. **Everyone sees every SMS relevant to them**, including small senders (sender view built).
12. **AI is optional**; the platform must work fully without any AI provider. AI may diagnose and fix easy bind problems; routing changes only when the portal opted in, as a proposal with before/after money, confirm and undo. Messages from clients or suppliers (email, WhatsApp) can only draft a change; a portal user confirms.
13. **Platform admin sees health, traffic counts and money per portal, never SMS text or phone numbers** (PR 21, replacing “health only”).
14. **Send-back code is whatever each Supplier asks for**; default SMPP 0x0B. 503 is for SIP. (Jaden forced 0x1F7 for MMD, then said “that was my fault”; MMD is on 0x0B.) Don’t re-argue codes with him.
15. **Numbers Clients and Wholesale routes are separate product lines.**
16. **Record retention:** 12 months detailed, then monthly totals and invoices; per-portal setting. **Backups:** \~90 days off-server, cost priced into portal charges.
17. Telegram yes, WhatsApp no, for the agent.

### 5.3 Process decisions

- **Merging:** Claude may squash-merge PRs whose full test suite passes, without asking (27 Nov). Before merging, the branch must not be behind `main`; merge `main` in, run `makemigrations --check` and tests, let CI rerun. Reason: PRs 30 and 31 both added `crm 0009` and broke migrations (fixed by a merge migration in PR 32).
- **Deploying:** policy has moved. 2 Dec: batch, don’t deploy each change. 3 Dec: test first. 15 Dec: “Every change, I want to push it to live” and test-first no longer required. 17 Dec: “push everything to live, we don’t need to wait”. Constant rule: **live needs Jaden’s typed go-ahead per batch**; test copy changes can be made freely.
- **Business decisions go to Jaden; technical ones don’t.** He does not want to review code.

### 5.4 Settled problems and how they were solved

The full incident list is `docs/connection-lessons.md` (19 entries). Highlights: Supplier SMS for numbers we don’t hold were acked 0x00 and dropped (now refused); UCS-2 garbling; 8-character SMPP password limit; Supplier bound with the login we had asked them to create for us; Jasmin URL regex refused `http://web:8000`, so no Jasmin connectors ever existed on live until 17 Dec (alias `switchapp.internal`); one failure stopping a whole loop (isolation fixes in PRs 103-107); one Client’s backlog starving others (fair queuing); router could route a customer without a plan to another portal’s Client (fixed in PR 109); duplicate receipts under overload.

Root causes Claude has already told Jaden: the product was built screen by screen rather than by walking each carrier flow end to end, and the test copy cannot reach real carriers, so bind-out types first ran on live. Preflight with pretend carriers is the answer to the second.

### 5.5 Conflicts in the sources

| Topic | Source A | Source B | Note |
| --- | --- | --- | --- |
| Setup REST API | Memory: “Built in PR 65” | GitHub: PR #65 open, unmerged; no `setupapi` app on `main` | Needs rebase or close decision. Jaden approved building it (15 Dec). |
| Platform admin and money | README: admin sees “health only, never a portal’s SMS, numbers or money” | PR 21 and `core/platform_stats.py`: admin sees Money in/out and margin per portal | Code and Jaden’s decision win; README is stale. |
| Deploy flow | README and `docs/environments.md`: local, test, then live, “never straight onto the live switch” | Jaden 15-17 Dec: push everything live; test and live deployed together | Docs describe the original policy. |
| Wording | `docs/platform-knowledge.md`: “Due In / Due Out”, Supplier = sells numbers | Jaden: Money in/out; Supplier = sends traffic to us | The AI reads this file, so stale wording reaches users. |
| Capacity | 25/s, then 33-35/s measured on the test copy | 100-200/s locally after PR 109 | Server figure after PR 109 not measured. |
| Client SMSC receipts | Audit 16 Dec: receipts from Dream dropped | PRs 94/105 touched receipts | Codex verified 18 Dec (#112): still discarded on the numbers path (see 3.2). |
| PR 39 interconnect Word forms | Memory: Word reader never reached `main` | PR #39 still open | Decide merge or close. |

### 5.6 Undecided or open with Jaden

- Brand name for platform and AI (shortlists: Ruta / Jada / Nyla; earlier Jadeswitch / Junxion / Tollwire). Then set `ASSISTANT_NAME` and rename screens.
- Portal pricing: 0.0002 GBP/SMS floated; Claude critiqued it (about GBP 1k/month at 5M vs flat-fee competitors) and suggested tiers plus a monthly cap. No pick.
- OVH Object Storage keys for off-server backups.
- Domain and email provider (bottom priority).
- Telegram alert bot token on live.
- Turning on the 2775 IP lock (needs every live login to have IPs listed).
- Opening SIP/RTP on live once a voice carrier exists (“open voice on live”).
- Interconnect form login flaw: send each Supplier their own login instead of a shared name.
- Dream: real number range and rate. Febo: legal name and billing email.
- Live platform admin login: none recorded.
- AI automation order (move page rules into services, interconnect upload in portal, route dry-run, dated rate decks, routing as change kinds, diff audit): offered, no pick.
- Per-portal daily AI cap before outside customers; own no-expiry API key.
- Migration crawler for old platforms: idea only.

## 6. Current priorities and outstanding work

Current focus (Jaden, 17 Dec): a **hardening sprint**. No new screens; make every connection type and failure mode work before onboarding anyone. Priority below is Claude’s judgement of importance; no deadlines exist unless stated. Items marked “status unclear” may already be done.

### 6.1 Priority 1: reliability of what already carries traffic

| Item | Why it matters | Status |
| --- | --- | --- |
| Run `preflight` and `load_test` on the test copy at `8794fab` | PRs 105 and 109 changed SMPP intake, router processes and Jasmin handling; only measured locally and in CI | Status unclear after the 18 Dec deploy |
| Alerts reach a human | No email and no Telegram bot on live, so a bind down or a stuck queue is seen by nobody | Waiting on Jaden for a bot token |
| Off-server backups | All backups sit on the same VPS as the database | Waiting on Jaden for OVH Object Storage |
| Single server, test copy beside live | A test-copy load test or bad deploy shares CPU, disk and Docker with live | Accepted for now; revisit before outside customers |
| Jasmin-path send-back | Suppliers we bind out to cannot get a refusal code; their non-ours SMS are acked | Known, not fixed |
| Client SMSC receipts (Dream path) | Receipts may be dropped | Unverified |
| Port 2775 open to all IPs | Lockout exists, IP lock is off | Waiting on Jaden |

### 6.2 Priority 2: carrier-flow gaps that block real business

1. **Voice to a real carrier.** Jaden rates voice as more important than SMS. Needs a DID supplier’s signalling IPs, DIDs pointed at the server, and SIP/RTP opened. Carry-on LCR exists but only CI-tested. Missing: G.729, voice rate decks with dates, voice routing capacity under real CPS.
2. **Outbound rate history.** `SellRate`/`BuyRate` overwrite in place: no effective dates, no history, no rate notices. Carriers expect dated rate changes.
3. **Wholesale essentials** not built: HLR/MNP, per-Client tech prefix and number format, Client-side reconciliation statement, delivery/ASR alerts beyond the screen.
4. **Setup API (PR #65)** is approved by Jaden but unmerged and now far behind `main`.
5. **Business rules live in views**, not services (number checks in `inventory/views.add_numbers`, route logic in `wholesale/views.routes`), so Import, connector and API can skip checks the screens enforce. First item in the AI automation audit.

### 6.3 Priority 3: correctness and hygiene

- Stale docs: README admin section and deploy flow; `docs/platform-knowledge.md` wording (the AI reads it).
- Connector safety: same login prepares and confirms; no `/mcp` rate limit; connector default ON; price-change policy differs between connector and AI help.
- KonektaTel defaults in platform code (`TERMS_COMPANY`).
- Known small bugs: `bindstatus` started\_at stale (cosmetic); `demo_data` cannot fill a second portal (SMPP username clash); dashboard top lists count main currency only; outbound-only portals see an inbound dashboard; clients cannot edit their own webhook; unknown-username SMPP refusals only in logs; bill-check differences cannot be saved as disputes.
- Stray remote branches (`claude/voice-carry-on`, `claude/nightly-backups`) and open PRs #2, #39.
- ZZ TEST accounts on live.

### 6.4 Unresolved architectural questions

- **Standby/failover design** (second server, DB replication, carrier IP whitelisting) has a direction but no design.
- **Where the test copy should live** once real customers exist.
- **Platform-wide uniqueness** of SMPP usernames and phone numbers across portals (clashes for migrations and for two portals holding the same range).
- **Router concurrency model**: notes say “run one copy only”; PR 109 added DB worker processes. Horizontal scaling beyond one host is undesigned.
- **AI provider coupling**: SDK called directly; no adapter, although AI must stay optional.
- **HTTP numbers vs wholesale endpoints** still separate while SMPP was unified (PR 100).
- **Unit of revenue share** (per SMS?) for EUR-quoted destinations.

### 6.5 Risks that need attention

| Risk | Effect | Mitigation today |
| --- | --- | --- |
| Silent outage | No alert path reaches Jaden | `/health/status/` exists for an outside uptime checker; none configured (unverified) |
| Data loss | Disk or VPS loss takes DB and backups together | Nightly local dumps only |
| Deploy collisions | Parallel threads each deploying or adding migrations | One deployer rule; branch-not-behind rule |
| Live-only failure modes | Test copy cannot reach carriers | Preflight pretend carriers; lessons file |
| Anthropic key expiry \~14 Jan 2027 | AI help stops on test and live | Replace with a no-expiry key in its own Console workspace (advised) |
| Key-person dependency | Only Jaden’s Mac can reach the server | Documented; no alternative access path |
| Duplicate or lost traffic under stress | Double sends (#113), stuck receipts (#114), receipts lost on database restart (#120), the expiry race (#115) and failed first queries after restart (#123) have fixes on main. Reconnect delays (#122) were fixed in PR #155 by releasing all claimed receipts on disconnect. | Regression coverage and the CI soak test guard against recurrence. |

## 7. How Codex works with us

### 7.1 Division of responsibilities

| Area | Claude | Codex | Jaden |
| --- | --- | --- | --- |
| Project direction, priorities | Owns | Advises with evidence | Decides |
| Business and product requirements | Captures, challenges, writes down | Asks when unclear | Decides |
| Repository investigation, architecture analysis | Reviews findings | Owns |  |
| Implementation, tests, technical docs | Can still build; coordinates who builds what | Owns assigned work |  |
| Code review | Reviews Codex PRs against product rules and decisions | Reviews Claude PRs on request |  |
| Merging tested PRs | Under Jaden’s standing permission | Only if Jaden extends the same permission | Can merge anything |
| Server and live deploys | Through Jaden’s Mac with his typed go-ahead | None unless Jaden sets up access | Approves every live batch |

### 7.2 Handover mechanics

- **Source of truth:** GitHub (`main`, pull requests, issues) and documents in the repo. Claude cannot see Codex’s local workspace or unpushed branches, and Codex cannot see Claude’s project memory or threads.
- **Work in PRs.** One concern per PR; title in plain English; description says what changed, why, how it was tested, migrations added, and anything needing Jaden. Claude reads PRs and comments there.
- **Use GitHub issues** for findings and proposals that are not yet approved work. Label suggestion: `codex-finding`, `needs-decision`, `bug`, `carrier-flow`.
- **Avoid parallel collisions.** Claude runs several build threads at once. Before starting, check open PRs and recent `main` commits for the same files. Migration numbers clash easily: rebase on `main` and run `makemigrations --check` right before merge.
- **Update the living docs** in the same PR when behaviour changes: `docs/platform-knowledge.md` (AI instructions), `core/runbook.py` then `manage.py runbook --write`, `docs/connection-lessons.md` for any carrier incident.
- **Questions for Jaden** go through Claude, written as a business decision with a recommendation, not a technical question.

### 7.3 Suggested first exchange

1. Codex reads this document, the README and `docs/`, then does read-only discovery.
2. Codex opens one GitHub issue: “Codex discovery report” with corrections to this handover, verified architecture notes, and a ranked list of risks it would fix first.
3. Claude reviews it against product decisions and agrees an ordered work list with Jaden.
4. Codex implements in PRs; Claude reviews; merges follow CI.

## 8. Instructions for Codex

Codex, this section is addressed to you.

**This handover is context, not permission.** It does not authorise you to change the platform, deploy, touch the server, merge, or contact carriers. Start with read-only discovery. Change code only through pull requests on work that Jaden or Claude has assigned.

**Verify everything here against the repository.** Most technical statements come from notes written by the threads that built them. Some are already stale (section 5.5 lists the ones found). If the code and this document disagree, the code is right about what exists; tell us so we can correct the record.

### 8.1 Understand before changing

- How tenancy works: `core/tenancy.py`, `TenantOwned`, how a request selects a portal, and how management commands run across portals (`SWITCH_CLI_ALL_PORTALS`). A tenancy leak is the worst bug this product can have.
- The three traffic paths end to end (section 4.5): `sms/smpp_server.py`, `sms/streams.py`, `sms/client_push.py`, `sms/management/commands/sync_jasmin.py`, `wholesale/engine.py`, `wholesale/router.py`, `voice/dialplan.py`, `voice/onward.py`.
- How config reaches traffic: the 5-second hot cache, Jasmin sync via jCli, FreeSWITCH xml\_curl.
- Money: where each rate comes from, billing basis, currencies never converted, documents and time zones.
- `docs/connection-lessons.md`: real carrier failures and their checks.

### 8.2 Areas needing particular caution

- **Live traffic paths** (SMPP server, router, Jasmin sync, FreeSWITCH dialplan). Real carriers are bound to live. Changes need preflight, the voice job and, where relevant, a load test.
- **Migrations.** Several writers; numbering clashes have broken deploys. Data migrations must be safe on live data and reversible where possible.
- **Reply codes and receipts.** Carriers configure their systems around our exact codes. Never change a default code or receipt behaviour silently.
- **Money.** Rates, billing, invoices. Anything that changes what someone is charged or told is a Jaden decision.
- **Tenant isolation and privacy.** Admin never sees SMS text or numbers; connector masks by default; passwords are write-only.
- **AI boundaries.** Read-only look-ups scoped to the login; changes only as confirmable drafts; routing only with opt-in. Do not put per-turn values in the system prompt.
- **Secrets.** Never commit or print `.env` values, keys or carrier passwords.
- **The environment guard.** Non-production copies must never reach real carriers; don’t widen `OUTBOUND_ALLOW_HOSTS` with a carrier host.

### 8.3 Decisions already made (don’t reopen without evidence)

Django monolith, PostgreSQL on the VPS, OVH, no Supabase or Railway, multi-tenant single deployment, own SMPP server, FreeSWITCH, no faked receipts, optional limits off by default, Supplier/Client and Money in/out wording, complete reference lists, real codes, AI optional and confirm-first, margins opt-in, desktop first, no compliance/fraud lectures, hardening sprint with no new screens. Section 5 has the reasoning.

### 8.4 What to investigate first

1. Whether this document’s “implemented” claims hold, especially Client SMSC receipts, connector status on live, and the Jasmin-path limits.
2. Tenant isolation across every write path, including bulk updates, raw SQL, management commands, the connector, imports, and the background services.
3. Concurrency and failure isolation in `smpp_server`, `wholesale_router` and `forward_pending`: what happens under DB restart, slow Clients, and partial deploys.
4. Where business rules live in views instead of services, and which entry points (Import, connector, API) bypass them.
5. Capacity headroom at 40 msg/s peaks and voice call setup under real CPS, and what blocks a second server.
6. Test coverage gaps against the carrier flows in section 4.5, and the flaky real-socket test.
7. Backup and restore: whether the weekly restore test actually proves recoverability.

Report findings as an issue or a PR description with file and line references, how you verified each one, and a recommendation.

## 9. Files and information Codex will need

**In the repository (read first)**

- `README.md` (note the stale admin and deploy sections), `docs/environments.md`, `docs/RUNBOOK.md`, `docs/connection-lessons.md`, `docs/platform-knowledge.md`, `docs/capacity.md`, `docs/voice-switch.md`, `docs/backups.md`, `docs/route-tests.md`, `docs/email.md`, `docs/ui/`.
- `docker-compose.yml`, `.env.example`, `deploy/staging.env.example`, `scripts/deploy.sh`, `.github/workflows/tests.yml`.
- `core/tenancy.py`, `core/access.py`, `core/codes.py`, `switch/settings.py`.
- Open PRs #65, #39, #2.

**Not in the repository (ask Claude; Jaden holds access)**

- Live server state: running commit, `.env` settings that differ from defaults (never the secrets), service health, disk, recent errors. Only reachable through Jaden’s Mac.
- Carrier specifics: bind settings and agreed codes per Supplier/Client (in the live portal and Claude’s notes).
- Jaden’s rate-card template (`MMD SMS Rate card (Jaden's template).xlsx`) and interconnect forms (project files).
- Planning docs (Claude Docs, may not open for Codex): original rebuild spec, wholesale plan, scaling plan, carrier gap audit (16 Dec), AI automation audit, AI support agent plan, demo playbook, competitor map, cost model. Ask Claude for any you need as a markdown export.

**Information nobody has written down yet (gaps)**

- Who the partner is and what they will own.
- Real traffic volumes on live today.
- Revenue-share unit and agreed rates per carrier.
- Whether an outside uptime monitor exists.
- Whether Codex gets merge permission, GitHub issue labels, and any server access.

## 10. The ten things to understand before technical discovery

1. **The repo is the authority; this document is context.** Several notes are already stale; verify before relying on any claim.
2. **Switch is a multi-tenant carrier platform; KonektaTel is only its first portal.** Nothing KonektaTel-specific should be hardwired.
3. **Real carriers are bound to live right now** (Core, MMD, Dream, Febo). SMPP server, router, Jasmin sync and the dialplan are production paths; changes there need preflight and the voice job.
4. **Tenant isolation is the top invariant.** `TenantOwned` on every business model, portal-scoped bulk writes, cross-portal tests for new write paths.
5. **Three traffic paths, two product lines.** Numbers traffic and wholesale are separate (Clients are numbers Clients or wholesale routes); a Supplier’s one bind carries both, split by `sms/streams.py`.
6. **Exact reply codes and real receipts are commercial contracts.** Per-Supplier send-back codes, no faked DLRs, no silent default changes.
7. **Jaden decides business; he does not review code.** Live deploys need his typed yes. Product rules in section 5.2 are firm, including wording and the no-compliance-lectures rule.
8. **Current phase is hardening, not features.** No new screens; make every connection type and failure mode robust; record every carrier incident in `docs/connection-lessons.md`.
9. **Biggest open risks are operational:** alerts reach nobody, backups are on the same server, test shares the live box, and capacity after PR 109 is unmeasured on the server.
10. **Coordinate through GitHub.** PRs and issues are the only shared view between Claude and Codex; rebase before merge and check migrations, because parallel threads clash.

## Sources

- Repository: github.com/Jxdenr/switch-platform at `8794fab` (18 Dec 2026).
- Claude project memory for the Switch project (notes dated 12 Nov to 18 Dec 2026).
