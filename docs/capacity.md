# Capacity: how fast the switch goes, and how to check it

Target (Dec 2026): about 20 million SMS a month, which is about 8 a second on average and 40-50 a second at
busy times, plus bursts on top. Measured figures are below; re-run the load test after any change to the SMPP
server, the router or `wholesale/engine.py`.

## The load test

`manage.py load_test` sends real SMPP traffic through this copy, end to end, and refuses to run on live.
It sets up a "Load test" portal with pretend customers and two pretend Clients (routes). The routes are SMSCs
run inside the command: they take every message, answer with their own ID, and send a DELIVRD receipt
1 second later. Nothing leaves the server.

On the test copy:

    cd /opt/switch-test
    docker compose exec -T web python manage.py load_test --rate 45 --seconds 600          # 10 min steady
    docker compose exec -T web python manage.py load_test --rate 45 --burst 150 --seconds 300  # bursts
    docker compose exec -T web python manage.py load_test --rate 60 --slow-customer --slow-never
    docker compose exec -T web python manage.py load_test --rate 60 --slow-route

Locally (smpp_server and wholesale_router running):

    python manage.py load_test --smpp-host 127.0.0.1 --vendor-host 127.0.0.1 --listen 127.0.0.1 --rate 100

Per customer it reports how long our submit_sm_resp took and how long the whole trip took (us, router,
route, receipt back to them). It fails if a healthy customer lost a receipt or 95% of trips took over 10 s.
The router binds to the pretend routes within 30 s (it reloads binds every 30 s).

## What limited it, and what changed (PR "capacity")

| Where | Before | Now |
|---|---|---|
| Router database work | one thread in one process | `WHOLESALE_ROUTER_DB_PROCESSES` (4) processes; links stay in one process |
| Route choice | 4-6 queries per message, every 0.2 s while it waited | worked out once per customer/network per batch, kept 5 s while waiting |
| Receipts from Clients | stored before reading the next PDU on that link | stored in the background (50 at a time per link) |
| Queue order | the 200 oldest from everyone | 500 a round, at most 200 per customer; waiting ones step back 1 s |
| Taking a message (SMPP) | ~20 queries, 16.7 ms | 8 queries, 5 ms (logins, rates, rules, routes kept 5 s: `HOT_CACHE_SECONDS`) |
| Receipts to customers | 50 per bind per second, one connection after another | up to 100 in flight per connection, more fetched at once when more are waiting, each connection on its own task |
| Web | 3 workers | 3 workers x 4 threads, so slow portal pages can't hold up HTTP SMS |

An edit to a rate, rule, route or login reaches live traffic within `HOT_CACHE_SECONDS` (5 s). New network
prefixes are picked up within 5 minutes. Money (credit, caps, balances) is never cached.

## Measured (local, 4 cores, PostgreSQL 16, Dec 17 2026)

| Test | Result |
|---|---|
| 45/s, 3 customers, before | passes; 90/s took only 63/s, 150/s trips 22-40 s |
| 100/s, one customer on one bind | every receipt back, trip p95 2.6 s (was capped near 50/s) |
| 200/s, 3 customers, 40 s | every receipt back, trip p95 2.6 s |
| 45/s with +150/s bursts, 2 min | every receipt back, trip p95 2.3 s |
| 90/s, one customer never answers receipts | other two: trip p95 2.1 s |
| 90/s, one route answers 3 s late | trip p95 2.2 s for everyone |
| Voice call setup (voiceapi, 4 workers) | about 650 call setups a second |

Trips include the pretend route's own 1 s before its receipt. The test server shares its CPU with live, so
expect lower numbers there; measure there before quoting figures to customers.
