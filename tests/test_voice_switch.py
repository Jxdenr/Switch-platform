"""The voice switch's call setup (FreeSWITCH asks /api/voice/dialplan/) and the pretend-call setup.
The real SIP call is made by the "Voice switch makes a real test call" job on GitHub
(scripts/voice-test-call.sh), which needs Docker."""
import xml.etree.ElementTree as ET
from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone

from core import tenancy
from core.models import Country, Currency, PaymentTerms
from crm.models import Account, OriginationIp, TerminationIp
from inventory import services
from inventory.models import BillingGroup, BillingGroupRate, Number
from tests.base import PortalMixin
from voice.billing import from_freeswitch_json, record_call
from voice.models import Call


def fs_post(to, uuid="u1", caller="447700900123", ip="203.0.113.1", context="public", **extra):
    """What mod_xml_curl posts for a new call (the fields we read, plus some noise)."""
    d = {"section": "dialplan", "tag_name": "", "key_name": "", "key_value": "", "Event-Name": "REQUEST_PARAMS",
         "Core-UUID": "core-1", "Unique-ID": uuid, "Hunt-Context": context, "Hunt-Destination-Number": to,
         "Hunt-Caller-ID-Number": caller, "Hunt-Network-Addr": ip, "Caller-Destination-Number": to}
    d.update(extra)
    return d


def actions(xml):
    root = ET.fromstring(xml)
    return [(a.get("application"), a.get("data")) for a in root.iter("action")]


