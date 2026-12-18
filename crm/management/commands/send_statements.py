"""Create and email invoices (suppliers) and statements (clients) for the last full period.

Each account's payment terms decide the period: weekly terms get last week (Monday to Sunday),
everything else last month. Days, weeks and months follow each account's billing time zone (UTC
unless set otherwise). Only accounts
with "Email statements / invoices automatically" ticked and a billing email are sent to. Accounts with
no traffic in the period are skipped. A document already sent is never sent twice unless --resend.

    manage.py send_statements                 # last period, all accounts that opted in
    manage.py send_statements --month 2026-10 --account 12 --resend
    manage.py send_statements --loop          # stays running: checks hourly; monthly ones go out from
                                              # STATEMENT_SEND_DAY, weekly ones every Monday
"""
import logging
import time

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from crm import statements as st
from core.tenancy import use_tenant
from core.timezones import billing_time
from crm.models import Account


class Command(BaseCommand):
    help = "Email monthly invoices and statements."

    def add_arguments(self, p):
        p.add_argument("--month", help="YYYY-MM (default: last month)")
        p.add_argument("--account", type=int)
        p.add_argument("--resend", action="store_true")
        p.add_argument("--dry-run", action="store_true", help="Create the documents but send nothing.")
        p.add_argument("--loop", action="store_true")

    def handle(self, *a, **o):
        if not o["loop"]:
            return self.run_once(o)
        from core import monitor
        monitor.started("statements")
        from core.dbhealth import heal
        while True:
            try:
                heal()  # reconnect after a database restart (otherwise stuck until we restart)
                self.run_once({**o, "month": None}, scheduled=True)  # safe to repeat: sent ones are skipped
            except Exception:
                logging.getLogger("crm.statements").exception("Sending statements failed; trying again in an hour")
            self.clear_old_records()
            monitor.beat("statements", force=True)
            time.sleep(3600)

    _cleared_on = None

    def clear_old_records(self):
        """Once a day: clear SMS and call records older than each portal keeps them (core.retention)."""
        today = timezone.now().date()
        if self._cleared_on == today:
            return
        try:
            from core import retention
            retention.clear_all()
            self._cleared_on = today
        except Exception:
            logging.getLogger("core.retention").exception("Clearing old records failed; trying again in an hour")

    def run_once(self, o, scheduled=False):
        accounts = Account.objects.filter(active=True).select_related("tenant", "payment_terms")
        if o.get("account"):
            accounts = accounts.filter(pk=o["account"])
        else:
            accounts = accounts.filter(auto_statements=True).exclude(billing_email="")
        sent = skipped = failed = 0
        for acc in accounts:
            try:
                s, k, f = self.send_for(acc, o, scheduled)
            except Exception:
                # One account's bad data must not stop everyone else's invoices (it used to, every hour).
                logging.getLogger("crm.statements").exception("Statements for %s failed", acc)
                self.stderr.write(f"{acc}: failed, see the log")
                failed += 1
                continue
            sent, skipped, failed = sent + s, skipped + k, failed + f
        if o.get("verbosity", 1) and not scheduled:
            self.stdout.write(f"{sent} sent, {skipped} already sent, {failed} failed.")

    def send_for(self, acc, o, scheduled):
        sent = skipped = failed = 0
        with use_tenant(acc.tenant_id), billing_time(acc):  # the account's own cut-off
            if o.get("month"):
                first, last = st.month_bounds(o["month"])
            else:
                first, last = st.last_period(acc)
                if scheduled and not st.is_weekly(acc) and timezone.localdate().day < settings.STATEMENT_SEND_DAY:
                    return sent, skipped, failed  # monthly documents wait for the send day
            start, end = st.aware_range(first, last)
            for side in st.sides(acc):
                t = st.totals(st.volumes(acc, side, start, end))
                if not t["sms"] and not t["out_sms"] and not t["calls"]:
                    continue  # no traffic, nothing to send
                for doc in st.create_documents(acc, st.kind_for(side), first, last):  # one per currency (#118)
                    if doc.sent_at and not o.get("resend"):
                        skipped += 1
                        continue
                    if o.get("dry_run"):
                        self.stdout.write(f"Would send {doc} ({doc.total_due} {doc.currency}) to {st.recipients(acc)}")
                        continue
                    if st.send_document(doc):
                        sent += 1
                    else:
                        failed += 1
                        self.stderr.write(f"{acc}: {doc.last_error}")
        return sent, skipped, failed
