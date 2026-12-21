"""One bind, two streams (Jaden, 2026-12-17): a Supplier sends everything on one bind. SMS to our numbers land
on our numbers (revenue share); anything else is wholesale, carried on to a Client or sent back. The Supplier
traffic page shows it all, with filters for each stream."""
from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from core.models import Country, Currency, PaymentTerms, TimeOfDay
from crm.models import Account, HttpEndpoint, SmppUser
from inventory import services
from inventory.models import BillingGroup, BillingGroupRate, Number
from sms import refusals, smpp_server, streams
from sms.models import Message, SentBack
from tests.base import PortalMixin, make_login
from tests.test_wholesale import world
from voice.billing import record_call
from wholesale.models import OutboundMessage as M


def submit_body(dest, text=b"hello", registered=1):
    return (b"\0" + bytes([5, 0]) + b"MyBank\0" + bytes([1, 1]) + dest.encode() + b"\0" + bytes([0, 0, 0])
            + b"\0\0" + bytes([registered, 0, 0, 0, len(text)]) + text)


class OneBindTests(PortalMixin, TestCase):
    def setUp(self):
        world(self)  # wholesale: UK sell rate on "Buyer Ltd", two Clients with UK prices
        refusals.forget()
        Account.objects.filter(pk=self.cust_acc.pk).update(is_supplier=True, send_back_smpp="0x1F7",
                                                           record_sent_back=False)
        self.sup = Account.objects.get(pk=self.cust_acc.pk)
        self.login = SmppUser.objects.create(account=self.sup, title="one bind", username="mmd1", password="x")
        self.dream = Account.objects.create(title="Dream", is_client=True)
        HttpEndpoint.objects.create(account=self.dream, title="hook", url="https://example.com/hook")
        terms = PaymentTerms.objects.get(title="30/45")
        eg = Country.objects.get(name="Egypt")
        self.group = BillingGroup.objects.create(supplier=self.sup, title="Egypt block", country=eg,
                                                 currency=Currency.objects.get(code="EUR"))
        BillingGroupRate.objects.create(billing_group=self.group, slot=1, payment_terms=terms,
                                        time_of_day=TimeOfDay.objects.get(title="All Times"),
                                        rate_in=Decimal("3"), rate_out=Decimal("1"))
        services.add_numbers(self.group, ["201000000001", "201000000002"])
        services.allocate(Number.objects.filter(number="201000000001"), self.dream, terms)

    def send(self, dest, login=None):
        return streams.smpp_submit((login or self.login).pk, submit_body(dest))

    def onward(self, on=True):
        Account.objects.filter(pk=self.sup.pk).update(sms_onward=on)

    def test_off_by_default_numbers_not_ours_are_sent_back_as_before(self):
        self.assertEqual(self.send("447700900123"), (0x1F7, ""))
        self.assertFalse(M.objects.exists())
        refusals.flush()
        self.assertEqual(SentBack.objects.get().count, 1)

    def test_one_bind_carries_both_streams(self):
        self.onward()
        status, ours_id = self.send("201000000001")
        self.assertEqual(status, 0)
        msg = Message.objects.get()
        self.assertEqual((str(msg.uuid), msg.client, msg.rate_in, msg.currency), (ours_id, self.dream, Decimal("3"), "EUR"))
        status, ws_id = self.send("447700900123")
        self.assertEqual(status, 0)
        out = M.objects.get()
        self.assertEqual((out.message_id, out.customer, out.smpp_user, out.status), (ws_id, self.sup, self.login, M.QUEUED))
        self.assertEqual(Message.objects.count(), 1)  # the wholesale SMS is not an our-numbers record

    def test_wholesale_with_no_price_is_sent_back_with_their_code_and_only_counted(self):
        self.onward()
        self.assertEqual(self.send("33612345678"), (0x1F7, ""))  # France: no outbound price for this Supplier
        self.assertFalse(M.objects.exists())
        self.assertFalse(Message.objects.exists())
        refusals.flush()
        self.assertEqual((SentBack.objects.get().country, SentBack.objects.get().code), ("FR", "smpp:0x1F7"))

    def test_outbound_login_also_lands_our_numbers(self):
        out_login = SmppUser.objects.create(account=self.sup, title="out", username="mmd2", password="x",
                                            role=SmppUser.WHOLESALE)
        self.assertEqual(self.send("201000000001", out_login)[0], 0)
        self.assertEqual(Message.objects.get().smpp_user, out_login)
        self.assertEqual(self.send("447700900123", out_login)[0], 0)
        self.assertEqual(M.objects.count(), 1)

    def test_query_sm_finds_either_stream_on_one_login(self):
        self.onward()
        _, ours_id = self.send("201000000001")
        _, ws_id = self.send("447700900123")
        for mid in (ours_id, ws_id):
            status, _body = smpp_server.query_state.func(self.login.pk, mid)
            self.assertEqual(status, 0, mid)

    def test_own_use_block_has_money_in_and_no_money_out(self):
        BillingGroup.objects.filter(pk=self.group.pk).update(own_use=True)
        self.send("201000000001")
        msg = Message.objects.get()
        self.assertEqual((msg.rate_in, msg.rate_out), (Decimal("3"), Decimal("0")))

    def test_voice_only_client_dashboard_ignores_other_clients_calls(self):
        """A Client with only voice numbers opens on Voice, whatever other Clients' traffic does."""
        from core.models import Profile
        from inventory.models import Allocation
        voice = Account.objects.create(title="Voice only", is_client=True)
        Allocation.objects.create(number=Number.objects.get(number="201000000002"), channel="voice", client=voice)
        self.client.force_login(make_login("vo", self.tenant, role=Profile.ROLE_CLIENT, account=voice))
        page = self.client.get("/")
        self.assertEqual(page.context["channel"], "voice")
        self.assertTrue(page.context["has_voice"])
        # The SMS-only Client's dashboard shows no Voice switch, before and after someone else's call.
        self.client.force_login(make_login("dr", self.tenant, role=Profile.ROLE_CLIENT, account=self.dream))
        before = self.client.get("/").context
        self.assertEqual((before["channel"], before["has_voice"]), ("sms", False))
        now = timezone.now()
        record_call(uuid="other", number_called="201000000002", start=now, end=now + timedelta(seconds=30),
                    billsec=30, duration=30)
        after = self.client.get("/").context
        self.assertEqual((after["channel"], after["has_voice"]), ("sms", False))

    def test_supplier_traffic_page_filters_each_stream(self):
        self.onward()
        self.send("201000000001")
        self.send("447700900123")
        self.send("33612345678")
        now = timezone.now()
        record_call(uuid="c1", number_called="201000000002", start=now, end=now + timedelta(seconds=60),
                    billsec=60, duration=60)
        self.client.force_login(make_login("boss", self.tenant))
        url = f"/suppliers/traffic/?supplier={self.sup.pk}"
        page = self.client.get(url).content.decode()
        for words in ("Our numbers", "Wholesale: carried on", "Wholesale: sent back", "Egypt", "United Kingdom",
                      "France", "Money in", "Money out"):
            self.assertIn(words, page)
        ours = self.client.get(url + "&stream=ours").context["d"]
        self.assertEqual({r["kind"] for r in ours["rows"]}, {"ours"})
        # SMS and calls are never shown together: SMS by default, calls on their own.
        self.assertEqual({r["channel"] for r in ours["rows"]}, {"sms"})
        calls = self.client.get(url + "&stream=ours&channel=voice").context["d"]
        self.assertEqual({r["channel"] for r in calls["rows"]}, {"voice"})
        self.assertEqual(self.client.get(url + "&channel=all").context["channel"], "sms")
        ws = self.client.get(url + "&stream=wholesale&channel=sms").context["d"]
        self.assertEqual({r["kind"] for r in ws["rows"]}, {"carried", "sent_back"})
        back = self.client.get(url + "&stream=sent_back").context["d"]
        self.assertEqual([(r["country"], r["count"]) for r in back["rows"]], [("France", 1)])
        self.assertEqual(self.client.get(url + "&stream=nonsense").context["stream"], "all")
        self.assertIn("/suppliers/traffic/?supplier=", self.client.get(f"/accounts/{self.sup.pk}/").content.decode())


class SmsAndVoiceNeverMixedTests(TestCase):
    """Jaden, 2026-12-21: SMS and voice stats are never shown added together, on any page."""

    def test_pages_offer_sms_or_voice_only(self):
        from core import dashboard
        from sms import traffic
        self.assertEqual([k for k, _ in dashboard.CHANNELS], ["sms", "voice"])
        self.assertEqual([k for k, _ in traffic.CHANNELS], ["sms", "voice"])

    def test_pick_channel(self):
        from core.dashboard import pick_channel
        self.assertEqual(pick_channel("all", True, True), "sms")
        self.assertEqual(pick_channel(None, False, True), "voice")
        self.assertEqual(pick_channel("voice", True, True), "voice")
        self.assertEqual(pick_channel(None, False, False), "sms")
