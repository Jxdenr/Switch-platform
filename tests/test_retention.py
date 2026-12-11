"""Old SMS and call records are cleared after the time each portal chooses, a month at a time, and
the money history (monthly totals, invoices, balances) survives."""
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from core import retention
from core.models import Tenant
from crm import statements as st
from crm.models import Document, RecordTotal
from sms.models import Message
from sms.routing import receive
from tests.base import PortalMixin, make_login
from tests.test_statements_binds import setup_world
from voice.models import Call
from wholesale.models import OutboundMessage as Out


def noon(day):
    return timezone.make_aware(datetime.combine(day, time(12)))


class Retention(PortalMixin, TestCase):
    def setUp(self):
        setup_world(self)
        self.this_month = timezone.localdate().replace(day=1)
        self.old = retention._months_back(self.this_month, 14)   # outside 12 months
        self.edge = retention._months_back(self.this_month, 12)  # the oldest month still kept

    def _sms(self, day, n=10):
        for _ in range(n):
            receive(source="Bank", destination="447700900100", body="code", received_at=noon(day))

    def test_default_is_12_months_and_cutoff_keeps_whole_months(self):
        self.assertEqual(Tenant._meta.get_field("keep_records_months").default, 12)
        self.assertEqual(retention.cutoff(self.tenant, date(2027, 12, 11)), date(2026, 12, 1))
        self.tenant.keep_records_months = 0
        self.assertIsNone(retention.cutoff(self.tenant))

    def test_clears_old_months_and_keeps_totals(self):
        self._sms(self.old + timedelta(days=3))
        self._sms(self.edge + timedelta(days=3), n=4)
        self._sms(self.this_month, n=2)
        Call.objects.create(uuid="old", start_stamp=noon(self.old), number_called="447700900100", billsec=60,
                            supplier=self.sup, client=self.cli, number=Message.objects.first().number,
                            billable_seconds=120, currency="GBP", due_in=Decimal("0.5"), due_out=Decimal("0.2"))
        Out.objects.create(created_at=noon(self.old), customer=self.cli, source="x", destination="447700900001",
                           vendor=self.sup, status=Out.DELIVERED, charged=Decimal("0.05"), buy_rate=Decimal("0.02"))
        stuck = Out.objects.create(created_at=noon(self.old), customer=self.cli, source="x",
                                   destination="447700900002", status=Out.SUBMITTED)
        from wholesale.models import Reply
        Reply.objects.create(received_at=noon(self.old), source="447700900001", destination="x", payload=b"hi",
                             state=Reply.SENT, customer=self.cli)
        Reply.objects.create(received_at=noon(self.this_month), source="447700900001", destination="x",
                             payload=b"hi", state=Reply.SENT, customer=self.cli)
        self.assertEqual(retention.clear_portal(self.tenant, dry_run=True), 13)
        self.assertEqual(Message.objects.count(), 16)  # a dry run changes nothing
        self.assertEqual(retention.clear_portal(self.tenant), 13)
        self.assertEqual(Reply.objects.count(), 1)
        self.assertEqual(Message.objects.count(), 6)   # the kept months are untouched
        self.assertEqual(Call.objects.count(), 0)
        self.assertEqual(list(Out.objects.all()), [stuck])  # still waiting for its receipt: never cleared
        self.tenant.refresh_from_db()
        self.assertEqual(self.tenant.records_cleared_before, self.edge)
        got = {(t.traffic, t.role): (t.account_name, t.count, t.amount, t.minutes)
               for t in RecordTotal.objects.filter(month=self.old)}
        self.assertEqual(got[("sms_in", "supplier")][:2], (self.sup.title, 10))
        self.assertEqual(got[("sms_in", "supplier")][2], Message.objects.first().rate_in * 10)
        self.assertEqual(got[("voice", "supplier")], (self.sup.title, 1, Decimal("0.5"), Decimal("2")))
        self.assertEqual(got[("voice", "client")][2], Decimal("0.2"))
        self.assertEqual(got[("sms_out", "customer")], (self.cli.title, 1, Decimal("0.05"), 0))
        self.assertEqual(got[("sms_out", "vendor")][2], Decimal("0.02"))
        self.assertEqual(retention.clear_portal(self.tenant), 0)  # nothing left: running again adds nothing
        self.assertEqual(RecordTotal.objects.filter(traffic="sms_in", role="supplier").count(), 1)

    def test_forever_clears_nothing(self):
        self.tenant.keep_records_months = 0
        self.tenant.save()
        self._sms(self.old)
        call_command("clear_old_records", verbosity=0)
        self.assertEqual(Message.objects.count(), 10)

    def test_invoice_for_a_cleared_month_keeps_its_totals(self):
        self._sms(self.old + timedelta(days=3))
        inv = st.create_document(self.sup, Document.INVOICE, self.old)
        total = inv.total
        self.assertGreater(total, 0)
        retention.clear_portal(self.tenant)
        self.sup.refresh_from_db()
        again = st.create_document(self.sup, Document.INVOICE, self.old)  # e.g. someone presses Send
        self.assertEqual((again.total, again.sms_count), (total, 10))
        self.client.force_login(make_login("owner", self.tenant))
        r = self.client.get(f"/accounts/{self.sup.pk}/documents/invoice/{self.old:%Y-%m}/")
        self.assertContains(r, "have been cleared")
        self.assertEqual(r.context["t"]["sms"], 10)
        self.assertEqual(r.context["t"]["out_sms"], 0)  # the frozen totals carry every line a document shows
        r = self.client.get("/settings/")
        self.assertContains(r, "Download totals for cleared months")
        csv = self.client.get("/settings/cleared-months.csv").content.decode()
        self.assertIn(f"{self.old:%Y-%m},SMS to numbers,Supplier,{self.sup.title}", csv)

    def test_other_portals_are_not_touched(self):
        from core import tenancy
        other = Tenant.objects.create(name="Other portal", keep_records_months=0)
        with tenancy.use_tenant(other):
            Call.objects.create(uuid="theirs", start_stamp=noon(self.old), number_called="1")
        self._sms(self.old)
        retention.clear_all()
        with tenancy.all_tenants():
            self.assertEqual(Call.objects.count(), 1)
            self.assertEqual(Message.objects.count(), 0)


class DeletesStayInsideThePortal(PortalMixin, TestCase):
    """A bulk delete must only ever reach the current portal's records."""

    def test_delete_is_limited_to_the_current_portal(self):
        from core import tenancy
        other = Tenant.objects.create(name="Other portal")
        with tenancy.use_tenant(other):
            theirs = Call.objects.create(uuid="theirs", start_stamp=timezone.now(), number_called="1")
        with tenancy.use_tenant(self.tenant):
            Call.objects.create(uuid="ours", start_stamp=timezone.now(), number_called="2")
            self.assertEqual(Call.objects.filter(pk=theirs.pk).delete()[0], 0)  # guessing an id does nothing
            Call.objects.all().delete()
        with tenancy.all_tenants():
            self.assertEqual(list(Call.objects.values_list("uuid", flat=True)), ["theirs"])