@override_settings(INGEST_TOKEN="t0k")
class DialplanTests(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        terms = PaymentTerms.objects.get(title="30/45")
        self.sup = Account.objects.create(title="Sup", is_supplier=True)
        self.cli = Account.objects.create(title="Cli ${x}", is_client=True)
        self.g = BillingGroup.objects.create(supplier=self.sup, title="Voice", routing_type="voice",
                                             country=Country.objects.get(name="United Kingdom"),
                                             currency=Currency.objects.get(code="GBP"))
        BillingGroupRate.objects.create(billing_group=self.g, channel="voice", slot=1, payment_terms=terms,
                                        rate_in=Decimal("0.06"), rate_out=Decimal("0.04"))
        services.add_numbers(self.g, ["442079460000", "442079460001"])
        services.allocate(Number.objects.filter(number="442079460000"), self.cli, terms)
        TerminationIp.objects.create(account=self.cli, title="backup", ip="198.51.100.2:5080", priority=2)
        TerminationIp.objects.create(account=self.cli, title="main", ip="198.51.100.1", priority=1)

    def ask(self, data, token="t0k"):
        return self.client.post(f"/api/voice/dialplan/?token={token}", data)

    def test_unsupported_tls_address_is_skipped_without_downgrade(self):
        target = TerminationIp.objects.get(account=self.cli, priority=1)
        from django.core.exceptions import ValidationError
        target.transport = "tls"
        with self.assertRaises(ValidationError):
            target.full_clean()
        TerminationIp.objects.filter(pk=target.pk).update(transport="tls")
        acts = actions(self.ask(fs_post("442079460000", uuid="invalid-tls")).content)
        self.assertEqual([value for key, value in acts if key == "bridge"],
                         ["sofia/external/442079460000@198.51.100.2:5080"])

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
                TerminationIp.objects.filter(account=self.cli, priority=1).update(caller_id_format=fmt)
                data = fs_post("442079460000", uuid=f"cli-{index}", caller=caller)
                response = self.ask(data)
                self.assertEqual(response.status_code, 200)
                bridges = [v for k, v in actions(response.content.decode()) if k == "bridge"]
                prefix = f"[origination_caller_id_number={expected}]" if expected else ""
                self.assertEqual(bridges, [prefix + "sofia/external/442079460000@198.51.100.1"
                                           "|sofia/external/442079460000@198.51.100.2:5080"])

    def test_per_address_trunk_settings(self):
        for fmt, digits, transport, suffix in (
            ("", "442079460000", "", ""),
            ("plus", "+442079460000", "tcp", ";transport=tcp"),
            ("00", "00442079460000", "tcp", ";transport=tcp"),
            ("national", "02079460000", "", ""),
        ):
            with self.subTest(fmt=fmt):
                TerminationIp.objects.filter(account=self.cli, priority=1).update(
                    tech_prefix="1234#", number_format=fmt, transport=transport)
                acts = actions(self.ask(fs_post("442079460000", uuid="trunk-" + fmt)).content)
                bridges = [v for k, v in acts if k == "bridge"]
                self.assertEqual(bridges[0], f"sofia/external/1234#{digits}@198.51.100.1{suffix}|sofia/external/442079460000@198.51.100.2:5080")
                self.assertIn(("set", "switch_route_number=442079460000"), acts)

    def test_invalid_trunk_settings_are_never_dialled(self):
        from django.core.exceptions import ValidationError
        target = TerminationIp.objects.get(account=self.cli, priority=1)
        for prefix in ("9|", "9,", "9{", "9\n"):
            target.tech_prefix = prefix
            with self.assertRaises(ValidationError):
                target.full_clean()
        for field in ("tech_prefix", "transport", "number_format"):
            TerminationIp.objects.filter(pk=target.pk).update(**{field: "9|"})
            acts = actions(self.ask(fs_post("442079460000", uuid=field)).content)
            self.assertEqual(dict(acts)["bridge"], "sofia/external/442079460000@198.51.100.2:5080")
            TerminationIp.objects.filter(pk=target.pk).update(**{field: ""})

    def test_allowed_call_bridges_to_termination_ips_in_order(self):
        r = self.ask(fs_post("+442079460000"))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Content-Type"], "text/xml")
        root = ET.fromstring(r.content)
        self.assertEqual(root.find("section").get("name"), "dialplan")
        self.assertEqual(root.find("section/context").get("name"), "public")
        acts = dict(actions(r.content))
        self.assertEqual(acts["bridge"], "sofia/external/442079460000@198.51.100.1|"
                                         "sofia/external/442079460000@198.51.100.2:5080")
        self.assertIn(("set", "hangup_after_bridge=true"), actions(r.content))

    def test_refusal_reason_matches_sip_status(self):
        from unittest.mock import patch
        from voice.routing import Decision
        for code, cause in ((403, 21), (404, 1), (480, 18), (486, 17), (503, 34)):
            with self.subTest(code=code), patch("voice.dialplan.authorise", return_value=Decision(False, sip_code=code)):
                acts = actions(self.ask(fs_post("442079460001")).content)
                self.assertIn(("set", f"sip_rh_Reason=Q.850;cause={cause}"), acts)
                self.assertEqual(acts[-1][0], "respond")
                self.assertTrue(acts[-1][1].startswith(str(code)))

    def test_refused_calls_get_a_real_sip_code(self):
        acts = actions(self.ask(fs_post("442079460001")).content)  # not allocated
        self.assertIn(("respond", "404 Not Found"), acts)
        self.assertIn(("set", "switch_sip_code=404"), acts)
        OriginationIp.objects.create(account=self.sup, title="sbc", ip="203.0.113.1")
        acts = actions(self.ask(fs_post("442079460000", ip="192.0.2.50")).content)
        self.assertIn(("respond", "403 Forbidden"), acts)

    def test_not_a_call_setup_question(self):
        for data in (fs_post("442079460000", context="testclient"), {**fs_post("442079460000"), "section": "directory"},
                     fs_post("")):
            self.assertIn(b'status="not found"', self.ask(data).content)
        self.assertEqual(self.ask(fs_post("442079460000"), token="nope").status_code, 403)
        self.assertEqual(self.client.get("/api/voice/dialplan/?token=t0k").status_code, 405)

    def test_nothing_from_the_call_or_portal_can_reach_the_switch_as_a_command(self):
        # FreeSWITCH would expand ${...} (and ${api(...)} runs a command) in what we send it.
        xml = self.ask(fs_post("44${system(rm -rf /)}", caller="${evil}")).content.decode()
        self.assertNotIn("${", xml)
        TerminationIp.objects.create(account=self.cli, title="sneaky", ip="1.2.3.4,sofia/external/999@6.6.6.6",
                                     priority=0)
        TerminationIp.objects.create(account=self.cli, title="sneaky2", ip="{absolute_codec_string=x}1.2.3.4",
                                     priority=0)
        bridge = dict(actions(self.ask(fs_post("442079460000")).content))["bridge"]
        self.assertNotIn("6.6.6.6", bridge)
        self.assertNotIn("{", bridge)
        self.assertTrue(bridge.startswith("sofia/external/442079460000@198.51.100.1|"))

    @override_settings(APP_ENV="staging")
    def test_test_copy_never_sends_calls_to_outside_addresses(self):
        TerminationIp.objects.all().delete()
        TerminationIp.objects.create(account=self.cli, title="real", ip="8.8.8.8")
        acts = actions(self.ask(fs_post("442079460000")).content)
        self.assertIn(("respond", "480 Temporarily Unavailable"), acts)
        TerminationIp.objects.create(account=self.cli, title="here", ip="127.0.0.1:5092", priority=2)
        self.assertEqual(dict(actions(self.ask(fs_post("442079460000")).content))["bridge"],
                         "sofia/external/442079460000@127.0.0.1:5092")

    def test_refused_call_record_keeps_our_sip_code(self):
        now = int(timezone.now().timestamp() * 1_000_000)
        data = from_freeswitch_json({"variables": {
            "uuid": "r1", "destination_number": "442079460001", "caller_id_number": "447700900123",
            "start_uepoch": str(now), "end_uepoch": str(now), "billsec": "0", "duration": "0",
            "hangup_cause": "NORMAL_CLEARING", "hangup_cause_q850": "16", "switch_sip_code": "404",
            "sip_network_ip": "203.0.113.1"}})
        self.assertEqual(data["sip_code"], 404)
        with tenancy.all_tenants():
            c = record_call(**data)
        self.assertEqual((c.sip_code, c.client, c.due_out), (404, None, 0))


class VoiceTestSetupTests(TestCase):
    @override_settings(APP_ENV="staging")
    def test_pretend_carrier_and_client(self):
        import tempfile
        from pathlib import Path
        from unittest import mock
        media = tempfile.mkdtemp()
        fake = lambda text, voice, tenant: str(Path(media) / f"{abs(hash(text))}.wav")  # noqa: E731
        out = StringIO()
        with override_settings(VOICE_MEDIA_DIR=media), mock.patch("voice.ivr.speak", side_effect=fake):
            call_command("voice_test_setup", "--client-port", "5092", stdout=out)
            call_command("voice_test_setup", "--client-port", "5092", stdout=out)  # safe to run twice
        self.assertIn("MENU=442079460992", out.getvalue())
        self.assertIn("ANSWERED=442079460990", out.getvalue())
        with tenancy.all_tenants():
            from voice.routing import authorise
            d = authorise(uuid="x", to="442079460990", from_ip="127.0.0.1")
            self.assertEqual((d.allow, d.targets), (True, ["127.0.0.1:5092"]))
            self.assertEqual(authorise(uuid="y", to="442079460991", from_ip="127.0.0.1").sip_code, 404)
        since = timezone.now().isoformat()
        with self.assertRaises(CommandError):
            call_command("voice_test_setup", "--check", since, stdout=StringIO())
        now = int(timezone.now().timestamp() * 1_000_000)
        with tenancy.all_tenants():
            record_call(**from_freeswitch_json({"variables": {
                "uuid": "a", "destination_number": "442079460990", "start_uepoch": str(now),
                "answer_uepoch": str(now), "end_uepoch": str(now + 3_000_000), "billsec": "3", "duration": "3",
                "hangup_cause": "NORMAL_CLEARING", "hangup_cause_q850": "16", "sip_network_ip": "127.0.0.1"}}))
            record_call(**from_freeswitch_json({"variables": {
                "uuid": "b", "destination_number": "442079460991", "start_uepoch": str(now),
                "end_uepoch": str(now), "billsec": "0", "switch_sip_code": "404", "sip_network_ip": "127.0.0.1"}}))
            # not ours: sent back with the pretend carrier's 503, and kept
            d = authorise(uuid="z", to="442079469999", from_ip="127.0.0.1")
            self.assertEqual((d.allow, d.sip_code), (False, 503))
            record_call(**from_freeswitch_json({"variables": {
                "uuid": "c", "destination_number": "442079469999", "start_uepoch": str(now),
                "end_uepoch": str(now), "billsec": "0", "switch_sip_code": "503", "sip_network_ip": "127.0.0.1"}}))
            # the phone menu: key 1 to the client, key 9 a voicemail
            from voice.models import Ivr
            from crm.models import Account
            menu = Ivr.unscoped.get(title="Test menu")
            cli = Account.unscoped.get(title="Pretend client")
            self.assertEqual(authorise(uuid="m", to="442079460992", from_ip="127.0.0.1").ivr, menu.pk)
            record_call(**from_freeswitch_json({"variables": {
                "uuid": "d", "destination_number": "442079460992", "start_uepoch": str(now),
                "answer_uepoch": str(now), "bridge_uepoch": str(now + 4_000_000), "end_uepoch": str(now + 7_000_000),
                "billsec": "7", "switch_ivr": str(menu.pk), "switch_ivr_key": "1", "switch_ivr_client": str(cli.pk),
                "sip_network_ip": "127.0.0.1"}}))
            folder = Path(media) / "voicemail"
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "e.wav").write_bytes(b"RIFF" + b"\x00" * 2000)
            with override_settings(VOICE_MEDIA_DIR=media):
                record_call(**from_freeswitch_json({"variables": {
                    "uuid": "e", "destination_number": "442079460992", "start_uepoch": str(now),
                    "answer_uepoch": str(now), "end_uepoch": str(now + 9_000_000), "billsec": "9",
                    "switch_ivr": str(menu.pk), "switch_ivr_key": "9", "switch_voicemail": str(folder / "e.wav"),
                    "sip_network_ip": "127.0.0.1"}}))
            # calls to any number: France goes to the dead Client first, then the pretend client
            d = authorise(uuid="f", to="33699980000", from_ip="127.0.0.1")
            self.assertEqual([leg.client for leg in d.legs], ["Pretend dead client", "Pretend client"])
            sup = Account.unscoped.get(title="Pretend carrier")
            record_call(**from_freeswitch_json({"variables": {
                "uuid": "f", "destination_number": "33699980000", "start_uepoch": str(now),
                "answer_uepoch": str(now), "end_uepoch": str(now + 3_000_000), "billsec": "3",
                "switch_onward_supplier": str(sup.pk), "switch_onward_client": str(cli.pk),
                "sip_network_ip": "127.0.0.1"}}))
            # an invalid number: a test call, answered with its message and billed to the Supplier
            d = authorise(uuid="g", to="68615567666082", from_ip="127.0.0.1")
            self.assertEqual(d.invalid, "too_long")
            record_call(**from_freeswitch_json({"variables": {
                "uuid": "g", "destination_number": "68615567666082", "start_uepoch": str(now),
                "answer_uepoch": str(now), "end_uepoch": str(now + 4_000_000), "billsec": "4", "duration": "4",
                "switch_ivr": str(d.ivr), "switch_route_number": "68615567666082",
                "switch_invalid": "too_long", "switch_invalid_supplier": str(sup.pk),
                "hangup_cause": "NORMAL_CLEARING", "sip_network_ip": "127.0.0.1"}}))
        out = StringIO()
        call_command("voice_test_setup", "--check", since, stdout=out)
        self.assertIn("Test call passed", out.getvalue())
        self.assertEqual(Call.unscoped.count(), 7)

    @override_settings(APP_ENV="production")
    def test_refused_on_live(self):
        with self.assertRaises(CommandError):
            call_command("voice_test_setup", stdout=StringIO())


class TerminationAddressFormTests(TestCase):
    def test_what_portal_users_may_type(self):
        from django.core.exceptions import ValidationError

        from crm.models import validate_sip_target
        for ok in ("203.0.113.20", "203.0.113.20:5080", "sip.example.com", "[2001:db8::1]:5060"):
            validate_sip_target(ok)
        for bad in ("sip:203.0.113.20", "203.0.113.20 x", "1.2.3.4,5.6.7.8", "1.2.3.4|x", "1.2.3.4:99999", "${x}"):
            with self.assertRaises(ValidationError, msg=bad):
                validate_sip_target(bad)
