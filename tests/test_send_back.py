"""Full destination streams: a supplier sends us all its traffic for a country. We take our numbers and
send the rest back straight away, with the code that supplier's system treats as "try the next route",
and count what we sent back per country instead of storing each one."""
import time
from decimal import Decimal

from django.core.management import call_command
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from core import tenancy
from core.models import Country, Currency, PaymentTerms, TimeOfDay
from crm.models import Account, HttpEndpoint, HttpUser, OriginationIp, SmppUser, TerminationIp
from inventory import services
from inventory.models import BillingGroup, BillingGroupRate, Number
from sms import refusals, smpp_server
from sms.models import Message, SentBack
from tests.base import PortalMixin, make_login
from voice.routing import authorise


@override_settings(INGEST_TOKEN="t0k")
class SendBackTests(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        refusals.forget()
        self.client.force_login(make_login("admin", self.tenant))
        self.terms = PaymentTerms.objects.get(title="30/45")
        self.mmd = Account.objects.create(title="MMD", is_supplier=True)
        self.dream = Account.objects.create(title="Dream", is_client=True)
        HttpEndpoint.objects.create(account=self.dream, title="hook", url="https://example.com/hook")
        SmppUser.objects.create(account=self.mmd, title="b", username="mmdbind", password="x")
        HttpUser.objects.create(account=self.mmd, title="h", api_key="k" * 32)
        g = BillingGroup.objects.create(supplier=self.mmd, title="UK", routing_type="both",
                                        country=Country.objects.get(name="United Kingdom"),
                                        currency=Currency.objects.get(code="GBP"))
        BillingGroupRate.objects.create(billing_group=g, slot=1, payment_terms=self.terms,
                                        time_of_day=TimeOfDay.objects.get(title="All Times"),
                                        rate_in=Decimal("0.02"), rate_out=Decimal("0.015"))
        services.add_numbers(g, ["447700900100", "447700900101"])
        services.allocate(Number.objects.filter(number="447700900100"), self.dream, self.terms)

    def submit(self, to):
        return smpp_server.store_submit.func("mmdbind", dict(source="X", destination=to, body="hi"))

    def set(self, **kw):
        Account.objects.filter(pk=self.mmd.pk).update(**kw)

    def counts(self, channel="sms"):
        refusals.flush()
        return {(r.country, r.code): r.count for r in SentBack.objects.filter(channel=channel, supplier=self.mmd)}

    def test_defaults_are_unchanged(self):
        self.assertEqual(self.submit("213558979375"), (0x0B, ""))
        self.assertEqual(Message.objects.get().supplier_code, "smpp:0x0B")  # still recorded by default
        self.assertEqual(self.counts(), {("DZ", "smpp:0x0B"): 1})
        self.assertEqual(self.submit("447700900101")[0], 0)  # ours but not given to a client: still taken

    def test_full_stream_supplier_gets_its_own_code_and_nothing_is_stored(self):
        self.set(send_back_smpp="0x45", record_sent_back=False)
        for to in ["447911123456", "447911123457", "213558979375"]:
            self.assertEqual(self.submit(to), (0x45, ""))
        status, msg_id = self.submit("447700900100")
        self.assertEqual(status, 0)
        self.assertTrue(msg_id)
        self.assertEqual(Message.objects.count(), 1)  # only the real one
        self.assertEqual(Message.objects.get().status, Message.RECEIVED)
        self.assertEqual(self.counts(), {("GB", "smpp:0x45"): 2, ("DZ", "smpp:0x45"): 1})

    def test_503_and_custom_codes(self):
        self.set(send_back_smpp="0x1F7", record_sent_back=False)
        self.assertEqual(self.submit("447911123456"), (0x1F7, ""))
        self.set(send_back_smpp="0x503")
        self.assertEqual(self.submit("447911123456"), (0x503, ""))
        self.set(send_back_smpp="custom", send_back_smpp_custom="0x00000400")
        self.assertEqual(self.submit("447911123456"), (0x400, ""))
        self.assertEqual(self.counts(), {("GB", "smpp:0x1F7"): 1, ("GB", "smpp:0x503"): 1, ("GB", "smpp:0x400"): 1})
        post = {"title": "MMD", "is_supplier": "on", "active": "on", "send_back_smpp": "custom",
                "send_back_smpp_custom": "", "send_back_http": "404", "send_back_sip": "503"}
        r = self.client.post(f"/accounts/{self.mmd.pk}/edit/", post)
        self.assertContains(r, "Type the code to send back")
        post["send_back_smpp"] = "0x1F7"
        self.assertEqual(self.client.post(f"/accounts/{self.mmd.pk}/edit/", post).status_code, 302)
        self.mmd.refresh_from_db()
        self.assertEqual((self.mmd.send_back_smpp, self.mmd.send_back_sip), ("0x1F7", 503))

    def test_a_refusal_is_cheap(self):
        self.set(record_sent_back=False)
        self.submit("447911000000")  # warm the country list
        with CaptureQueriesContext(connection) as q:
            self.submit("447911000001")
        work = [x["sql"] for x in q if "SAVEPOINT" not in x["sql"]]
        self.assertEqual(len(work), 2, work)  # the login and the number, no writes
        self.assertTrue(all(sql.startswith("SELECT") for sql in work))
        n, t = 300, time.perf_counter()
        for i in range(n):
            self.submit(f"4479110{i:05d}")
        per = (time.perf_counter() - t) / n
        self.assertLess(per, 0.02, f"{per * 1000:.1f} ms per refusal")

    def test_undeliverable_numbers_can_be_sent_back_too(self):
        self.set(send_back_undeliverable=True, record_sent_back=False)
        self.assertEqual(self.submit("447700900101")[0], 0x0B)  # ours, not given to a client
        HttpEndpoint.objects.update(enabled=False)
        self.assertEqual(self.submit("447700900100")[0], 0x0B)  # client has no connection
        self.assertFalse(Message.objects.exists())
        self.assertEqual(self.counts(), {("GB", "smpp:0x0B"): 2})

    def test_kept_record_of_an_undeliverable_one_is_never_billed_or_forwarded(self):
        self.set(send_back_undeliverable=True)
        HttpEndpoint.objects.update(enabled=False)
        self.submit("447700900100")
        m = Message.objects.get()
        self.assertEqual((m.status, m.supplier_code, m.rate_in, m.rate_out), (Message.NO_ROUTE, "smpp:0x0B", 0, 0))
        self.assertIsNone(m.http_endpoint)
        self.assertIn("Sent back to the supplier", m.last_error)

    def test_http_uses_its_own_code(self):
        self.set(send_back_http=503, record_sent_back=False)
        r = self.client.get("/api/sms/inbound/", {"key": "k" * 32, "to": "447911123456", "from": "X", "message": "x"})
        self.assertEqual(r.status_code, 503)
        self.assertNotIn("id", r.json())
        self.assertEqual(self.counts(), {("GB", "http:503"): 1})  # HTTP counts are written at once

    def test_calls_use_the_suppliers_sip_code_found_by_origination_ip(self):
        OriginationIp.objects.create(account=self.mmd, title="MMD SIP", ip="203.0.113.9")
        self.set(send_back_sip=503)
        with tenancy.all_tenants():
            d = authorise(uuid="c1", to="447911123456", from_ip="203.0.113.9")
            self.assertEqual((d.allow, d.sip_code), (False, 503))
            d = authorise(uuid="c2", to="447911123456", from_ip="198.51.100.77")  # unknown IP: old default
            self.assertEqual((d.allow, d.sip_code), (False, 404))
        self.assertEqual(self.counts("voice"), {("GB", "sip:503"): 1})

    def test_undeliverable_calls_follow_the_setting(self):
        OriginationIp.objects.create(account=self.mmd, title="MMD SIP", ip="203.0.113.9")
        with tenancy.all_tenants():
            d = authorise(uuid="c1", to="447700900100", from_ip="203.0.113.9")  # no termination IP
            self.assertEqual(d.sip_code, 480)
            self.set(send_back_undeliverable=True, send_back_sip=503)
            d = authorise(uuid="c2", to="447700900100", from_ip="203.0.113.9")
            self.assertEqual(d.sip_code, 503)
            TerminationIp.objects.create(account=self.dream, title="t", ip="127.0.0.1")
            self.assertTrue(authorise(uuid="c3", to="447700900100", from_ip="203.0.113.9").allow)

    def test_stats_pages_show_what_was_sent_back(self):
        self.set(send_back_smpp="0x45", record_sent_back=False)
        self.submit("213558979375")
        r = self.client.get("/sms/stats/")
        self.assertContains(r, "Sent back to suppliers")
        self.assertContains(r, "Algeria")
        self.assertContains(r, "0x45 ESME_RSUBMITFAIL")
        r = self.client.get("/voice/stats/")
        self.assertContains(r, "Nothing sent back in this period.")

    def test_supplier_form_has_the_settings_and_clients_dont(self):
        r = self.client.get(f"/accounts/{self.mmd.pk}/edit/")
        self.assertContains(r, "Numbers that aren&#x27;t ours")
        self.assertContains(r, "0x0B Invalid destination number (ESME_RINVDSTADR)")
        self.assertContains(r, "503 Service Unavailable")
        r = self.client.get(f"/accounts/{self.dream.pk}/edit/")
        self.assertNotContains(r, "send_back_smpp")
