"""What we answer a supplier for each inbound SMS is recorded as a real code and shown as the status;
UTF-8 text that a sender mislabels as UCS-2 (data_coding 8) is read as UTF-8, not as Chinese."""
from decimal import Decimal

from django.core.management import call_command
from django.test import TestCase, override_settings

from tests.base import PortalMixin, make_login
from core.models import Country, Currency, PaymentTerms, TimeOfDay
from crm.models import Account, HttpEndpoint, HttpUser, SmppUser
from inventory import services
from inventory.models import BillingGroup, BillingGroupRate, Number
from sms import smpp_server
from sms.models import Message
from sms.routing import receive
from sms.smpp_server import ROK, decode_text, mislabelled_utf8


@override_settings(INGEST_TOKEN="t0k")
class SupplierCodeTests(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.client.force_login(make_login("admin", self.tenant))
        terms = PaymentTerms.objects.get(title="30/45")
        self.sup = Account.objects.create(title="Core telecom", is_supplier=True)
        self.cust = Account.objects.create(title="Cust", is_client=True)
        HttpEndpoint.objects.create(account=self.cust, title="hook", url="https://example.com/hook")
        SmppUser.objects.create(account=self.sup, title="b", username="corebind", password="x")
        self.http = HttpUser.objects.create(account=self.sup, title="h", api_key="k" * 32)
        g = BillingGroup.objects.create(supplier=self.sup, title="UK", country=Country.objects.get(name="United Kingdom"),
                                        currency=Currency.objects.get(code="GBP"))
        BillingGroupRate.objects.create(billing_group=g, slot=1, payment_terms=terms,
                                        time_of_day=TimeOfDay.objects.get(title="All Times"),
                                        rate_in=Decimal("0.02"), rate_out=Decimal("0.015"))
        services.add_numbers(g, ["447700900100", "447700900101"])
        services.allocate(Number.objects.filter(number="447700900100"), self.cust, terms)

    def submit(self, to):
        return smpp_server.store_submit.func("corebind", dict(source="X", destination=to, body="hi"))

    def test_smpp_number_not_ours_is_refused_with_0x0B_and_still_recorded(self):
        status, msg_id = self.submit("213558979375")
        self.assertEqual((status, msg_id), (0x0B, ""))
        m = Message.objects.get()
        self.assertEqual((m.status, m.supplier_code, m.status_code), (Message.NO_ROUTE, "smpp:0x0B", "smpp:0x0B"))

    def test_smpp_our_number_is_accepted_with_0x00(self):
        status, msg_id = self.submit("447700900101")  # ours, not allocated
        self.assertEqual(status, ROK)
        self.assertTrue(msg_id)
        self.assertEqual(Message.objects.get().supplier_code, "smpp:0x00")
        self.submit("447700900100")  # allocated
        self.assertEqual(Message.objects.latest("pk").supplier_code, "smpp:0x00")

    def test_jasmin_has_already_accepted_so_records_0x00(self):
        self.client.post("/ingest/jasmin/?token=t0k&smpp_user=corebind", {"from": "X", "to": "213558979375", "content": "x"})
        self.assertEqual(Message.objects.get().supplier_code, "smpp:0x00")

    def test_http_bind_answers_404_for_a_number_not_ours(self):
        r = self.client.get("/api/sms/inbound/", {"key": "k" * 32, "to": "213558979375", "from": "X", "message": "x"})
        self.assertEqual(r.status_code, 404)
        self.assertEqual(Message.objects.get().supplier_code, "http:404")
        r = self.client.get("/api/sms/inbound/", {"key": "k" * 32, "to": "447700900100", "from": "X", "message": "x"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(Message.objects.latest("pk").supplier_code, "http:200")

    def test_jasmin_binary_uses_the_same_reading(self):
        text = "رمز Snapchat الخاص بك"
        self.client.post("/ingest/jasmin/?token=t0k&smpp_user=corebind",
                         {"from": "X", "to": "447700900100", "coding": "8", "binary": text.encode("utf-8").hex()})
        self.assertEqual(Message.objects.get().body, text)

    def test_status_column_is_a_plain_word_with_the_real_code_beside_it(self):
        self.submit("213558979375")  # not ours: refused with 0x0B
        m = receive(source="X", destination="447700900100", body="hi", smpp_username="corebind")
        m.status, m.client_code = Message.FAILED, "http:503"
        m.save()
        ok = receive(source="X", destination="447700900100", body="hi", smpp_username="corebind")
        ok.status, ok.client_code = Message.FORWARDED, "http:200"
        ok.save()
        self.assertEqual({x.outcome for x in Message.objects.all()}, {"rejected", "accepted", "routed"})
        r = self.client.get("/sms/records/")
        for word in (">Rejected</span>", ">Accepted</span>", ">Routed</span>"):
            self.assertContains(r, word)
        html = r.content.decode()
        rejected = html[html.rindex('<span class="pill', 0, html.index(">Rejected</span>")):html.index(">Rejected</span>")]
        self.assertIn("pill free", rejected)  # a send-back is normal: grey, never red
        self.assertIn("not an error", rejected)
        accepted = html[html.rindex('<span class="pill', 0, html.index(">Accepted</span>")):html.index(">Accepted</span>")]
        self.assertIn("pill bad", accepted)  # the Client refused it: a real failure stays red
        self.assertContains(r, "0x0B ESME_RINVDSTADR")  # real code kept, in the Status code column
        self.assertContains(r, "503 Service Unavailable")
        self.assertContains(r, "No route: Number not found.")  # our reason on hover
        for outcome, n in (("rejected", 1), ("accepted", 1), ("routed", 1)):
            r = self.client.get("/sms/records/", {"outcome": outcome})
            self.assertEqual(r.context["page"].paginator.count, n, outcome)
            self.assertEqual({x.outcome for x in r.context["page"]}, {outcome})
        self.assertEqual(self.client.get("/sms/records/", {"status": "failed"}).context["page"].paginator.count, 1)
        csv = self.client.get("/sms/records/", {"export": "csv"}).getvalue().decode()
        self.assertIn("Rejected", csv)
        self.assertIn("0x0B ESME_RINVDSTADR", csv)


class MislabelledUtf8Tests(TestCase):
    def test_utf8_sent_as_data_coding_8_reads_right(self):
        for text in ["رمز Snapchat الخاص بك هو 482913", "Ваш код 1234", "你好世界，验证码 5521",
                     "Ricevi 50 Free Spin sull'ESCLUSIVA", "Ton code: 123 456 é",
                     "<#> Code Snapchat\u00a0: 123456. Bons Snaps\u00a0!abc", "【示例】示例优惠❗️立即领取 https://x.cn/a",
                     "Your code 1234 ✅\n\n/abc"]:
            self.assertEqual(decode_text(text.encode("utf-8"), 8, 0), text)

    def test_real_ucs2_still_reads_right(self):
        for text in ["رمز Snapchat الخاص بك هو 482913", "Ваш код 1234", "你好世界，验证码 5521", "中文", "こんにちは",
                     "Hello £5 €", "한국어 인증번호", "Ricevi 50 Free Spin"]:
            self.assertEqual(decode_text(text.encode("utf-16-be"), 8, 0), text)
            self.assertFalse(mislabelled_utf8(text.encode("utf-16-be")))
        self.assertEqual(decode_text("Hi there".encode("utf-16-be"), 0x18, 0), "Hi there")  # UCS-2 flash
