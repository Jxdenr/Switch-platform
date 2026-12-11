"""Invoices follow the account's payment terms (weekly or monthly, due date), add VAT when set, and
days and months follow the portal's own time zone."""
from datetime import date, timedelta, timezone as dt_timezone
from decimal import Decimal

from django.core import mail
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from core.models import PaymentTerms
from core.timezones import portal_time
from crm import statements as st
from crm.models import Document
from sms.routing import receive
from tests.base import PortalMixin, make_login
from tests.test_statements_binds import setup_world


@override_settings(COMPANY_NAME="Test Co")
class InvoiceTerms(PortalMixin, TestCase):
    def setUp(self):
        setup_world(self)
        self.sup.payment_terms = self.terms  # 30/45: monthly, due 45 days after the month
        self.sup.save()

    def _traffic(self, day):
        when = timezone.make_aware(timezone.datetime.combine(day, timezone.datetime.min.time())) + timedelta(hours=12)
        for _ in range(10):
            receive(source="Bank", destination="447700900100", body="code", received_at=when)

    def test_due_date_and_vat_on_invoices_only(self):
        self.tenant.vat_rate = Decimal("20")
        self.tenant.save()
        first, last = st.month_bounds(None)
        self._traffic(first + timedelta(days=2))
        inv = st.create_document(self.sup, Document.INVOICE, first)
        self.assertEqual(inv.due_date, last + timedelta(days=45))
        self.assertEqual((inv.total, inv.vat_rate, inv.vat_amount), (Decimal("0.20"), Decimal("20"), Decimal("0.04")))
        self.assertEqual(inv.total_due, Decimal("0.24"))
        stm = st.create_document(self.cli, Document.STATEMENT, first)
        self.assertEqual((stm.vat_amount, stm.due_date), (0, None))
        self.client.force_login(make_login("owner", self.tenant))
        r = self.client.get(f"/accounts/{self.sup.pk}/documents/invoice/{first:%Y-%m}/")
        self.assertContains(r, "VAT at 20%")
        self.assertContains(r, "Due by")

    def test_account_rate_overrides_portal_and_default_is_no_vat(self):
        first, _ = st.month_bounds(None)
        self._traffic(first + timedelta(days=2))
        self.assertEqual(st.create_document(self.sup, Document.INVOICE, first).vat_amount, 0)
        Document.objects.all().delete()
        self.tenant.vat_rate = Decimal("20")
        self.tenant.save()
        self.sup.vat_rate = Decimal("0")  # e.g. a supplier abroad
        self.sup.save()
        self.sup.refresh_from_db()
        self.assertEqual(st.create_document(self.sup, Document.INVOICE, first).vat_amount, 0)

    def test_weekly_terms_invoice_last_week(self):
        self.sup.payment_terms = PaymentTerms.objects.get(title="7/7/7")
        self.sup.save()
        first, last = st.last_period(self.sup)
        self.assertEqual((first.weekday(), (last - first).days), (0, 6))  # Monday to Sunday
        self._traffic(first + timedelta(days=1))
        call_command("send_statements", verbosity=0)
        inv = Document.objects.get(kind="invoice")
        self.assertEqual((inv.period_start, inv.period_end, inv.sms_count), (first, last, 10))
        self.assertEqual(inv.number, f"INV-{first:%Y%m%d}-{self.sup.pk:04d}")
        self.assertEqual(inv.due_date, last + timedelta(days=7))
        self.assertTrue(any(inv.period_label in m.subject for m in mail.outbox))
        self.client.force_login(make_login("owner", self.tenant))
        r = self.client.get(f"/accounts/{self.sup.pk}/?tab=statement")
        self.assertContains(r, "Weekly invoices")
        self.assertContains(r, f"/documents/invoice/{first:%Y-%m-%d}/")
        r = self.client.get(f"/accounts/{self.sup.pk}/documents/invoice/{first:%Y-%m-%d}/")
        self.assertContains(r, inv.number)

    def test_week_and_month_helpers(self):
        self.assertEqual(st.week_bounds(date(2026, 12, 5)), (date(2026, 11, 30), date(2026, 12, 6)))
        self.assertEqual(st.period_bounds("2026-11"), (date(2026, 11, 1), date(2026, 11, 30)))
        self.assertEqual(st.period_bounds("2026-12-02"), (date(2026, 11, 30), date(2026, 12, 6)))
        self.assertEqual(st.period_key(date(2026, 11, 1), date(2026, 11, 30)), "2026-11")
        self.assertEqual(st.period_key(date(2026, 11, 30), date(2026, 12, 6)), "2026-11-30")


