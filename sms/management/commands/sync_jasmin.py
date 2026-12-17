"""Push SMPP binds from the CRM into Jasmin, and read back which binds are up.

What it configures:
  * HTTP connector `switchapp` -> our /ingest/jasmin/ endpoint, at http://switchapp.internal:8000 (a
    network alias of the web container: Jasmin only accepts URLs whose host has a dot, so plain
    "web" is refused with "HttpConnector url syntax is invalid").
  * Each SMSC (we bind to the carrier) -> smppccm connector `smsc<id>`, started if enabled.
    Inbound SMS (deliver_sm) from those binds reach us via a default MO route to `switchapp`.
  * Binds TO us (SMPP users, suppliers and clients) are NOT in Jasmin: they connect to the
    app's own SMPP server (`manage.py smpp_server`), which keeps their bind status itself.

Run `manage.py sync_jasmin --status` on a schedule (every minute). It pushes any SMSC added,
changed or deleted in the portal since the last run (so a new SMSC starts binding within a
minute), then refreshes bind status. Without --status every SMSC is pushed again.
NOTE: verify against your Jasmin version on a test bind before relying on it in production.
"""
import logging
import re

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from core.environment import blocked_reason, outbound_allowed
from crm.models import Smsc
from sms.jcli import JCli

# Rows of `smppccm -l` look like "#smsc12   started BOUND_TRX   1   0". Match the id exactly so
# smsc1 never picks up smsc12's line.
_ROW = re.compile(r"^#(smsc\d+)\b(.*)$", re.M)
PUSHED = ("ip", "port", "username", "password", "system_type", "transceiver", "src_ton", "dst_ton", "enabled")


_FAILED = re.compile(r"\b(error|unknown|invalid|cannot|failed)\b", re.I)


def connectors(listing):
    """{connector id: rest of its row} from `smppccm -l` output."""
    return {cid: rest for cid, rest in _ROW.findall(listing)}


