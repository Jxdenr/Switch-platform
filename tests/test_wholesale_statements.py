"""Wholesale (Outbound SMS) charges on the customer's Statement tab, invoices and the monthly send."""
from datetime import timedelta
from decimal import Decimal

from django.core import mail
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from tests.base import PortalMixin, make_login
from tests.test_wholesale import world
from crm import statements as st
from crm.models import Document
from wholesale.models import OutboundMessage as M


@override_settings(COMPANY_NAME="Test Co")
class WholesaleInvoiceTests(PortalMixin, TestCase):
    def setUp(self):
        world(self)
        self.cust_acc.billing_email = "ap@buyer.example"
        self.cust_acc.auto_statements = True
        self.cust_acc.save()
        self.client.force_login(make_login("admin", self.tenant))
        self.first, self.last = st.month_bounds(None)  # last month
        when = timezone.make_aware(timezone.datetime.combine(self.first + timedelta(days=2),
                                                             timezone.datetime.min.time())) + timedelta(hours=10)

        def msg(charged, status=M.DELIVERED, test=False, at=when, dest="447700900123"):
            return M.objects.create(created_at=at, customer=self.cust_acc, source="MyBank", destination=dest,
                                    payload=b"x", body="x", country=self.uk, status=status, sell_rate=Decimal("0.03"),
                                    buy_rate=Decimal("0.01"), charged=Decimal(charged), vendor=self.v1, test=test)

        for _ in range(7):
            msg("0.03")
        msg("0.03", status=M.SUBMITTED)  # charged on acceptance, no receipt yet
        msg("0", status=M.REFUSED)  # refused by us: never billed
        msg("0", status=M.UNDELIVERED)  # refunded ("only when delivered" terms)
        msg("0.03", test=True)  # test bind: never billed
        msg("0.03", at=timezone.now())  # this month: not in last month's invoice

    def test_statement_tab_shows_billed_outbound_sms(self):
        self.assertEqual(st.sides(self.cust_acc), [st.SUPPLIER])
        start, end = st.aware_range(self.first, self.last)
        t = st.totals(st.volumes(self.cust_acc, st.SUPPLIER, start, end))
        self.assertEqual((t["out_sms"], t["out_amount"], t["total"]), (8, Decimal("0.24"), Decimal("0.24")))
        self.assertEqual((t["sms"], t["calls"]), (0, 0))
        by_country = st.volumes(self.cust_acc, st.SUPPLIER, start, end, by="country")
        self.assertEqual([(r["key"], r["out_sms"]) for r in by_country], [("United Kingdom", 8)])
        self.assertIn("Outbound SMS", st.rows_csv(by_country, "Country").splitlines()[0])
        r = self.client.get(f"/accounts/{self.cust_acc.pk}/?tab=statement&date_range="
                            f"{start:%Y-%m-%d %H:%M} - {end:%Y-%m-%d %H:%M}")
        self.assertContains(r, "Outbound SMS")

    def test_vendor_only_account_gets_no_invoice(self):
        self.assertEqual(st.sides(self.v1), [])

    def test_monthly_send_invoices_the_wholesale_customer(self):
        call_command("send_statements", verbosity=0)
        doc = Document.objects.get(account=self.cust_acc)
        self.assertEqual(doc.kind, Document.INVOICE)
        self.assertEqual((doc.out_sms_count, doc.out_sms_amount, doc.sms_count, doc.total),
                         (8, Decimal("0.24"), 0, Decimal("0.24")))
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Outbound SMS: 8 messages", mail.outbox[0].body)
        self.assertNotIn("Inbound SMS", mail.outbox[0].body)
        page = self.client.get(f"/accounts/{self.cust_acc.pk}/documents/invoice/{self.first:%Y-%m}/")
        self.assertContains(page, "Outbound SMS")
