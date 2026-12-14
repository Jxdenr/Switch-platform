"""Invoices and statements page: one list across accounts, paid/overdue tracking, money-only access."""
from datetime import date, timedelta
from decimal import Decimal

from django.utils import timezone

from core import tenancy
from core.models import ActivityLog
from crm.models import Document
from tests.base import make_login
from tests.test_portals import Base


class DocumentsPage(Base):
    def setUp(self):
        super().setUp()
        today = timezone.localdate()
        with tenancy.use_tenant(self.a):
            self.late = Document.objects.create(account=self.wa["sup"], kind="invoice", number="INV-A-1",
                                                period_start=date(2026, 10, 1), period_end=date(2026, 10, 31),
                                                currency="GBP", total=Decimal("100"), vat_amount=Decimal("20"),
                                                due_date=today - timedelta(days=5), sent_at=timezone.now())
            self.st = Document.objects.create(account=self.wa["cli"], kind="statement", number="ST-A-1",
                                              period_start=date(2026, 10, 1), period_end=date(2026, 10, 31),
                                              currency="GBP", total=Decimal("40"), due_date=today + timedelta(days=9),
                                              sent_at=timezone.now())
        with tenancy.use_tenant(self.b):
            Document.objects.create(account=self.wb["sup"], kind="invoice", number="INV-B-1",
                                    period_start=date(2026, 10, 1), period_end=date(2026, 10, 31), currency="GBP",
                                    total=Decimal("999"), sent_at=timezone.now())
        self.client.force_login(self.owner_a)

    def test_lists_open_money_and_overdue(self):
        r = self.client.get("/billing/documents/")
        self.assertContains(r, "INV-A-1")
        self.assertContains(r, "Overdue 5 days")
        self.assertContains(r, "ST-A-1")
        self.assertContains(r, "120.00")  # owed to us, VAT included
        self.assertNotContains(r, "INV-B-1")  # another portal's

    def test_mark_paid_and_undo_are_logged(self):
        self.client.post("/billing/documents/", {"doc": self.late.pk, "action": "paid",
                                                 "paid_on": timezone.localdate().isoformat(), "paid_note": "BACS 991"})
        with tenancy.use_tenant(self.a):
            self.late.refresh_from_db()
        self.assertEqual((self.late.paid_on, self.late.paid_note), (timezone.localdate(), "BACS 991"))
        self.client.get("/billing/documents/")  # shows (and uses up) the "Marked ... paid" message
        self.assertNotContains(self.client.get("/billing/documents/"), "INV-A-1")  # default view: not paid yet
        self.assertContains(self.client.get("/billing/documents/?status=paid"), "INV-A-1")
        self.client.post("/billing/documents/", {"doc": self.late.pk, "action": "unpaid"})
        with tenancy.use_tenant(self.a):
            self.late.refresh_from_db()
        self.assertIsNone(self.late.paid_on)
        self.assertEqual(list(ActivityLog.objects.filter(tenant=self.a, action__startswith="document.")
                              .order_by("at").values_list("action", flat=True)), ["document.paid", "document.unpaid"])

    def test_future_dates_are_not_accepted(self):
        self.client.post("/billing/documents/", {"doc": self.late.pk, "action": "paid",
                                                 "paid_on": (timezone.localdate() + timedelta(days=30)).isoformat()})
        with tenancy.use_tenant(self.a):
            self.late.refresh_from_db()
        self.assertEqual(self.late.paid_on, timezone.localdate())

    def test_needs_money_access_and_other_portals_documents_are_404(self):
        no_money = make_login("numbers-only", self.a, role="member", sections=["numbers"])
        self.client.force_login(no_money)
        self.assertIn(self.client.get("/billing/documents/").status_code, (302, 403))
        self.client.force_login(self.owner_b)
        with tenancy.use_tenant(self.a):
            pk = self.late.pk
        self.assertEqual(self.client.post("/billing/documents/", {"doc": pk, "action": "paid"}).status_code, 404)
