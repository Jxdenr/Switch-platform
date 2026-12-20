# Number allocations (the womble protocol)

Jaden's process (Dec 2026) for finding which number ranges really get a Supplier's traffic and deliver for a Client.
Code: `womble/` (models, `services.py`), page `/numbers/allocations/`, tests `tests/test_womble.py`.

## Rules
- **Seeds**: the Supplier's SMS in the window (its sent-back sample included when "Keep a record" is on), grouped by
  100k block (every digit but the last 5). Busiest blocks first.
- **Numbers**: in each seed's 100k block, one random free number from every 1,000 (100 per range).
  Never a number the switch (any portal) already holds or an earlier run picked.
- **Different ranges per Client**: a block any run (not cancelled) used is never given to another Client.
- **Client file**: Number, Destination country, Network, SID, Content (digits masked as #). No range columns. A
  Ranges sheet and the email both carry the note: every number is from a different range, test them all.
- **Load**: one billing group per range under the Supplier (rate in from the Supplier's rate card, or the run's),
  numbers allocated to the Client at the run's Money out rate, SMS only.

## Daily run (Jaden, 19 Dec 2026)
Once a day (Settings on the page: Supplier to watch, hour UTC), the switch looks at that Supplier's last 24 hours,
takes every app (sender ID) seen **more than** "Minimum SMS per app" (5) times, finds their busiest new blocks and,
for each Client on the list, builds, loads and allocates "Ranges per Client per day" (30) ranges. Clients with
preferred apps choose first. Jaden: no confirmation needed per run; the files are emailed to the Clients.
Emailing is done by Claude (Connie, from jaden@konektatel.com) using the connector tools `womble_status`,
`womble_client_file` and `womble_mark_emailed`.

## Hits and the 10k block
A hit = an SMS from the run's Supplier to one of its numbers that the run's Client took (status Forwarded).
With "Expand on a hit" on, the whole 10,000 block around the number is allocated to the same Client at the same
rates (skipping held numbers), once per block per Client.

## Where it runs
`womble.services.tick` runs inside the alert checker (`check_alerts --loop`) every 5 minutes: hits first, then the
daily run when due. By hand: `python manage.py womble --portal <name> [--daily-now]`. Numbers loaded by hand before this existed:
`--adopt MMD` records them as loaded runs so their ranges count as used and their hits are tracked.

## Traffic insights (20 Dec 2026)

`/numbers/allocations/insights/` (and the connector tool `womble_insights`, and
`manage.py womble --portal P --insights HOURS [--supplier NAME|all]`) read one window of SMS records
(newest 300k at most) plus the window of the same length just before, and report:

- SMS in per Supplier and out per Client: accepted / sent back (status no_route or a non-OK send-back code) /
  blocked / failed;
- busiest destinations (country + network), 100k ranges (new ones, and **free** ones no Client has yet: the
  next sweep's picks) and numbers seen more than once;
- top apps (sender IDs, case folded) with their share, trend and main destinations;
- destination + app **pairs**: SMS, share of the app, lift (how much more than the app's normal share),
  spread (days, or hours for a window of a day or less), trend, and a label: Strong (10+ SMS, spread over 2+
  days / 3+ hours, and lift ≥ 1.2x or half the app goes there), New, Rising, Steady, Fading, Thin;
- SMS into numbers already given to each Client and how many the Client took;
- SMS by hour (UTC) and a few plain headlines.

Read only: nothing is built, loaded or sent from here.
