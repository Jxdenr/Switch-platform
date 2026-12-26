# Local, test and live copies of the switch

The switch runs as three separate copies. Each has its own database, its own Jasmin and its own
logins. Nothing is shared between them, so breaking one never touches another.

| Copy | `APP_ENV` | Where | What it's for | Real carriers and customers? |
| --- | --- | --- | --- | --- |
| **Local** | `local` | A developer's computer | Building and trying changes | Never |
| **Test** | `staging` | The test server | Checking a change the way it will run live | Never |
| **Live** | `production` | The live server (15.235.120.18) | Real traffic (Core Telecom is bound here) | Yes |

Every page of a local or test copy has a yellow striped bar across the top, and the top bar says
**LOCAL** or **TEST**. The live copy says **LIVE** in green and has no stripe. Browser tabs of test
copies start with `[TEST]` or `[LOCAL]`.

## What keeps a test copy away from real traffic

A test copy usually has the same kind of setup as live, sometimes the very same SMSC and vendor
logins. If it bound to a carrier with those, most carriers allow one bind per login, so it could
knock the live bind off or take half its traffic. So outside the live copy (`core/environment.py`):

* **Binds out** (SMSCs pushed to Jasmin, wholesale vendor binds) only connect to this machine,
  private addresses, `*.test` names and the hosts in `OUTBOUND_ALLOW_HOSTS`. Anything else is
  skipped and stopped in Jasmin, with the reason in the log.
* **HTTP forwarding** of SMS to clients, delivery receipts to API customers and webhook alerts
  follow the same rule. A blocked one is marked failed with `TEST copy: not sent to ...`.
* **Email** all goes to `EMAIL_REDIRECT_TO`, with the real recipients written in the subject. With
  no `EMAIL_REDIRECT_TO`, emails are only printed to the log.
* **Binds in** need nothing: carriers only allow the live server's IP, so they can't reach a test copy.
* `demo_data`, `demo_wholesale` and `create_portal --test-password` refuse to run on the live copy.

The live copy has `APP_ENV=production` (also the default whenever `DEBUG=0`, so the existing live
server behaves exactly as before) and must run with `DEBUG=0`.

## Local: one command

```bash
./scripts/local.sh            # first run installs everything and adds fake demo data
./scripts/local.sh --reset    # start again from an empty database
```

Open http://127.0.0.1:8000 and sign in as `demo@example.test` / `local-demo-pass`. It uses its own
database file (`db.sqlite3`) and ignores any `DATABASE_URL` in your shell.

## Upload limits

Set a 20 MB request body limit at the TLS reverse proxy for the portal upload routes.
Allow room for multipart form data around a 15 MB file. Check oversized requests return
HTTP 413 before they reach Django. Django spools larger uploads to disk. The application
also rejects imports and number CSVs over 15 MB, and compressed documents that expand
past 200 MB or have a member compressed by more than 500 to 1.

## Automatic checks on every change

`.github/workflows/tests.yml` runs on every pull request and on main:

1. The full test suite against PostgreSQL 16 (the same database as live).
2. A check that no database change is missing its migration.
3. The server image builds, the compose file is valid, the live settings refuse to start with
   placeholder secrets, and the test-copy settings start.

A PR with a red cross isn't merged.

For an intentional rollback on live, use `./scripts/deploy.sh --live --rollback <commit>`.

## Setting up the test copy (once)

On its own server (recommended) or in a second folder on the live server:

```bash
git clone https://github.com/Jxdenr/switch-platform.git /opt/switch-test
cd /opt/switch-test
cp deploy/staging.env.example .env      # then change every CHANGE value; secrets must differ from live
./scripts/deploy.sh
docker compose exec web python manage.py demo_data
docker compose exec web python manage.py create_portal "Test portal" you@example.com --test-password <pick one>
```

On its own server, delete the last three lines of `.env` (`COMPOSE_PROJECT_NAME`, `WEB_PORT`,
`SMPP_PUBLIC_PORT`). On the live server keep them: they give the test copy its own database,
Jasmin and ports (8001 for the web app, 2776 for SMPP, reachable only from the server itself),
so it never shares anything with live. Without its own domain yet, serve it on the live address
at port 8443 through Caddy (`vps-ace8eca2.vps.ovh.ca:8443 { reverse_proxy 127.0.0.1:8001 }`).
Point a test address such as `test.yourdomain.com` at it with Caddy, like live.

