"""Calls to any number: a Supplier's calls for numbers that aren't ours carried on to Clients, cheapest
first, with failover, call limits and billing from the Calls rate cards (voice/onward.py).
The real SIP failover (first Client dead, second answers) runs in the GitHub "voice" job."""
from datetime import timedelta
from decimal import Decimal

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from crm.models import Account, OriginationIp, TerminationIp
from core.models import Country
from inventory import ratecards as rc
from tests.base import PortalMixin, make_login
from tests.test_voice_switch import actions, fs_post
from voice import onward
from voice.billing import from_freeswitch_json, record_call
from voice.models import ActiveCall, Call
from voice.onward import RETRY_CAUSES
from voice.routing import authorise

UK_MOBILE = "447700900555"


def card(acc, side, country, rate, at=None):
    d = rc.draft_for(acc, side, channel=rc.VOICE)
    rc.set_line(d, country, None, Decimal(rate))
    rc.publish(d, at or timezone.now() - timedelta(minutes=1))


@override_settings(INGEST_TOKEN="t0k")
class CarryOnTests(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.uk = Country.objects.get(name="United Kingdom")
        self.sup = Account.objects.create(title="Full stream Supplier", is_supplier=True, send_back_sip=503,
                                          voice_onward=True)
        OriginationIp.objects.create(account=self.sup, title="sbc", ip="203.0.113.1")
        card(self.sup, rc.IN, self.uk, "0.0100")
        self.cheap = Account.objects.create(title="Cheap", is_client=True, voice_termination=True,
                                           client_kind="route")
        self.dear = Account.objects.create(title="Dear", is_client=True, voice_termination=True,
                                           client_kind="route")
        self.mid = Account.objects.create(title="Mid", is_client=True, voice_termination=True,
                                           client_kind="route")
        for acc, rate, ip in ((self.cheap, "0.0050", "198.51.100.1"), (self.mid, "0.0080", "198.51.100.3"),
                              (self.dear, "0.0200", "198.51.100.2")):
            card(acc, rc.OUT, self.uk, rate)
            TerminationIp.objects.create(account=acc, title="main", ip=ip)

    def ask(self, to=UK_MOBILE, uuid="u1", ip="203.0.113.1"):
        r = self.client.post("/api/voice/dialplan/?token=t0k", fs_post(to, uuid=uuid, ip=ip))
        self.assertEqual(r.status_code, 200)
        return actions(r.content.decode())

    def retry(self, acts, uuid="u1", **variables):
        self.assertEqual(acts[-1], ("transfer", f"{UK_MOBILE} XML onward"))
        token = dict(acts)["set"].split("=", 1)[1]
        data = fs_post(UK_MOBILE, uuid=uuid, context="onward", variable_switch_next=token, **variables)
        response = self.client.post("/api/voice/dialplan/?token=t0k", data)
        self.assertEqual(response.status_code, 200)
        return actions(response.content.decode())

    def test_slot_taken_after_plan(self):
        from unittest.mock import patch
        Account.objects.filter(pk=self.cheap.pk).update(voice_channels=1)
        stale = onward.plan(self.sup, UK_MOBILE)
        self.assertEqual(stale.legs[0].client_id, self.cheap.pk)
        self.ask(uuid="other")
        with patch.object(onward, "plan", return_value=stale):
            acts = self.ask()
        self.assertEqual(ActiveCall.objects.get(uuid="u1").client_id, self.mid.pk)
        self.assertEqual(dict(acts)["bridge"], f"sofia/external/{UK_MOBILE}@198.51.100.3")

    def test_last_client_reply_when_remaining_slots_disappear(self):
        Account.objects.filter(pk__in=[self.mid.pk, self.cheap.pk]).update(voice_channels=1)
        for code, name, cause in [(404, "UNALLOCATED_NUMBER", 1), (503, "NORMAL_TEMPORARY_FAILURE", 41)]:
            with self.subTest(code=code):
                first = self.ask()
                self.ask(uuid="other")  # Mid fills while Cheap is ringing.
                reply = self.retry(first, variable_last_bridge_proto_specific_hangup_cause=f"sip:{code}",
                                   variable_last_bridge_hangup_cause=name)
                self.assertEqual(dict(reply)["respond"].split()[0], str(code))
                self.assertIn(("set", f"sip_rh_Reason=Q.850;cause={cause}"), reply)
                self.assertIn(("set", f"switch_sip_code={code}"), reply)
                self.assertNotIn("bridge", dict(reply))
                self.assertFalse(any(v.startswith("switch_refused=") for k, v in reply if k == "set"))
                self.assertFalse(ActiveCall.objects.filter(uuid="u1").exists())
                self.client.post("/api/voice/hangup/?token=t0k", {"uuid": "other"})

    def test_all_slots_lost_before_first_bridge_use_local_refusal(self):
        from unittest.mock import patch
        Account.objects.filter(pk__in=[self.mid.pk, self.cheap.pk]).update(voice_channels=1)
        stale = onward.plan(self.sup, UK_MOBILE)
        self.ask(uuid="busy-one")
        self.ask(uuid="busy-two")
        with patch.object(onward, "plan", return_value=stale):
            reply = self.ask()
        self.assertIn(("respond", "503 Service Unavailable"), reply)
        self.assertIn(("set", "sip_rh_Reason=Q.850;cause=34"), reply)
        self.assertNotIn("bridge", dict(reply))

    def test_invalid_menu_and_onward_retry_keep_separate_reservations(self):
        from unittest.mock import patch
        from voice.models import Ivr

        Account.objects.filter(pk=self.sup.pk).update(voice_invalid_ivr=True, voice_channels_in=2)
        Ivr.objects.create(title="Synthetic", greeting_file="/media/test.wav", for_invalid_numbers=True)
        menu = self.ask("44123", uuid="menu")
        self.assertIn(("answer", ""), menu)
        self.assertNotIn("bridge", dict(menu))
        self.assertNotIn("transfer", dict(menu))
        # The fictional UK fixture is reserved for drama, so simulate a valid classification.
        with patch("voice.validity.check", return_value=("", "GB")) as check:
            first = self.ask()
            self.assertEqual(ActiveCall.objects.get(uuid="u1").client_id, self.cheap.pk)
            second = self.retry(first)
            check.assert_called_once_with(UK_MOBILE)
        self.assertIn("bridge", dict(second))
        self.assertNotIn("answer", dict(second))
        self.assertEqual(ActiveCall.objects.get(uuid="u1").client_id, self.mid.pk)
        self.assertIsNone(ActiveCall.objects.get(uuid="menu").client_id)

    def test_combined_priced_unpriced_and_carried_calls(self):
        from unittest.mock import patch
        from voice.models import Ivr

        Account.objects.filter(pk=self.sup.pk).update(voice_invalid_ivr=True, voice_channels_in=2)
        menu = Ivr.objects.create(title="Synthetic", greeting_file="/media/test.wav", for_invalid_numbers=True)
        # Simulate a valid classification only for the reserved fictional UK handset.
        with patch("voice.validity.check", return_value=("", "GB")):
            first = self.ask()
        self.assertIn("bridge", dict(first))
        self.assertEqual(ActiveCall.objects.get(uuid="u1").client_id, self.cheap.pk)
        unpriced = self.ask("6919111", uuid="unpriced")
        self.assertIn(("respond", "503 Service Unavailable"), unpriced)
        self.assertNotIn("answer", dict(unpriced))
        self.assertNotIn("bridge", dict(unpriced))
        self.assertFalse(ActiveCall.objects.filter(uuid="unpriced").exists())
        priced = self.ask("44123", uuid="priced")
        self.assertIn(("set", f"switch_ivr={menu.pk}"), priced)
        self.assertIn(("answer", ""), priced)
        self.assertNotIn("bridge", dict(priced))
        self.assertIn("bridge", dict(self.retry(first)))
        self.assertEqual(ActiveCall.objects.get(uuid="u1").client_id, self.mid.pk)
        self.assertIsNone(ActiveCall.objects.get(uuid="priced").client_id)

    def test_move_only_on_retry(self):
        Account.objects.filter(pk__in=[self.mid.pk, self.cheap.pk]).update(voice_channels=1)
        first = self.ask()
        self.assertEqual(sum(k == "bridge" for k, _ in first), 1)
        self.assertEqual(ActiveCall.objects.get(uuid="u1").client_id, self.cheap.pk)
        self.assertNotIn("bridge", dict(self.retry(first, "wrong")))
        second = self.retry(first)
        self.assertEqual(dict(second)["bridge"], f"sofia/external/{UK_MOBILE}@198.51.100.3")
        self.assertEqual(onward.live_calls([self.cheap.pk, self.mid.pk]), {self.mid.pk: 1})
        self.assertNotIn("bridge", dict(self.retry(first)))
        self.assertEqual(dict(self.ask(uuid="other"))["bridge"], f"sofia/external/{UK_MOBILE}@198.51.100.1")

    def test_busy_fallback_skipped_and_hangup_cannot_resurrect(self):
        Account.objects.filter(pk=self.sup.pk).update(voice_allow_loss=True)
        Account.objects.filter(pk__in=[self.mid.pk, self.cheap.pk]).update(voice_channels=1)
        first = self.ask()
        self.ask(uuid="other")
        self.assertEqual(dict(self.retry(first))["bridge"], f"sofia/external/{UK_MOBILE}@198.51.100.2")
        more = self.ask(uuid="ended")
        self.client.post("/api/voice/hangup/?token=t0k", {"uuid": "ended"})
        self.assertNotIn("bridge", dict(self.retry(more, "ended")))
        self.assertFalse(ActiveCall.objects.filter(uuid="ended").exists())

    def test_unsupported_tls_address_is_skipped_without_downgrade(self):
        target = TerminationIp.objects.get(account=self.cheap, priority=1)
        from django.core.exceptions import ValidationError
        target.transport = "tls"
        with self.assertRaises(ValidationError):
            target.full_clean()
        TerminationIp.objects.filter(pk=target.pk).update(transport="tls")
        acts = self.ask(uuid="invalid-tls")
        self.assertEqual([value for key, value in acts if key == "bridge"],
                         ["sofia/external/447700900555@198.51.100.3"])

    def test_caller_format_is_local_to_each_bridge_leg(self):
        cases = [
            ("", "+442079460001", ""),
            ("digits", "+442079460001", "442079460001"),
            ("plus", "00442079460001", "+442079460001"),
            ("national", "442079460001", "02079460001"),
            ("plus", "anonymous", ""),
            ("digits", "Withheld", ""),
            ("national", "Brand123", ""),
            ("plus", "123]sofia/external/456", ""),
            ("plus", "１２３", ""),
        ]
        for index, (fmt, caller, expected) in enumerate(cases):
            with self.subTest(fmt=fmt, caller=caller):
                TerminationIp.objects.filter(account=self.cheap, priority=1).update(caller_id_format=fmt)
                data = fs_post(UK_MOBILE, uuid=f"cli-{index}", caller=caller)
                response = self.client.post("/api/voice/dialplan/?token=t0k", data)
                self.assertEqual(response.status_code, 200)
                first = actions(response.content.decode())
                bridges = [v for k, v in first + self.retry(first, data["Unique-ID"]) if k == "bridge"]
                prefix = f"[origination_caller_id_number={expected}]" if expected else ""
                self.assertEqual(bridges, [prefix + f"sofia/external/{UK_MOBILE}@198.51.100.1",
                                           f"sofia/external/{UK_MOBILE}@198.51.100.3"])

    def test_per_address_trunk_settings(self):
        for fmt, digits, transport, suffix in (
            ("", "447700900555", "", ""),
            ("plus", "+447700900555", "tcp", ";transport=tcp"),
            ("00", "00447700900555", "tcp", ";transport=tcp"),
            ("national", "07700900555", "", ""),
        ):
            with self.subTest(fmt=fmt):
                TerminationIp.objects.filter(account=self.cheap, priority=1).update(
                    tech_prefix="1234#", number_format=fmt, transport=transport)
                acts = self.ask(uuid="trunk-" + fmt)
                bridges = [v for k, v in acts if k == "bridge"]
                self.assertEqual(bridges[0], f"sofia/external/1234#{digits}@198.51.100.1{suffix}")
                self.assertIn(("set", "switch_route_number=447700900555"), acts)

    def test_cheapest_first_dearer_than_money_in_left_out(self):
        acts = self.ask()
        acts += self.retry(acts)
        bridges = [d for a, d in acts if a == "bridge"]
        self.assertEqual(bridges, [f"sofia/external/{UK_MOBILE}@198.51.100.1", f"sofia/external/{UK_MOBILE}@198.51.100.3"])
        self.assertIn(("set", f"continue_on_fail={RETRY_CAUSES}"), acts)
        self.assertIn(("set", f"switch_onward_supplier={self.sup.pk}"), acts)
        # The Client named just before each bridge is the one being tried.
        sets = [d for a, d in acts if a == "set" and d.startswith("switch_onward_client=")]
        self.assertEqual(sets, [f"switch_onward_client={self.cheap.pk}", f"switch_onward_client={self.mid.pk}"])
        # Only intermediate Clients may trigger another bridge. Preserve the last answer.
        self.assertEqual(acts[-3], ("set", "continue_on_fail=false"))
        self.assertEqual(acts[-1], ("bridge", bridges[-1]))
        self.assertFalse(any(app == "respond" for app, _ in acts))
        self.assertNotIn("USER_BUSY", RETRY_CAUSES)
        self.assertNotIn("NO_ANSWER", RETRY_CAUSES)

    def test_allow_loss_puts_dearer_clients_last(self):
        Account.objects.filter(pk=self.sup.pk).update(voice_allow_loss=True)
        first = self.ask()
        second = self.retry(first)
        bridges = [d for a, d in first + second + self.retry(second) if a == "bridge"]
        self.assertEqual([b.split("@")[1] for b in bridges], ["198.51.100.1", "198.51.100.3", "198.51.100.2"])

    def test_off_by_default_sends_back(self):
        Account.objects.filter(pk=self.sup.pk).update(voice_onward=False)
        self.assertEqual(self.ask()[-1], ("respond", "503 Service Unavailable"))
        self.assertFalse([a for a, _ in self.ask(uuid="u2") if a == "bridge"])

    def test_only_clients_that_take_calls_to_any_number(self):
        Account.objects.filter(pk__in=[self.cheap.pk, self.mid.pk]).update(voice_termination=False)
        d = authorise(uuid="u1", to=UK_MOBILE, from_ip="203.0.113.1")
        self.assertFalse(d.allow)  # Dear is the only one left, and costs more than the Supplier pays
        self.assertEqual(d.sip_code, 503)  # the Supplier's send-back code
        self.assertIn("more than", d.reason)

    def test_country_not_on_supplier_card_is_sent_back(self):
        d = authorise(uuid="u1", to="33612345678", from_ip="203.0.113.1")
        self.assertFalse(d.allow)
        self.assertEqual(d.sip_code, 503)
        self.assertIn("isn't on", d.reason)

    def test_unknown_ip_is_never_carried(self):
        d = authorise(uuid="u1", to=UK_MOBILE, from_ip="192.0.2.99")
        self.assertFalse(d.allow)

    def test_client_at_channel_limit_is_skipped(self):
        Account.objects.filter(pk=self.cheap.pk).update(voice_channels=1)
        self.assertTrue(authorise(uuid="a", to=UK_MOBILE, from_ip="203.0.113.1").allow)
        self.assertEqual(ActiveCall.objects.get(uuid="a").client_id, self.cheap.pk)
        d = authorise(uuid="b", to=UK_MOBILE, from_ip="203.0.113.1")
        self.assertEqual([leg.client_id for leg in d.legs], [self.mid.pk])
        # Hung up: Cheap is free again.
        self.client.post("/api/voice/hangup/?token=t0k", {"uuid": "a"})
        d = authorise(uuid="c", to=UK_MOBILE, from_ip="203.0.113.1")
        self.assertEqual(d.legs[0].client_id, self.cheap.pk)

    def test_supplier_calls_per_second(self):
        from unittest import mock
        Account.objects.filter(pk=self.sup.pk).update(voice_cps=2)
        with mock.patch("time.time", return_value=1_800_000_000.5):  # all three in the same second
            got = [authorise(uuid=f"c{i}", to=UK_MOBILE, from_ip="203.0.113.1") for i in range(3)]
        self.assertEqual([d.allow for d in got], [True, True, False])
        self.assertEqual(got[2].sip_code, 503)

    def test_record_and_bill_the_client_that_took_it(self):
        start = timezone.now().replace(microsecond=0)
        us = int(start.timestamp() * 1_000_000)
        data = from_freeswitch_json({"variables": {
            "uuid": "carried-1", "destination_number": UK_MOBILE, "caller_id_number": "15551230000",
            "start_uepoch": str(us), "answer_uepoch": str(us + 2_000_000), "end_uepoch": str(us + 63_000_000),
            "billsec": "61", "duration": "63", "sip_network_ip": "203.0.113.1", "hangup_cause": "NORMAL_CLEARING",
            "switch_onward_supplier": str(self.sup.pk), "switch_onward_client": str(self.mid.pk)}})
        record_call(**data)
        c = Call.objects.get(uuid="carried-1")
        self.assertEqual((c.supplier, c.client, c.currency), (self.sup, self.mid, "GBP"))
        self.assertEqual(c.billable_seconds, 61)  # 1/1 by default
        self.assertEqual(c.rate_in, Decimal("0.01"))
        self.assertEqual(c.rate_out, Decimal("0.008"))
        self.assertEqual(c.due_in, Decimal("0.01017"))
        self.assertEqual(c.due_out, Decimal("0.00813"))
        self.assertEqual(c.service, "Carried on")

    def test_carried_calls_bill_per_second(self):
        """Jaden, 21 Dec 2026: wholesale is billed 1/1; increments are only chosen on billing groups."""
        us = int(timezone.now().timestamp() * 1_000_000)
        record_call(**from_freeswitch_json({"variables": {
            "uuid": "carried-2", "destination_number": UK_MOBILE, "start_uepoch": str(us),
            "answer_uepoch": str(us), "end_uepoch": str(us + 61_000_000), "billsec": "61",
            "switch_onward_supplier": str(self.sup.pk), "switch_onward_client": str(self.cheap.pk)}}))
        self.assertEqual(Call.objects.get(uuid="carried-2").billable_seconds, 61)

    def test_unanswered_carried_call_costs_nothing(self):
        us = int(timezone.now().timestamp() * 1_000_000)
        record_call(**from_freeswitch_json({"variables": {
            "uuid": "carried-3", "destination_number": UK_MOBILE, "start_uepoch": str(us),
            "end_uepoch": str(us + 5_000_000), "billsec": "0", "hangup_cause": "USER_BUSY",
            "switch_onward_supplier": str(self.sup.pk), "switch_onward_client": str(self.cheap.pk)}}))
        c = Call.objects.get(uuid="carried-3")
        self.assertEqual((c.due_in, c.due_out, c.client), (0, 0, self.cheap))

    def test_account_form_shows_the_settings_by_role(self):
        owner = make_login("own", self.tenant)
        self.client.force_login(owner)
        page = self.client.get(f"/accounts/{self.sup.pk}/edit/").content.decode()
        self.assertIn("voice_onward", page)
        self.assertNotIn('name="voice_termination"', page)
        page = self.client.get(f"/accounts/{self.cheap.pk}/edit/").content.decode()
        self.assertIn('name="voice_termination"', page)
        self.assertNotIn('name="voice_onward"', page)


@override_settings(INGEST_TOKEN="t0k")
class OwnNumbersOnFullStreamTrunk(PortalMixin, TestCase):
    """Jaden, 18 Dec 2026: a wholesale Supplier with carry-on switched on can also give us some numbers of our
    own. On the same trunk, calls to those numbers are ours (connected to the Client they're allocated to and
    billed through the billing group); everything else is carried on as wholesale."""

    def setUp(self):
        from core.models import Currency, PaymentTerms
        from inventory import services
        from inventory.models import BillingGroup, BillingGroupRate, Number
        call_command("seed_lookups", verbosity=0)
        uk = Country.objects.get(name="United Kingdom")
        terms = PaymentTerms.objects.get(title="30/45")
        self.sup = Account.objects.create(title="Full stream Supplier", is_supplier=True, send_back_sip=503,
                                          voice_onward=True)
        OriginationIp.objects.create(account=self.sup, title="sbc", ip="203.0.113.1")
        card(self.sup, rc.IN, uk, "0.0100")
        self.route = Account.objects.create(title="Route", is_client=True, voice_termination=True,
                                            client_kind="route")
        card(self.route, rc.OUT, uk, "0.0050")
        TerminationIp.objects.create(account=self.route, title="main", ip="198.51.100.9")
        self.ours = Account.objects.create(title="Numbers Client", is_client=True, client_kind="numbers")
        TerminationIp.objects.create(account=self.ours, title="pbx", ip="192.0.2.50")
        g = BillingGroup.objects.create(supplier=self.sup, title="Our UK block", routing_type="voice", country=uk,
                                        currency=Currency.objects.get(code="GBP"))
        BillingGroupRate.objects.create(billing_group=g, channel="voice", slot=1, payment_terms=terms,
                                        rate_in=Decimal("0.06"), rate_out=Decimal("0.04"))
        services.add_numbers(g, ["442079460000"])
        services.allocate(Number.objects.filter(number="442079460000"), self.ours, terms)

    def acts(self, to):
        r = self.client.post("/api/voice/dialplan/?token=t0k", fs_post(to, ip="203.0.113.1"))
        self.assertEqual(r.status_code, 200)
        return actions(r.content.decode())

    def test_call_to_our_number_goes_to_its_client_not_carried_on(self):
        acts = self.acts("442079460000")
        b = dict(acts).get("bridge", "")
        self.assertIn("192.0.2.50", b)
        self.assertNotIn("198.51.100.9", b)
        # Not marked as carried on, so its call record is billed through the billing group.
        self.assertFalse([d for a, d in acts if a == "set" and d.startswith("switch_onward_")])

    def test_call_to_any_other_number_is_carried_on(self):
        acts = self.acts(UK_MOBILE)
        b = dict(acts).get("bridge", "")
        self.assertIn("198.51.100.9", b)
        self.assertNotIn("192.0.2.50", b)
        # These are what FreeSWITCH puts on the call record, which the billing test below feeds in.
        self.assertIn(("set", f"switch_onward_supplier={self.sup.pk}"), acts)
        self.assertIn(("set", f"switch_onward_client={self.route.pk}"), acts)

    def test_each_stream_is_billed_its_own_way(self):
        start = timezone.now().replace(microsecond=0)
        us = int(start.timestamp() * 1_000_000)

        def cdr(uuid, to, **extra):
            record_call(**from_freeswitch_json({"variables": {
                "uuid": uuid, "destination_number": to, "caller_id_number": "15551230000",
                "start_uepoch": str(us), "answer_uepoch": str(us + 1_000_000), "end_uepoch": str(us + 61_000_000),
                "billsec": "60", "duration": "61", "sip_network_ip": "203.0.113.1",
                "hangup_cause": "NORMAL_CLEARING", **extra}}))
        cdr("ours-1", "442079460000")
        cdr("carried-1", UK_MOBILE, switch_onward_supplier=str(self.sup.pk), switch_onward_client=str(self.route.pk))
        ours, carried = Call.objects.get(uuid="ours-1"), Call.objects.get(uuid="carried-1")
        self.assertEqual((ours.supplier, ours.client, ours.rate_in, ours.rate_out),
                         (self.sup, self.ours, Decimal("0.06"), Decimal("0.04")))
        self.assertIsNotNone(ours.number)
        self.assertEqual((carried.supplier, carried.client, carried.rate_in, carried.rate_out, carried.service),
                         (self.sup, self.route, Decimal("0.01"), Decimal("0.005"), "Carried on"))

    def test_supplier_prefix_national_and_caller_matching(self):
        origin = OriginationIp.objects.get(account=self.sup)
        origin.strip_prefix = "1234#"
        origin.save()
        decision = authorise(uuid="prefix", to="1234#442079460000", from_ip=origin.ip)
        self.assertEqual(decision.client, str(self.ours))
        origin.number_format = "national"
        origin.country = Country.objects.get(name="United Kingdom")
        origin.save()
        for index, dialled in enumerate(("02079460000", "1234#02079460000", "+442079460000", "00442079460000")):
            with self.subTest(dialled=dialled):
                decision = authorise(uuid=f"national-{index}", to=dialled, from_ip=origin.ip)
                self.assertEqual(decision.client, str(self.ours))
        origin.ip_type = "A"
        origin.save()
        decision = authorise(uuid="caller", caller="1234#02079460000", to="07700900555", from_ip=origin.ip)
        self.assertEqual(decision.client, str(self.ours))

    def test_unconfigured_trunk_does_not_guess_country_or_strip_prefix(self):
        from django.core.exceptions import ValidationError
        origin = OriginationIp.objects.get(account=self.sup)
        for index, dialled in enumerate(("02079460000", "1234#442079460000")):
            decision = authorise(uuid=f"default-{index}", to=dialled, from_ip=origin.ip)
            self.assertFalse(decision.allow)
            self.assertEqual(decision.sip_code, 503)
        origin.number_format = "national"
        origin.strip_prefix = "unsafe!"
        with self.assertRaises(ValidationError) as error:
            origin.full_clean()
        self.assertIn("country", error.exception.message_dict)
        self.assertIn("strip_prefix", error.exception.message_dict)

    def test_national_call_and_records_use_international_destination(self):
        origin = OriginationIp.objects.get(account=self.sup)
        origin.number_format = "national"
        origin.country = Country.objects.get(name="United Kingdom")
        origin.strip_prefix = "1234#"
        origin.save()
        raw = "1234#07700900555"
        decision = authorise(uuid="national-route", to=raw, from_ip=origin.ip)
        self.assertEqual(decision.number, UK_MOBILE)
        self.assertEqual(decision.legs[0].client_id, self.route.pk)
        for uuid, dialled, dest, client, rate, extra in (
            ("national-route", raw, UK_MOBILE, self.route, "0.01",
             dict(switch_onward_supplier=str(self.sup.pk), switch_onward_client=str(self.route.pk))),
            ("national-ours", "1234#02079460000", "442079460000", self.ours, "0.06", {}),
        ):
            us = int(timezone.now().timestamp() * 1_000_000)
            record_call(**from_freeswitch_json({"variables": {
                "uuid": uuid, "destination_number": dialled, "sip_network_ip": origin.ip,
                "start_uepoch": str(us), "answer_uepoch": str(us + 1_000_000), "end_uepoch": str(us + 61_000_000),
                "billsec": "60", "duration": "61", "hangup_cause": "NORMAL_CLEARING", **extra}}))
            call = Call.objects.get(uuid=uuid)
            self.assertEqual((call.raw_number_called, call.number_called), (dialled, dest))
            self.assertEqual((call.client, call.rate_in), (client, Decimal(rate)))
