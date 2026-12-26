# Switch runbook

What to do when something on the switch goes wrong, in plain English. The same text is in the master admin portal under Runbook. Generated from `core/runbook.py`: edit that file, then run `python manage.py runbook --write`.

## Before you start: getting onto the server

*When: Every other section starts here.*

1. Open the Terminal app on the Mac that has the server key. (Jaden's MacBook has it. Anyone else needs their own key added first: ask the developer, and never copy someone else's key.)
2. Connect to the server. The first time on a new Mac it asks "Are you sure you want to continue connecting?": type yes and press Enter.

   ```
   ssh switch
   ```

3. Go to the app's folder. Every command below is typed from here.

   ```
   cd /opt/switch
   ```

4. If a command answers "permission denied", type the same command again with sudo in front of it. If it then asks for a password, that's the server password kept with the OVH login, not the portal password. Nothing shows on screen while you type it; that's normal.
5. To leave the server when you're finished, type exit.

   ```
   exit
   ```

> Server: OVHcloud (VPS-3, Canada East), address 15.235.120.18. The app lives in /opt/switch and backups in ~/backups.

## Reading the master admin page

*When: You see red or amber on the Overview page and want to know what it means.*

1. Green means working. Amber means working but needs a look soon. Red means broken now. Grey means it has never reported, which is normal on a test copy or straight after an update.
2. "Needs attention" at the top lists every problem, most serious first. Each one links to the page that shows the detail and to the section of this runbook that fixes it.
3. Background services: each one checks in every 30 seconds (statements every hour). "Not responding" means it stopped checking in: restart it (see Restart a service).
4. Binds down: a connection to a supplier, client or vendor is enabled but not connected. See A bind is down.
5. Errors: anything the app logged as an error, newest first, with the portal it happened in. One error now and then is normal (a client's website timing out). The same error over and over means something needs fixing.
6. The page doesn't refresh by itself. Reload it to see the latest.

## Check what's running

*When: First thing to do for almost any problem.*

1. Get onto the server and into the app folder (see Before you start).
2. List every part of the app and whether it's running.

   ```
   docker compose ps
   ```

3. Every line should say "Up" or "running" in the STATUS column. "Restarting" or "Exited" means that part keeps crashing: read its log (next step).
4. Read the last 100 lines a part wrote. Swap smpp for the name in the SERVICE column (web, worker, smpp, router, statements, bindstatus, jasmin, freeswitch, db).

   ```
   docker compose logs --tail=100 smpp
   ```

5. To watch a log live while you test something, use -f. Press Ctrl and C together to stop.

   ```
   docker compose logs -f --tail=20 smpp
   ```

> What each part does: web = the portal. worker = passes inbound SMS to clients' websites. smpp = port 2775, where suppliers and clients bind to us. router = our binds out to outbound vendors. bindstatus = updates carrier bind status every minute. statements = monthly invoice emails. jasmin = holds our binds out to carriers' SMSCs. freeswitch = the voice switch (calls on SIP port 5060). db = the database. redis and rabbitmq = Jasmin's helpers.

## Restart a service

*When: A background service shows "Not responding", or one part is misbehaving.*

1. Get onto the server and into the app folder.
2. Restart just the part that's broken (here, the forwarding worker). It takes a few seconds.

   ```
   docker compose restart worker
   ```

3. Check it came back: its line should say Up.

   ```
   docker compose ps
   ```

4. Reload the master admin Overview. Within a minute the service should turn green.
5. If nothing helps, restart everything. Binds drop for under a minute and reconnect by themselves; suppliers retry SMS they couldn't deliver meanwhile.

   ```
   docker compose restart
   ```

> Restarting smpp or jasmin drops binds for a few seconds. Restarting web blips the portal. Restarting never loses saved data.

## A bind is down

*When: The All binds page or the Overview shows a bind as Down, or a customer says they can't connect.*

1. Open All binds and note which portal and account, and the kind of bind: "They bind to us" (they connect to our port 2775), "We bind to a carrier" (we connect to their SMSC) or "We bind to a vendor" (outbound).
2. Is it one bind or all of them? If every bind of one kind is down at once, the problem is almost certainly ours: check the Background services and Server panels on the Overview, then Check what's running. If just one is down, it's usually the other side or its settings.
3. They bind to us: open Errors and look for "Bind refused". It says why: wrong password, unknown username, or their IP isn't on the allowed list. Fix it in their portal (account, Connections tab) or ask them to correct their side.
4. They bind to us, and no "Bind refused" at all: their connection isn't reaching us. Check our SMPP server is running and see who is connected right now.

   ```
   sudo ss -tn state established '( sport = :2775 )'
   ```

5. We bind out (carrier or vendor): check we can reach them. Swap in their IP and port. "succeeded" means the network is fine and the problem is the login details; "timed out" or "refused" means they haven't whitelisted our IP (15.235.120.18) or their side is down.

   ```
   nc -vz -w 5 CARRIER_IP CARRIER_PORT
   ```

6. We bind out: read the log of the part that holds the bind. jasmin for carriers (SMSC), router for outbound vendors. The vendor's own last error is also on the All binds page.

   ```
   docker compose logs --tail=200 jasmin
   ```

7. If the other side says it's our fault, capture the traffic (see Capture a PCAP) and send it to them.

## Capture a PCAP for a customer or carrier

*When: You need to prove what is (or isn't) happening on a bind.*

1. Get onto the server. Make a folder for captures (only needed once).

   ```
   mkdir -p ~/pcaps
   ```

2. For a bind TO us: record their traffic on port 2775 for up to 5 minutes. Swap in their IP. Ask them to try binding while it runs. Press Ctrl and C to stop early.

   ```
   sudo timeout 300 tcpdump -i any -nn -s0 -w ~/pcaps/to-us-$(date +%Y%m%d-%H%M).pcap port 2775 and host THEIR_IP
   ```

3. For a bind we make OUT: the same, using their IP and port. Restart the bind while it runs (disable and enable it in the portal) so the capture includes the login.

   ```
   sudo timeout 300 tcpdump -i any -nn -s0 -w ~/pcaps/out-$(date +%Y%m%d-%H%M).pcap host CARRIER_IP and port CARRIER_PORT
   ```

4. List the captures to get the file name.

   ```
   ls -lh ~/pcaps
   ```

5. Copy it to your Mac's Desktop. Type this in a NEW Terminal window on the Mac (not on the server), with the real file name.

   ```
   scp switch:~/pcaps/FILE_NAME.pcap ~/Desktop/
   ```

6. Open it in Wireshark to check, then email it. A PCAP contains SMS text and phone numbers: only send it to the party the bind belongs to.

> If tcpdump isn't installed: sudo apt install tcpdump

## SMS aren't reaching a client

*When: Errors shows failed deliveries, or a client says SMS are missing.*

1. Open Errors, "Failed deliveries". It shows each client's latest error, e.g. their website answered 500 or timed out.
2. If the error comes from their website (a number like 404 or 500, or a timeout), it's their side. Send them the error. We keep retrying each SMS up to 5 times, waiting longer each time.
3. Once they've fixed it, SMS that ran out of retries can be sent again from SMS records in their portal (Resend).
4. If every client is failing at once, it's ours: check the worker is running (Check what's running) and restart it.

## Lots of errors on the Errors page

*When: The same error keeps appearing, or the error count jumps.*

1. Open Errors and click the newest one to see the technical detail.
2. Note the time, the source (web, worker, smpp, router, statements, bindstatus) and the portal.
3. If the source is one service, restart it (see Restart a service) and watch whether new ones stop appearing.
4. If they keep coming, send the developer a screenshot of the error with its detail opened, plus the last 200 lines of that service's log.

   ```
   docker compose logs --tail=200 web
   ```

## The portal won't load

*When: The website shows an error or doesn't open at all. (This runbook is also in the code as docs/RUNBOOK.md for exactly this case.)*

1. Try the server's address in a browser. If nothing at all comes back, the whole server may be down: see The whole server is unreachable.
2. Get onto the server and check what's running.

   ```
   docker compose ps
   ```

3. If web isn't Up, start everything that's stopped.

   ```
   docker compose up -d
   ```

4. If web is Up but the site still fails, read its log.

   ```
   docker compose logs --tail=100 web
   ```

5. Check the piece in front of the portal that handles https (Caddy). It should say active (running).

   ```
   sudo systemctl status caddy --no-pager
   ```

6. If Caddy isn't running, restart it.

   ```
   sudo systemctl restart caddy
   ```

## The whole server is unreachable

*When: ssh switch hangs or times out, and the portal doesn't open.*

1. Sign in to the OVHcloud control panel, open Bare Metal Cloud, then Virtual private servers, and pick the switch server.
2. Check its state. If it's stopped or stuck, use Reboot. Everything on it starts again by itself within about two minutes.
3. If it still won't answer, open the KVM console in the same panel to see the server's screen, and contact OVH support from the panel.
4. Once it's back, open the master admin Overview and check every service turns green.

## Disk, memory or processor running high

*When: The Server panel shows amber or red for disk, memory or load.*

1. Check disk space. Look at the Use% of the line ending in /.

   ```
   df -h /
   ```

2. See how much the backups take.

   ```
   du -sh ~/backups ~/pcaps
   ```

3. Copy old backups to your Mac (see Take a backup), then delete ones older than 30 days.

   ```
   find ~/backups -name '*.sql.gz' -mtime +30 -print -delete
   ```

4. Clear old copies of the app left behind by updates. Safe: it never touches the database.

   ```
   docker image prune -f
   ```

5. For memory or processor: see which part is using it. Press Ctrl and C to stop.

   ```
   docker stats
   ```

6. Restarting the busy part usually frees memory (see Restart a service). If it keeps happening, the server may need upgrading: tell the developer.

## Put a new version live (redeploy)

*When: New changes have been merged on GitHub and you're ready for them to go live.*

1. Pick a quiet time. The portal blips and binds reconnect, all within about a minute.
2. Get onto the server and into the app folder.
3. Take a backup first (see Take a backup). Never skip this.
4. Note the current version so you can go back to it. Write the 7-character code down.

   ```
   git log --oneline -1
   ```

5. Fetch the new code.

   ```
   git pull
   ```

6. Rebuild and restart. It takes a few minutes; wait until you get the prompt back.

   ```
   docker compose up -d --build
   ```

7. Check every part is Up.

   ```
   docker compose ps
   ```

8. Open the portal, sign in, and check the master admin Overview is green and binds are back.

> Next live deploy only (once): before rebuilding, add VOICE_OWN_IPS=15.235.120.18 to the live .env (this server's own SIP address). Afterwards run docker compose exec -T web python manage.py check_voice_addresses and docker compose exec -T web python manage.py check_smpp_addresses, then send the developer what they list (they only list, they change nothing). Listed SMPP binds stay down until their host is public or added to OUTBOUND_ALLOW_HOSTS. Going back to the old version: git checkout CODE (the code you wrote down), then docker compose up -d --build. If the new version changed the database, going back also needs the backup restored: ask the developer before doing that.

## Take a backup

*When: Backups happen by themselves every night (Nightly backups on the Overview) and before every redeploy. Take one by hand before a risky change, or if the Overview says a backup failed.*

1. Get onto the server and into the app folder.
2. Save the whole database to a dated file in the backups folder.

   ```
   mkdir -p ~/backups && docker compose exec -T db pg_dump -U switch switch | gzip > ~/backups/manual-$(date +%Y%m%d-%H%M).sql.gz
   ```

3. Check it worked: the newest file should be more than a few KB.

   ```
   ls -lht ~/backups | head -5
   ```

4. Or run the nightly backup now, including the off-server copy if it's set up.

   ```
   docker compose exec backup bash /usr/local/bin/backup.sh --now
   ```

5. Keep a copy off the server. On your Mac, in a NEW Terminal window, with the real file name.

   ```
   scp switch:~/backups/FILE_NAME.sql.gz ~/Desktop/
   ```

> A backup contains every portal's customers, traffic and logins. Store copies somewhere private and never email them. Nightly backups are kept 14 days on the server, and 90 days off it once off-server storage is set up (docs/backups.md).

## Restore a backup

*When: Data was lost or damaged and you need to go back to a backup. This can't be undone: everything since the backup (new SMS, changes, logins) is lost.*

1. Get onto the server and into the app folder. Find the backup you want.

   ```
   ls -lht ~/backups
   ```

2. Stop everything except the database, so nothing writes while you restore.

   ```
   docker compose stop web worker smpp router statements bindstatus backup
   ```

3. Take a backup of the current state anyway, in case you need it back.

   ```
   docker compose exec -T db pg_dump -U switch switch | gzip > ~/backups/before-restore-$(date +%Y%m%d-%H%M).sql.gz
   ```

4. Empty the database.

   ```
   docker compose exec -T db psql -U switch -d postgres -c "DROP DATABASE switch;" -c "CREATE DATABASE switch OWNER switch;"
   ```

5. Load the backup into it. Swap in the real file name. It prints a lot of lines; that's normal.

   ```
   gunzip -c ~/backups/FILE_NAME.sql.gz | docker compose exec -T db psql -U switch -d switch
   ```

6. Start everything again.

   ```
   docker compose up -d
   ```

7. Sign in and check the data looks right, and the master admin Overview is green.

## Calls aren't getting through

*When: A carrier says calls to our numbers fail, a client says calls stopped, or Call records is empty.*

1. Open Call records in the portal and filter on the number. Each call shows the SIP code we answered with and the hang-up cause, with its meaning on hover.
2. No record at all: the call never reached us. Ask the carrier to check they send to our IP 15.235.120.18 on port 5060, and check the voice switch is running (next step).
3. Check the voice switch is up. Its line should say Up (healthy).

   ```
   docker compose ps freeswitch
   ```

4. See whether it's listening. The line for "external" should say RUNNING.

   ```
   docker compose exec freeswitch fs_cli -x "sofia status"
   ```

5. How many calls are up right now.

   ```
   docker compose exec freeswitch fs_cli -x "show calls count"
   ```

6. Read what it did with the latest calls (refused ones say why).

   ```
   docker compose logs --tail=100 freeswitch
   ```

7. 403: the call came from an IP that isn't on the supplier's Origination IPs, or the number or range is blocked. 404: not one of our numbers, or not allocated to a client for calls. 480: the client has no termination IP. 486 or 503: a busy or full-range limit you set on the billing group. Fix the setting in the portal; the next call uses it straight away.
8. Calls connect but there's no sound, or sound one way: the audio ports (16384 to 32767, UDP) are blocked. Check the server firewall allows them from the carrier's and client's IPs.
9. If the switch is stuck, restart it. Calls in progress are cut off; new calls work again within a few seconds.

   ```
   docker compose restart freeswitch
   ```

> Call records the portal couldn't take at the time are kept by the switch and sent again (they're in its voicecdrs volume), so a portal restart doesn't lose billing.

## Email isn't sending

*When: The Overview says email is off or emails failed, or a customer says an invoice or invite never came.*

1. Open Email in the master admin menu. It shows whether email is on, the provider, the 'from' address, any warnings, and every recent email with the reason it failed.
2. Press Send test email to your own address. If it arrives (check spam too), sending works and the problem is with that one recipient's address.
3. "Email is off": email has never been set up. Follow docs/email.md (it needs your own domain and a Postmark or Resend account).
4. Authentication or 'invalid API key' errors: the key in the .env file is wrong or was revoked. Make a new key in the provider's dashboard, then on the server copy the .env first and change EMAIL_API_KEY.

   ```
   cp .env .env.backup && nano .env
   ```

5. 'Sender not verified' or 'domain not verified': the 'from' address isn't on a domain verified with the provider. Check the domain's DNS records in the provider's dashboard.
6. Timeouts: the server can't reach the provider. Try the other port (2525 for Postmark, 2587 for Resend) by adding EMAIL_PORT to the .env.
7. After any .env change, restart so it's read again, then send another test.

   ```
   docker compose up -d
   ```

8. Invoices that failed retry by themselves every hour, so nothing else is needed once the test works.

## Things never to do

*When: Always.*

1. Never run docker compose down -v. The -v deletes the database for good.
2. Never paste a password, server key or the .env file into a chat, email or ticket.
3. Never edit the .env file without copying it first (cp .env .env.backup). It holds the passwords the app needs to start.
4. Never delete a backup you haven't copied off the server.
5. Don't restart the server from OVH while a redeploy is running.
