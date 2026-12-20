"""Rate cards per Supplier and Client: versions with start dates, editing, upload of a carrier's card,
full stream countries, the prices the switch uses for numbers with no billing group rate, and downloads
in the usual card layout (Country, Country Prefix, MCCMNC, Currency, Payout)."""
import io
from datetime import timedelta
from decimal import Decimal

import openpyxl
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from core.models import Country, Currency, PaymentTerms, TimeOfDay
from crm.models import Account, HttpEndpoint, SmppUser
from inventory import ratecards as rc, services
from inventory.models import BillingGroup, BillingGroupRate, Number, RateCard, RateCardLine
from sms import refusals, smpp_server
from sms.models import Message
from tests.base import PortalMixin, make_login
from wholesale.models import Network


def xlsx(rows):
    wb = openpyxl.Workbook()
    for r in rows:
        wb.active.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return SimpleUploadedFile("MMD SMS Rate card .xlsx", buf.getvalue())


TEMPLATE = [["Country", "Country Prefix", "MCCMNC", "Currency ", "Payout"],
            ["Serbia", 381, 220, "EUR", 0.03], ["Egypt ", 20, 602, "EUR", 0.03], ["Russia", 7, 250, "EUR", 0.025],
            ["Philippines ", 63, 515, "EUR", 0.03]]