class PortalTimeZone(PortalMixin, TestCase):
    def test_days_follow_the_portal_zone(self):
        self.tenant.time_zone = "Pacific/Auckland"
        with portal_time(self.tenant):
            start, _ = st.aware_range(date(2026, 11, 1), date(2026, 11, 30))
        self.assertEqual(start, timezone.datetime(2026, 10, 31, 11, 0, tzinfo=dt_timezone.utc))  # NZ midnight

    def test_owner_sets_vat_and_time_zone(self):
        call_command("seed_lookups", verbosity=0)
        self.client.force_login(make_login("owner", self.tenant))
        r = self.client.get("/settings/")
        self.assertContains(r, "Europe/London")
        self.client.post("/settings/", {"name": self.tenant.name, "company_name": "X Ltd", "company_details": "",
                                        "billing_email": "", "default_currency": "GBP", "vat_rate": "20",
                                        "time_zone": "America/Toronto", "keep_records_months": "6",
                                        "colourway": "harbour"})
        self.tenant.refresh_from_db()
        self.assertEqual((self.tenant.vat_rate, self.tenant.time_zone), (Decimal("20"), "America/Toronto"))
        self.assertEqual(self.tenant.keep_records_months, 6)
        r = self.client.get("/")  # pages now run in the portal's zone
        self.assertEqual(str(timezone.get_current_timezone()), "UTC")  # reset after the request


class OutboundCurrency(TestCase):
    def test_each_portal_uses_its_own_currency(self):
        from core import tenancy
        from tests.base import make_portal
        from wholesale.models import wholesale_currency
        a, b = make_portal("A", default_currency="USD"), make_portal("B", default_currency="EUR")
        self.assertEqual((wholesale_currency(a), wholesale_currency(b.pk)), ("USD", "EUR"))
        with tenancy.use_tenant(a):
            self.assertEqual(wholesale_currency(), "USD")


@override_settings(COMPANY_NAME="Test Co")
class BillingTimeZone(PortalMixin, TestCase):
    """Invoices are cut on the account's billing time zone (UTC by default), not the portal's screen zone."""

    def setUp(self):
        setup_world(self)
        self.tenant.time_zone = "Asia/Singapore"  # screens are UTC+8
        self.tenant.save()
        first, last = st.month_bounds(None)
        self.first, self.last = first, last
        # 23:30 UTC on the last day of the month: still that month in UTC, already next month in Singapore.
        self.edge = timezone.datetime.combine(last, timezone.datetime.min.time(), dt_timezone.utc) + timedelta(
            hours=23, minutes=30)
        receive(source="Bank", destination="447700900100", body="code", received_at=self.edge)

    def test_default_is_utc_and_edge_message_stays_in_the_month(self):
        self.assertEqual(self.sup.billing_time_zone, "UTC")
        with portal_time(self.tenant):  # as a page in the portal would run
            inv = st.create_document(self.sup, Document.INVOICE, self.first)
        self.assertEqual(inv.sms_count, 1)

    def test_account_on_another_zone_moves_the_cut_off(self):
        self.sup.billing_time_zone = "Asia/Singapore"
        self.sup.save()
        inv = st.create_document(self.sup, Document.INVOICE, self.first)
        self.assertEqual(inv.sms_count, 0)  # it falls into next month for this account

    def test_zone_is_printed_and_set_on_the_form(self):
        self.client.force_login(make_login("owner", self.tenant))
        r = self.client.get(f"/accounts/{self.sup.pk}/documents/invoice/{self.first:%Y-%m}/")
        self.assertContains(r, "23:59 UTC")
        self.assertEqual(str(timezone.get_current_timezone()), "UTC")  # nothing leaks out of the request
        r = self.client.get(f"/accounts/{self.sup.pk}/edit/")
        self.assertContains(r, "Billing time zone")
