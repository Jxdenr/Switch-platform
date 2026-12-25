# Stability: the stream must never break

Hardening phase (Dec 2026). The rule: **traffic and routing never break because of a spike or because of
another account**, and the constant wholesale stream matters most. This page is how we check that, and how
bugs found that way get fixed.

## The soak test (`manage.py soak_test`)

Pretend Suppliers and Clients, run inside the command, talk to this copy's real SMPP server and router.
Nothing leaves the server. It refuses to run on live.

Always running:
- **HTTP retries** (`api-replay:send`): a separate pretend Supplier sends 15 short and multipart
  requests through the Django HTTP endpoint. Three keys are replayed, one concurrently, one after
  two seconds and one after the stream phases (across the database restart when enabled). Each
  replay must preserve the exact HTTP status and body. The probe checks IDs, one debit per part,
  the final balance and a 409 for changed text. It uses the existing phases without another timed window.
- **Stream**: a Supplier sending a constant wholesale stream (portal "Soak test A").
- **Neighbour**: a Supplier in another portal ("Soak test B") with its own Client route.

Phases, one after another:

| Phase | What happens |
|---|---|
| baseline | only the two streams; sets the latency the other phases are compared with |
| spike | another Supplier in portal A bursts at `--spike`/s |
| bad-supplier | another Supplier in portal A: wrong passwords, broken packets, 500 unread submits, a hung bind |
| slow-client | the Stream's main Client route answers 3 s late |
| down-client | the Stream's main Client route drops and refuses binds; the backup must carry the stream |
| db-restart | PostgreSQL restarts |
| recovery | back to normal |

Between bad-supplier and the next phase the Stream also reconnects once, as carriers do.

It fails on: an accepted message that never gets a receipt (`drops:`), error answers outside the database
restart (`refusals:`), lost binds (`binds:`), the Neighbour (or, for spike/bad-supplier, the Stream) getting
slower than baseline + `--slack` (`cross-account:`), Stream p95 over `--max-trip` (`latency:`), slow receipts
after a reconnect (`reconnect-receipts:`), a reconnect that can't bind (`reconnect:`), no failover
(`failover:`) and not recovering (`recovery:`).

### How refusals around the restart are judged

For SMS, a refusal counts as inside the restart window by its **answer time**.
The window starts at the restart and ends when recovery starts. An answer before
the restart or at or after recovery is a failure, even if the submit was sent
before the restart.

For voice, during the observed outage window a call may be refused cleanly
(SIP 503 and Q.850 34, with no bridge) or set up normally on the exact expected
route. A 500, a hang, a wrong bridge or a stuck active call is a failure.
The database polls can include moments when the database is already reachable.

### Known bugs

A check listed in `KNOWN_ISSUES` at the top of `wholesale/management/commands/soak_test.py` is reported as
KNOWN with its issue number and doesn't fail the run. Each also has a unit test in
`tests/test_stability_known.py` marked `@unittest.expectedFailure`. **The PR that fixes the issue removes
both lines.** If a fix lands without that, CI fails with "unexpected success", so a fixed bug can't quietly
come back.

Issue #122 was fixed by PR #155. On disconnect, the session releases every receipt it claimed,
including receipts not yet written. Reconnected sessions can retry immediately. The 60-second
stale-claim fallback remains for interrupted work.

### CI watchdog

The CI test watchdog limits individual tests to 180 seconds and dumps thread stacks when a test
stalls. Database connections use Django connection health checks after a database restart.
Receipt claims expire after 60 seconds so interrupted work can be retried. Disconnect retries
count toward the maximum attempt limit.

### Where it runs, and how heavy it is

| Where | Command | Load |
|---|---|---|
| CI, every PR (`soak` job) | `./scripts/soak.sh --phase 20` | 7 x 20 s, ~8,000 messages, about 6 minutes in all |
| Locally | `python manage.py soak_test --smpp-host 127.0.0.1 --vendor-host 127.0.0.1 --listen 127.0.0.1 --phase 20 --db-restart-cmd "service postgresql restart"` | same |
| Test copy, on demand | `cd /opt/switch-test && ./scripts/soak.sh --phase 120` | 7 x 2 min, ~45,000 messages at 25-125/s, restarts the TEST database once |

The test copy shares its server (CPU, disk) with live. A `--phase 120` run peaks at about 125 messages a
second for 2 minutes; the router and SMPP server comfortably did 200/s locally (docs/capacity.md), but it
still competes with live for CPU. Only Claude runs it there, at a quiet time, and says beforehand how heavy
it is. It restarts only the test copy's database (`docker compose restart db` in `/opt/switch-test`);
`scripts/soak.sh` refuses to run from `/opt/switch`. For a lighter run: `--stream 10 --neighbour 3 --spike 40`.

## One click = one action

A POST that moves money, imports, sends outside the app or changes routing must
run once on a double click or re-post. A unique form token returns the first
result when the same form is replayed. Separate tabs can have different tokens.
For the same operation across tabs, use a shared operation key, lock and re-check
the row, or claim it with a conditional update. Test delayed replay and two
different tokens competing for the same operation. See `tests/test_do_once.py`.

## Bugs found by breaking things

Each one is a GitHub issue labelled `stability`, with a failing test (in `tests/test_stability_known.py` or
in the issue) and a severity:

- `severity:p0`: messages, receipts or money lost, or one account hurts another. Fix first.
- `severity:p1`: traffic slowed or wrong data, but nothing lost.
- `severity:p2`: minor or rare.

Owner label: `codex` (default: Codex fixes it) or `claude` (needs Jaden's business knowledge first).

### Voice phase in CI (#244)

The disposable Compose job adds `--voice` after SMS. It uses the existing pretend voice portal,
20 dialplan requests per second and an extra burst of 20. Direct, carried and sent-back calls post
synthetic JSON CDRs after one second. The wrapper stops the disposable database for two seconds
and starts it again. The command probes database availability, reports p95 per state, requires
recovery within ten seconds, retries unacknowledged CDRs immediately after the phase and replays
one CDR to check idempotency. Only this run's UUIDs count. No SIP peer is contacted.