For lots of realistic traffic to analyse (made-up Suppliers and Clients, 22 countries, ~90 days of SMS to
numbers, calls and Outbound SMS with real status codes, bind history, invoices), add `--volume`:

```bash
docker compose exec web nice -n 10 python manage.py demo_data --portal "Test portal" --volume
```

About 1.2 million records, roughly 10 to 20 minutes. Run it again any time to top the traffic up to now
(it only adds what's missing). Options: `--days`, `--sms-per-day`, `--outbound-per-day`, `--calls-per-day`.
The added accounts carry the tag `test-volume`. Our SMPP server and router mark the made-up binds as down
when they restart, since nothing really connects; running it again puts their state back.

Don't copy the live database into the test copy. It holds customers' message text, phone numbers
and carrier passwords. Use demo data, or set up the test portal by hand.

## Promoting a change: local → test → live

1. **Local.** Build the change, run `python manage.py test tests`, open a pull request.
2. **Checks.** GitHub runs the tests. Green: merge to main.
3. **Test copy.** On the test server, in `/opt/switch-test`: `./scripts/deploy.sh`. It backs up the
   test database, updates to the latest main, rebuilds, waits for the app to answer, and prints the
   commit it's now on, e.g. `abc1234`. Try the change there.
4. **Live.** When it's right, in `/opt/switch` on the live server:
   `./scripts/deploy.sh --live abc1234`. Live only ever gets a commit that is on main, was
   already running on the test copy, and passed the pretend-carrier check there (`scripts/preflight.sh`,
   which the test copy's deploy runs automatically: about 10 minutes, every way of connecting; a pass
   is recorded per commit in `~/preflight-passed.log`). Otherwise it refuses and says what to run.
   Both copies share `~/` on one server; if the test copy moves to its own server, copy that file
   across. Rollbacks are exempt. Emergency only: `--skip-preflight "why"` deploys anyway and writes the reason
   to `~/deploys.log`. The script backs up the live database to
   `~/backups/production-predeploy-<time>.sql.gz` first and requires a fresh, nonempty backup.
   It checks `/health/deploy/` for database and migration readiness and checks core services.
   Stuck queues produce warnings. It prints the exact undo command.

Several merged changes can go to test and then live together; live deploys are batched.
Every deploy is logged in `~/deploys.log` on that server (time, copy, old and new commit, backup).

### Undo a live deploy

The script prints it, e.g. `./scripts/deploy.sh --live --rollback <previous commit>`. That puts the code back. Older live commits are refused without `--rollback`.
If a deploy changed the database in a way the old code can't read, the backup it took just before
is in `~/backups/`. Restoring it loses anything recorded since the deploy, so it's a deliberate,
supervised step: restore into a fresh database, check it, then switch over.

### Freeze live

When real traffic is being tested and nothing may restart (for example, a Supplier testing voice), freeze live on the server:

```
cd /opt/switch
./scripts/freeze.sh on "Core testing voice: no restarts"   # who and when are added for you
./scripts/freeze.sh status
./scripts/freeze.sh off                                    # only once the person who froze it agrees
```

While frozen, `./scripts/deploy.sh --live ...` and `--live --rollback ...` stop **before** any backup, pull or
restart and show the freeze note. Emergency only: add `--override-freeze "why"`; the reason goes in
`~/deploys.log`. The test copy ignores the freeze. The file is `~/switch-freeze` (override with
`SWITCH_FREEZE_FILE`). Freezing and lifting are also written to `~/deploys.log`.

## Voice addresses on live (#355)

On live, a Client termination IP, an IVR "SIP address" key and a Supplier origination IP can't be inside our own
network: no loopback, private, link-local or other non-public addresses, and none of this switch's own SIP
addresses (`VOICE_OWN_IPS` in `.env`, comma separated, e.g. `VOICE_OWN_IPS=15.235.120.18`). Otherwise calls
could loop back into our own FreeSWITCH. `OUTBOUND_ALLOW_HOSTS` is the exception for a carrier on a private
link. Test and local copies are unchanged. `python manage.py check_voice_addresses` lists rows saved before
the rule (it changes nothing).

## SMPP addresses on live (#408)

On live, SMPP bind hosts are checked when saved and at every connect. Loopback, private and this
switch's own addresses are refused. `OUTBOUND_ALLOW_HOSTS` is the exception for a trusted host.
Test and local copies are unchanged. `python manage.py check_smpp_addresses` lists binds saved
before the rule without changing them. A listed bind stays down until its host is public or allowed.