class Command(BaseCommand):
    help = "Sync SMPP binds to Jasmin (or with --status, refresh bind status only)."

    def add_arguments(self, parser):
        parser.add_argument("--status", action="store_true")
        parser.add_argument("--dry-run", action="store_true", help="Print jCli commands without connecting.")

    def handle(self, *args, **o):
        if o["dry_run"]:
            for line in self.plan():
                self.stdout.write(line)
            return
        j = JCli(settings.JASMIN_JCLI_HOST, settings.JASMIN_JCLI_PORT,
                 settings.JASMIN_JCLI_USER, settings.JASMIN_JCLI_PASSWORD)
        try:
            refused = None
            try:
                self.apply(j, only_pending=o["status"])
            except CommandError as e:
                refused = e  # still refresh bind status below, then report it
            self.refresh_status(j)
            if refused:
                raise refused
        except Exception as e:
            logging.getLogger("sms.jasmin").error("Bind status check failed: %s", e, exc_info=True)
            raise
        finally:
            j.close()
        if o["status"]:
            from core import monitor
            monitor.beat("bindstatus", force=True)

    def plan(self):
        lines = [f"httpccm -a / cid switchapp / url {self.ingest_url()} / method POST",
                 "morouter -a / type DefaultRoute / connector http(switchapp)"]
        for s in Smsc.objects.all():
            if not outbound_allowed(s.ip):
                lines.append(f"# skipped {s.connector_id}: {blocked_reason(s.ip)}")
                continue
            lines.append(f"smppccm -a / cid {s.connector_id} / host {s.ip} / port {s.port} / username {s.username} "
                         f"/ password *** / bind {'transceiver' if s.transceiver else 'receiver'}")
        return lines

    def ingest_url(self):
        return f"{settings.JASMIN_MO_CALLBACK_URL}?token={settings.INGEST_TOKEN}"

    def apply(self, j, only_pending=False):
        """Push SMSCs to Jasmin. only_pending: just those saved in the portal since the last push,
        plus removing connectors whose SMSC was deleted."""
        existing = connectors(j.run("smppccm -l"))
        smscs = list(Smsc.objects.all())
        wanted = {s.connector_id for s in smscs}
        removed = [cid for cid in existing if cid not in wanted]
        todo = [s for s in smscs if s.needs_push or not only_pending or s.connector_id not in existing]
        if only_pending and not todo and not removed:
            return
        # Inbound SMS from every bind we make reach us only through these two. Without them a bind
        # could come up and its SMS would go nowhere, so stop here if Jasmin refuses either.
        listing = j.run("httpccm -l")
        if "switchapp" in listing and self.ingest_url() not in listing:
            # Our address or INGEST_TOKEN changed. Jasmin can't update an HTTP connector, so replace it (and
            # the route that uses it). Left as it was, every inbound SMS would go to the old address or be
            # refused with the old token, and be lost.
            j.run("morouter -r 0")
            j.run("httpccm -r switchapp")
            listing = j.run("httpccm -l")
        if "switchapp" not in listing:
            out = j.block("httpccm -a", {"cid": "switchapp", "url": self.ingest_url(), "method": "POST"})
            if _FAILED.search(out):
                raise CommandError(f"Jasmin refused the switchapp HTTP connector ({self.ingest_url().split('?')[0]}): "
                                   f"{out.strip()[-300:]}")
        if "DefaultRoute" not in j.run("morouter -l"):
            out = j.block("morouter -a", {"type": "DefaultRoute", "connector": "http(switchapp)"})
            if _FAILED.search(out):
                raise CommandError(f"Jasmin refused the default MO route: {out.strip()[-300:]}")
        for cid in removed:
            j.run(f"smppccm -0 {cid}")
            j.run(f"smppccm -r {cid}")
        pushed = []
        for s in todo:
            if not outbound_allowed(s.ip):
                # Test copy: never bind a real carrier (it could knock the live bind off).
                if s.connector_id in existing:
                    j.run(f"smppccm -0 {s.connector_id}")
                self.stderr.write(f"Skipped {s.connector_id} ({s.title}): {blocked_reason(s.ip)}")
                continue
            fields = {"host": s.ip, "port": s.port, "username": s.username, "password": s.password,
                      "bind": "transceiver" if s.transceiver else "receiver"}
            if s.system_type:
                fields["systype"] = s.system_type
            if s.src_ton is not None:
                fields["src_ton"] = s.src_ton
            if s.dst_ton is not None:
                fields["dst_ton"] = s.dst_ton
            if s.connector_id in existing:
                out = j.block(f"smppccm -u {s.connector_id}", fields)
            else:
                out = j.block("smppccm -a", {"cid": s.connector_id, **fields})
            if _FAILED.search(out):
                # Keep needs_push so the next run tries again, and say why.
                self.stderr.write(f"Jasmin refused {s.connector_id} ({s.title}): {out.strip()[-300:]}")
                continue
            j.run(f"smppccm -{'1' if s.enabled else '0'} {s.connector_id}")
            pushed.append(s)
        j.run("persist")
        for s in pushed:
            # Only clear the flag if nobody changed the SMSC while we were pushing it.
            Smsc.objects.filter(pk=s.pk, **{f: getattr(s, f) for f in PUSHED}).update(needs_push=False)
        self.stdout.write(self.style.SUCCESS(
            f"Jasmin configuration synced ({len(pushed)} pushed, {len(removed)} removed)."))

    def refresh_status(self, j):
        now = timezone.now()
        rows = connectors(j.run("smppccm -l"))
        from crm.notify import bind_changed
        from monitor.events import record
        for s in Smsc.objects.select_related("account"):
            line = rows.get(s.connector_id, "")
            bound = "BOUND" in line.upper()
            Smsc.objects.filter(pk=s.pk).update(bound=bound, last_status_at=now)
            if s.enabled and bound != s.bound:
                bind_changed(s.account, s, bound)
                state = " ".join(line.split()[:2]) or "not listed in Jasmin"
                record("smsc", s, "up" if bound else "down",
                       "Bound." if bound else f"Jasmin reports this bind as {state}. Their SMSC refused us, "
                                              f"dropped the connection, or can't be reached.", at=now)
        self.stdout.write("Bind status refreshed.")
