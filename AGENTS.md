# AGENTS.md

Rules for AI coding agents (OpenAI Codex, Claude threads) working in this repository. Short on purpose:
the context lives in the docs below.

## Read first

1. `docs/switch-master-handover.md`: what the platform is, how it is built, who decides what.
2. `docs/connection-lessons.md`: every problem a real carrier has hit, and the check that now catches it.
3. `docs/protocols/`: business rules Jaden has decided, one file each. Follow them exactly.
4. `README.md`, then the doc for the area you touch (`docs/voice-switch.md`, `docs/environments.md`, ...).
   Where the README and the handover disagree, the handover is newer; say so in your PR.

## Before you start work

- Claim a GitHub issue first: assign it or comment "taking this", and add your label (`codex` or `claude`).
  Do not start on an area another open issue or PR is already changing. This is how Codex and Claude
  threads avoid editing the same files.
- Anything that changes how the business works (pricing, routing behaviour, what customers see, new
  carrier setups) gets the `needs-business-review` label and waits for Jaden via Claude.
- Carrier and client setups (new Suppliers/Clients, binds, rates) stay with Claude. Lessons from each setup
  are written to `docs/connection-lessons.md` and linked from an issue.

## How to pick up work (the board)

GitHub issues are the shared board. Labels:

| Label | Meaning |
|---|---|
| `codex` / `claude` | who owns it. Codex takes `codex`; `claude` needs Jaden's business knowledge first |
| `status:todo` -> `status:in-progress` -> `status:review` -> `status:done` | where it is |
| `severity:p0` / `p1` / `p2` | p0 = messages, receipts or money lost, or one account hurts another |
| `area:routing` / `smpp` / `voice` / `billing` / `ui` | which part of the switch |
| `needs-business-review` | waits for Jaden's decision via Claude; don't start until the decision is in the issue |
| `stability` | found by the soak test or by breaking things (docs/stability.md) |

**Codex**
0. Every run, first read issue #127 ("Coordinator → Codex instructions") and any new comments on your issues
   and PRs. That is how Claude (and through Claude, Jaden) gives you direction. Every run either claims and
   works on an issue, or posts the exact blocker on #127.
1. Take the open `codex` + `status:todo` issue with the highest severity (p0 before p1 before p2; oldest
   first within one), skipping any labelled `needs-business-review`. One issue at a time.
2. Claim it: comment "taking this", swap `status:todo` for `status:in-progress`.
3. Start from the failing test in the issue. If it's in `tests/test_stability_known.py`, remove its
   `@unittest.expectedFailure` line (and its line in `KNOWN_ISSUES` in `soak_test.py`, if any) in your PR.
4. Open one PR per issue, "Fixes #N" in the body, link it in the issue, set `status:review`. If the change
   touches routing choices, receipts' meaning, money or what customers see, add `needs-business-review` to
   the PR and wait for Claude's review comment.
5. Merge only under the merge rules below; the issue then gets `status:done`.

**Claude threads** review every Codex PR for routing and business rules (comment on the PR), find bugs
(soak test and by hand), write the failing test, and file issues. They fix only trivial things themselves.

## Merge rules

You may merge your own PR only when all of these are true:
- every CI job in `.github/workflows/tests.yml` passed on the latest commit;
- the branch is not behind `main` (update it and let CI run again if it is);
- `python manage.py makemigrations --check --dry-run` is clean;
- no migration number clashes with one already on `main` or in another open PR (two `0009`s in one app
  broke a deploy before; add a merge migration if needed).

Never skip, disable or loosen a test to get green. Never force-push `main` or rewrite someone else's branch.

## Never

- Never touch the live server, SSH to it, or deploy. Live (and the test copy on the same server) is
  deployed only by Claude after Jaden's typed yes. No agent has server access from this repo.
- Never commit secrets, `.env` files, carrier passwords or real customer data.

- Live can be frozen with `~/switch-freeze`. While frozen, nothing goes live or restarts.
  Only Claude, with Jaden's typed yes, sets or lifts the freeze.
- Agents never run `freeze.sh`, `deploy.sh` or `--override-freeze`. Change scripts only through
  PRs with tests.
