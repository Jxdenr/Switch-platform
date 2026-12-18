"""Issue #118 (decided by Jaden, 18 Dec 2026): one statement/invoice per currency, never mixed.

An account with traffic in GBP and EUR in one period gets one GBP document and one EUR document, each
with its own total and VAT. Nothing anywhere adds GBP and EUR into one number.
"""
from datetime import timedelta
from decimal import Decimal

from django.core import mail
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from core.models import Country, Currency
from crm import statements as st
from crm.models import Document
from inventory import services
from inventory.models import BillingGroup, BillingGroupRate, Number
from sms.routing import receive
from tests.base import PortalMixin, make_login
from tests.test_statements_binds import setup_world


@override_settings(COMPANY_NAME="Test Co")
class OneDocumentPerCurrency(PortalMixin, TestCase):
    def setUp(self):
        setup_world(self)   # Sup -> Cli, GBP group on 4477009001xx: SMS in 0.02 / out 0.015
        de, eur = Country.objects.get(name="Germany"), Currency.objects.get(code="EUR")
        g = BillingGroup.objects.create(supplier=self.sup, title="DE", country=de, currency=eur, routing_type="both",
                                        billing_increment_first=60, billing_increment_next=60)
        BillingGroupRate.objects.create(billing_group=g, channel="sms", slot=1, payment_terms=self.terms,
                                        rate_in=Decimal("0.05"), rate_out=Decimal("0.04"))
        services.add_numbers(g, ["4915100000001"])
        services.allocate(Number.objects.filter(number="4915100000001"), self.cli, self.terms)
        self.first, self.last = st.month_bounds(None)  # last month
        when = timezone.make_aware(timezone.datetime.combine(self.first + timedelta(days=3),
                                                             timezone.datetime.min.time()))
        for _ in range(10):
            receive(source="Bank", destination="447700900100", body="gbp", received_at=when)   # 0.20 GBP
        for _ in range(4):
            receive(source="Bank", destination="4915100000001", body="eur", received_at=when)  # 0.20 EUR

    def test_one_invoice_per_currency_with_its_own_total(self):
        docs = st.create_documents(self.sup, Document.INVOICE, self.first, self.last)
        got = {d.currency: (d.sms_count, d.total) for d in docs}
        self.assertEqual(got, {"GBP": (10, Decimal("0.20")), "EUR": (4, Decimal("0.20"))})
        self.assertEqual(len({d.number for d in docs}), 2, "each currency's document needs its own number")

    def test_document_page_shows_one_currency_only(self):
        ctx = st.document_context(self.sup, Document.INVOICE, self.first, self.last, currency="EUR")
        self.assertEqual(ctx["currency"], "EUR")
        self.assertEqual(ctx["t"]["total"], Decimal("0.20"))
        self.assertEqual({r["currency"] for r in ctx["daily"]}, {"EUR"})
        self.assertNotIn("GBP", st.rows_csv(ctx["daily"], "Day"))

    def test_statement_email_sends_one_document_per_currency(self):
        self.sup.auto_statements = True
        self.sup.save()
        call_command("send_statements", month=f"{self.first:%Y-%m}", verbosity=0)
        subjects = sorted(m.subject for m in mail.outbox if "Sup" in m.subject or "INV" in m.subject)
        self.assertEqual(len([s for s in subjects if "INV" in s]), 2, subjects)
        bodies = [m.body for m in mail.outbox if "INV" in m.subject]
        for body in bodies:
            self.assertFalse("GBP" in body and "EUR" in body, f"one email mixes currencies:\n{body}")

    def test_totals_never_add_across_currencies(self):
        start, end = st.aware_range(self.first, self.last)
        t = st.totals(st.volumes(self.sup, st.SUPPLIER, start, end))
        self.assertEqual({c["code"]: c["total"] for c in t["by_currency"]},
                         {"GBP": Decimal("0.20"), "EUR": Decimal("0.20")})
        self.assertTrue(t["mixed"])

    def test_pages_show_each_currency_separately(self):
        st.create_documents(self.sup, Document.INVOICE, self.first, self.last)
        self.client.force_login(make_login("admin", self.tenant))
        key = st.period_key(self.first, self.last)
        resp = self.client.get(f"/accounts/{self.sup.pk}/documents/invoice/{key}/?currency=EUR")
        self.assertEqual(resp.status_code, 200, resp.get("Location"))
        page = resp.content.decode()
        self.assertIn("Amount (EUR)", page)
        self.assertIn("also has charges in", page)
        csv = self.client.get(f"/accounts/{self.sup.pk}/documents/invoice/{key}/?export=csv&currency=GBP").content.decode()
        self.assertIn("GBP", csv)
        self.assertNotIn("EUR", csv)
        tab = self.client.get(f"/accounts/{self.sup.pk}/?tab=statement&side=supplier").content.decode()
        self.assertIn("?currency=EUR", tab)
        self.assertNotIn("0.40", tab, "the statement tab added GBP and EUR together")

    def test_old_mixed_draft_is_split_without_a_number_clash(self):
        # Before #118 one draft held both currencies, saved as "EUR" with the plain number.
        from core.models import Currency
        Document.objects.create(account=self.sup, kind=Document.INVOICE, period_start=self.first,
                                period_end=self.last, currency="EUR", total=Decimal("0.40"),
                                number=st.doc_number(self.sup, Document.INVOICE, self.first, self.last))
        self.sup.currency = Currency.objects.get(code="GBP")
        self.sup.save()
        docs = st.create_documents(self.sup, Document.INVOICE, self.first, self.last)
        self.assertEqual({d.currency: d.total for d in docs}, {"GBP": Decimal("0.20"), "EUR": Decimal("0.20")})
        self.assertEqual(len({d.number for d in docs}), 2)

    def test_charge_with_no_currency_lands_on_exactly_one_document(self):
        from core.models import Currency
        from sms.models import Message
        Message.objects.filter(destination="447700900100").update(currency="")   # 0.20, no currency recorded
        self.sup.currency = Currency.objects.get(code="GBP")
        self.sup.save()
        docs = st.create_documents(self.sup, Document.INVOICE, self.first, self.last)
        self.assertEqual({d.currency: d.total for d in docs}, {"GBP": Decimal("0.20"), "EUR": Decimal("0.20")})

    def test_charge_with_no_currency_and_none_on_the_account_still_billed_once(self):
        from sms.models import Message
        Message.objects.filter(destination="447700900100").update(currency="")
        docs = st.create_documents(self.sup, Document.INVOICE, self.first, self.last)
        self.assertEqual(sorted(d.total for d in docs), [Decimal("0.20"), Decimal("0.20")])
        self.assertEqual(sum(d.sms_count for d in docs), 14)

    def test_send_with_a_currency_not_in_the_period_makes_nothing(self):
        self.client.force_login(make_login("admin", self.tenant))
        r = self.client.post(f"/accounts/{self.sup.pk}/documents/send/",
                             {"kind": "invoice", "period": st.period_key(self.first, self.last), "currency": "USD"})
        self.assertEqual(r.status_code, 302)
        self.assertFalse(Document.objects.filter(account=self.sup).exists())
        self.assertEqual(len(mail.outbox), 0)

    def test_sent_mixed_invoice_from_before_the_split_stays_as_sent(self):
        old = Document.objects.create(account=self.sup, kind=Document.INVOICE, period_start=self.first,
                                      period_end=self.last, currency="EUR", sms_count=14, sms_amount=Decimal("0.40"),
                                      total=Decimal("0.40"), sent_at=timezone.now(),
                                      number=st.doc_number(self.sup, Document.INVOICE, self.first, self.last))
        docs = st.create_documents(self.sup, Document.INVOICE, self.first, self.last)
        self.assertEqual([d.pk for d in docs], [old.pk], "a period already billed was billed again")
        ctx = st.document_context(self.sup, Document.INVOICE, self.first, self.last, old)
        self.assertEqual((ctx["t"]["total"], ctx["legacy_mixed"], ctx["other_currencies"]), (Decimal("0.40"), True, []))