@override_settings(INGEST_TOKEN="t0k")
class RateCardTests(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        call_command("seed_networks", verbosity=0)
        refusals.forget()
        rc.clear_cache()
        self.client.force_login(make_login("admin", self.tenant))
        self.egypt = Country.objects.get(name="Egypt")
        self.mmd = Account.objects.create(title="MMD", is_supplier=True,
                                          currency=Currency.objects.get(code="EUR"))
        self.dream = Account.objects.create(title="Dream", is_client=True)
        HttpEndpoint.objects.create(account=self.dream, title="hook", url="https://example.com/hook")
        SmppUser.objects.create(account=self.mmd, title="b", username="mmdbind", password="x")
        self.url = f"/accounts/{self.mmd.pk}/rate-card/"

    def post(self, **data):
        return self.client.post(self.url, data)

    def card(self, side=rc.IN, acc=None):
        return rc.in_use(acc or self.mmd, side)

    # ---- networks ----
    def test_every_network_is_on_the_shared_list(self):
        self.assertGreater(Network.objects.count(), 2000)
        self.assertEqual(set(Network.objects.filter(mcc="602").values_list("mnc", flat=True)), {"01", "02", "03", "04"})
        call_command("seed_networks", verbosity=0)  # safe to run again
        self.assertEqual(Network.objects.filter(mcc="602").count(), 4)

    # ---- full stream ----
    def test_full_stream_registers_the_country_at_once(self):
        r = self.post(action="full_stream", side="in", country=self.egypt.pk, rate="0.03")
        self.assertEqual(r.status_code, 302)
        card = self.card()
        self.assertEqual(card.version, 1)
        line = card.lines.get()
        self.assertEqual((line.country, line.rate, line.full_stream, line.change),
                         (self.egypt, Decimal("0.03000"), True, RateCardLine.NEW))
        self.assertEqual(card.currency, "EUR")
        page = self.client.get(self.url).content.decode()
        self.assertIn("Full stream setup", page)
        self.assertIn("Egypt", page)

    def test_full_stream_numbers_with_no_group_rate_are_priced_from_the_card(self):
        """The gap found before the MMD Egypt test: our numbers in a group with no rate were taken at 0."""
        g = BillingGroup.objects.create(supplier=self.mmd, title="EG", routing_type="sms", country=self.egypt,
                                        currency=Currency.objects.get(code="EUR"))
        services.add_numbers(g, ["201000000001"])
        submit = lambda to: smpp_server.store_submit.func("mmdbind", dict(source="X", destination=to, body="hi"))
        self.assertEqual(submit("201000000001")[0], 0)
        self.assertEqual(Message.objects.get().rate_in, 0)
        self.post(action="full_stream", side="in", country=self.egypt.pk, rate="0.03")
        submit("201000000001")
        m = Message.objects.order_by("-pk").first()
        self.assertEqual((m.rate_in, m.currency), (Decimal("0.03"), "EUR"))
        # not ours: still sent back, never priced
        Account.objects.filter(pk=self.mmd.pk).update(send_back_smpp="0x1F7", record_sent_back=False)
        self.assertEqual(submit("201099999999")[0], 0x1F7)

    def test_group_rate_wins_over_the_card(self):
        g = BillingGroup.objects.create(supplier=self.mmd, title="EG", routing_type="sms", country=self.egypt,
                                        currency=Currency.objects.get(code="EUR"))
        BillingGroupRate.objects.create(billing_group=g, slot=1, payment_terms=PaymentTerms.objects.get(title="30/45"),
                                        time_of_day=TimeOfDay.objects.get(title="All Times"), rate_in=Decimal("0.05"))
        services.add_numbers(g, ["201000000001"])
        rc.add_full_stream(self.mmd, self.egypt, Decimal("0.03"), timezone.now())
        smpp_server.store_submit.func("mmdbind", dict(source="X", destination="201000000001", body="hi"))
        self.assertEqual(Message.objects.get().rate_in, Decimal("0.05"))

    def test_client_card_sets_what_we_pay(self):
        g = BillingGroup.objects.create(supplier=self.mmd, title="EG", routing_type="sms", country=self.egypt,
                                        currency=Currency.objects.get(code="EUR"))
        services.add_numbers(g, ["201000000001"])
        services.allocate(Number.objects.all(), self.dream, PaymentTerms.objects.get(title="30/45"))
        rc.add_full_stream(self.mmd, self.egypt, Decimal("0.03"), timezone.now())
        d = rc.draft_for(self.dream, rc.OUT)
        d.currency = "EUR"
        d.save()
        rc.set_line(d, self.egypt, None, Decimal("0.02"))
        rc.publish(d, timezone.now())
        smpp_server.store_submit.func("mmdbind", dict(source="X", destination="201000000001", body="hi"))
        m = Message.objects.get()
        self.assertEqual((m.rate_in, m.rate_out), (Decimal("0.03"), Decimal("0.02")))

    # ---- versions ----
    def test_versions_start_on_their_date_and_keep_history(self):
        rc.add_full_stream(self.mmd, self.egypt, Decimal("0.03"), timezone.now() - timedelta(days=1))
        d = rc.draft_for(self.mmd, rc.IN)
        rc.set_line(d, self.egypt, None, Decimal("0.035"))
        later = timezone.now() + timedelta(days=10)
        rc.publish(d, later)
        rc.clear_cache()
        self.assertEqual(rc.price(self.mmd.pk, rc.IN, self.egypt.pk)[0], Decimal("0.03"))
        self.assertEqual(rc.price(self.mmd.pk, rc.IN, self.egypt.pk, at=later + timedelta(hours=1))[0], Decimal("0.035"))
        self.assertEqual(d.lines.get().change, RateCardLine.INCREASE)
        self.assertEqual(rc.upcoming(self.mmd, rc.IN), [d])
        self.assertTrue(rc.cancel(d))
        self.assertEqual(rc.price(self.mmd.pk, rc.IN, self.egypt.pk, at=later + timedelta(hours=1))[0], Decimal("0.03"))
        self.assertFalse(rc.cancel(self.card()))  # one in use can't be cancelled

    def test_increase_with_short_notice_is_flagged(self):
        rc.add_full_stream(self.mmd, self.egypt, Decimal("0.03"), timezone.now())
        d = rc.draft_for(self.mmd, rc.IN)
        rc.set_line(d, self.egypt, None, Decimal("0.04"))
        self.assertTrue(any("notice" in w for w in rc.warnings(d, timezone.now() + timedelta(days=2))))
        self.assertFalse(any("notice" in w for w in rc.warnings(d, timezone.now() + timedelta(days=8))))

    def test_removing_a_price(self):
        rc.add_full_stream(self.mmd, self.egypt, Decimal("0.03"), timezone.now())
        d = rc.draft_for(self.mmd, rc.IN)
        line = d.lines.get()
        self.post(action="save", side="in", **{f"remove_{line.pk}": "on", f"rate_{line.pk}": "0.03"})
        line.refresh_from_db()
        self.assertEqual((line.rate, line.change), (None, RateCardLine.REMOVED))
        self.post(action="publish", side="in", effective_from="")
        rc.clear_cache()
        self.assertIsNone(rc.price(self.mmd.pk, rc.IN, self.egypt.pk))
        self.assertEqual(self.card().version, 2)

    def test_full_stream_keeps_an_open_draft(self):
        d = rc.draft_for(self.mmd, rc.IN)
        rc.set_line(d, Country.objects.get(name="Serbia"), None, Decimal("0.03"))
        rc.add_full_stream(self.mmd, self.egypt, Decimal("0.03"), timezone.now())
        d.refresh_from_db()
        self.assertEqual(d.status, RateCard.DRAFT)
        self.assertEqual(set(d.lines.values_list("country__name", flat=True)), {"Serbia", "Egypt"})
        rc.publish(d, timezone.now())
        rc.clear_cache()
        self.assertEqual(rc.price(self.mmd.pk, rc.IN, self.egypt.pk)[0], Decimal("0.03"))

    # ---- upload ----
    def test_upload_reads_a_carrier_card(self):
        self.post(action="start", side="in")
        r = self.client.post(self.url, {"action": "upload", "side": "in", "file": xlsx(TEMPLATE)})
        self.assertEqual(r.status_code, 302)
        d = rc.draft_for(self.mmd, rc.IN, create=False)
        got = {l.country.name: l.rate for l in d.lines.select_related("country")}
        self.assertEqual(got, {"Serbia": Decimal("0.03"), "Egypt": Decimal("0.03"), "Russia": Decimal("0.025"),
                               "Philippines": Decimal("0.03")})
        self.assertTrue(all(l.network_id is None for l in d.lines.all()))  # bare MCC = whole country

    def test_upload_in_another_currency_reads_nothing(self):
        # Issue #232: an EUR card on a GBP account used to be read as GBP prices, silently.
        Account.objects.filter(pk=self.mmd.pk).update(currency=Currency.objects.get(code="GBP"))
        self.post(action="start", side="in")
        r = self.client.post(self.url, {"action": "upload", "side": "in", "file": xlsx(TEMPLATE)}, follow=True)
        d = rc.draft_for(self.mmd, rc.IN, create=False)
        self.assertFalse(d.lines.exists())
        text = " ".join(str(m) for m in r.context["messages"])
        self.assertIn("4 rows in EUR", text)
        self.assertIn("in GBP", text)

    def test_mixed_currency_card_is_refused(self):
        rows, problems = rc.read_rows([{"name": "s", "headers": ["Country", "Currency", "Rate"],
                                        "rows": [["Egypt", "EUR", "0.03"], ["Kenya", "gbp ", "0.02"],
                                                 ["Serbia", "", "0.01"]]}], currency="GBP")
        self.assertEqual(rows, [])
        self.assertIn("1 row in EUR", problems[0])

    def test_rows_in_the_cards_currency_or_blank_read_as_before(self):
        rows, problems = rc.read_rows([{"name": "s", "headers": ["Country", "Currency", "Rate"],
                                        "rows": [["Kenya", "gbp ", "0.02"], ["Serbia", "", "0.01"]]}], currency="GBP")
        self.assertEqual([(c.name, r) for _, c, _, r in rows], [("Kenya", Decimal("0.02")), ("Serbia", Decimal("0.01"))])
        self.assertEqual(problems, [])

    def test_upload_network_rows_and_problems(self):
        rows, problems = rc.read_rows([{"name": "s", "headers": ["Country", "MCCMNC", "Rate (EUR)", "Old rate"],
                                        "rows": [["Egypt", "60201", "€0,031", "0.02"], ["Egypt", "", "0.03", ""],
                                                 ["Narnia", "", "0.1", ""], ["Egypt", "60299", "0.1", ""],
                                                 ["Kenya", "", "abc", ""]]}])
        self.assertEqual([(c.name, n.mnc if n else None, r) for _, c, n, r in rows],
                         [("Egypt", "01", Decimal("0.031")), ("Egypt", None, Decimal("0.03"))])
        self.assertEqual(len(problems), 3)

    def test_whole_card_upload_removes_missing_prices(self):
        rc.add_full_stream(self.mmd, Country.objects.get(name="Kenya"), Decimal("0.03"), timezone.now())
        self.post(action="start", side="in")
        self.client.post(self.url, {"action": "upload", "side": "in", "file": xlsx(TEMPLATE), "whole_card": "on"})
        d = rc.draft_for(self.mmd, rc.IN, create=False)
        self.assertEqual(d.lines.get(country__name="Kenya").change, RateCardLine.REMOVED)

    # ---- downloads ----
    def test_download_matches_the_usual_layout(self):
        rc.add_full_stream(self.mmd, self.egypt, Decimal("0.03"), timezone.now())
        card = self.card()
        r = self.client.get(f"{self.url}{card.pk}.xlsx")
        self.assertEqual(r.status_code, 200)
        ws = openpyxl.load_workbook(io.BytesIO(r.content)).active
        self.assertEqual([c.value for c in ws[1]][:5], ["Country", "Country Prefix", "MCCMNC", "Currency", "Payout"])
        self.assertEqual([c.value for c in ws[2]][:5], ["Egypt", 20, 602, "EUR", 0.03])
        self.assertTrue(ws["A1"].font.b)
        card.refresh_from_db()
        self.assertIsNotNone(card.sent_at)
        self.assertIn(b"Egypt,20,602,EUR,0.03", self.client.get(f"{self.url}{card.pk}.csv").content)
        self.assertTrue(self.client.get(f"{self.url}{card.pk}.pdf").content.startswith(b"%PDF"))
        blank = openpyxl.load_workbook(io.BytesIO(self.client.get(f"{self.url}blank.xlsx").content)).active
        self.assertEqual(blank.max_row, 1)

    def test_tab_on_every_supplier_and_client(self):
        for acc in (self.mmd, self.dream):
            page = self.client.get(f"/accounts/{acc.pk}/").content.decode()
            self.assertIn(f"/accounts/{acc.pk}/rate-card/", page)
        page = self.client.get(f"/accounts/{self.dream.pk}/rate-card/").content.decode()
        self.assertIn("Money out", page)
        self.assertNotIn("Full stream setup", page)

    def test_other_portals_cards_are_hidden(self):
        from core import tenancy
        from tests.base import make_portal
        other = make_portal("Other")
        with tenancy.use_tenant(other):
            acc = Account.objects.create(title="X", is_supplier=True)
        self.assertEqual(self.client.get(f"/accounts/{acc.pk}/rate-card/").status_code, 404)