- Changes to voice call setup, including dialplan, routing decisions and FreeSWITCH config, wait
  for Jaden to lift the freeze before merging, as with PR 293. Other work merges to main as usual.

## Product rules (Jaden's, not up for debate in code review)

- Naming: only **Supplier** (sends traffic to us, above us) and **Client** (we send traffic to them,
  below us). Never "vendor" or "outbound SMS vendor".
- Money labels are **Money in** / **Money out**, not charged/cost/revenue/due.
- Statuses are real telecom codes (SMPP command_status, DLR stat/err, SIP, Q.850, HTTP), never our own
  words. Never fake a delivery receipt or a status code; if we don't know, say UNKNOWN.
- Reference lists (countries, currencies, codes) are the full standard list, never a sample.
- Tenant isolation is strict: a portal login must never see another portal's data. Platform admin sees
  counts and money per portal but never SMS text or phone numbers.
- Numbers Clients (traffic only for DDIs allocated to them) and wholesale Clients (LCR termination
  routes) are separate products. Don't mix them.
- One invoice/statement per currency (Jaden, 18 Dec 2026): EUR, USD and GBP are never added together, on any page, email, CSV or AI answer. An account with charges in two currencies in a period gets two documents, each with its own total and VAT (`crm/statements.py` `create_documents`).
- One Supplier trunk, two streams (Jaden, 18 Dec 2026), SMS and voice alike:
  - **Our numbers**: numbers a Supplier assigned to us, built as a billing group from that Supplier with a
    rate. Traffic to them is connected and terminated on our platform and billed through that billing group.
  - **Not ours**: by default rejected with the Supplier's send-back code and **not billed** (aggregators like
    MMD). Only when carry-on is switched on for that Supplier (`sms_onward` / voice carry-on) is it routed to
    a wholesale Client and billed as normal wholesale traffic, on its own line of the Supplier's invoice.
  - Any change to routing, billing or statements must keep this split intact, with a test for each stream.
- Every field, option, button and header has a short plain-English explanation; no raw codes in
  dropdowns.
- Hardening phase: fix, test and tidy what exists. No new screens or features unless an issue says Jaden
  asked for it.
- Don't add compliance, KYC, legal or fraud features or warnings. Fraud controls exist as optional
  settings, off by default; leave them that way.

- **Billing increments (Jaden, 21 Dec 2026):** Increments are only chosen on billing groups when numbers
  are uploaded. Wholesale and carried-on calls are always billed per second (1/1) on both sides.
  No Supplier or Client setting changes that.
- **Invalid numbers on voice:** follow `docs/protocols/invalid-number-test-calls.md` (Jaden, 22 Dec 2026).
  Suppliers' test calls to invalid numbers are answered with the country's Please wait and billed; never
  set call lengths on our side.
- **Refusal codes:** Our own call-setup refusals carry the Q.850 Reason (403→21, 404→1, 480→18,
  486→17, 503→34). On carried-on calls the Supplier gets the last Client's own final SIP code,
  never one we make up.

- **One click = one action:** POSTs that move money, import, send email/SMS/calls/HTTP, or change
  routing must be safe on a double click or re-post. A unique hidden `once` token deduplicates
  replays of the same form and returns the first result. Independently opened forms have different
  tokens. If tabs can submit the same operation, use a shared operation key or lock the row with
  `select_for_update` and re-check its state. A conditional `UPDATE ... WHERE state = X` can also
  claim work once. Test two posts, delayed token replay and two different tokens competing for the
  same operation. See `tests/test_do_once.py`.

## Checks you can run locally

```
python manage.py makemigrations --check --dry-run
python manage.py test tests --exclude-tag crawl   # needs PostgreSQL, see tests.yml
python manage.py test tests --tag crawl           # every page as every login
python manage.py preflight                        # pretend carriers, every way of connecting
python manage.py soak_test --smpp-host 127.0.0.1 --vendor-host 127.0.0.1 --listen 127.0.0.1 --phase 20
                                                  # needs smpp_server + wholesale_router running; docs/stability.md
```
