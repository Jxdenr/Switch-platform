"""#355: on live, voice addresses typed by a portal must not point inside our own network (loopback, private,
link-local), or the switch dials itself / internal services and calls can loop. Fails today: the fixing PR
removes the @expectedFailure lines."""
import unittest

from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings

from crm.models import Account, OriginationIp, TerminationIp
from tests import test_voice_onward as onward
from tests.base import PortalMixin
from tests.test_voice_switch import actions, fs_post


@override_settings(APP_ENV="production", OUTBOUND_ALLOW_HOSTS=[])
@override_settings(INGEST_TOKEN="t0k")
class LiveVoiceInternalAddresses(PortalMixin, TestCase):
    # Same world as the carry-on tests: Supplier 203.0.113.1 carrying on to Cheap / Mid / Dear.
    setUp = onward.CarryOnTests.setUp

    def test_termination_ip_inside_our_network_refused_on_save(self):
        for ip in ("127.0.0.1", "127.0.0.1:5080", "10.0.0.5", "169.254.169.254", "[::1]"):
            with self.subTest(ip=ip), self.assertRaises(ValidationError):
                TerminationIp(account=self.cheap, title="loop", ip=ip, priority=1).full_clean()

    @unittest.expectedFailure  # #355 call-time part: voice call setup, held for the live voice freeze
    def test_internal_termination_ip_skipped_at_call_time(self):
        # A row that got in before the rule (or by import) is never dialled: the call fails over.
        TerminationIp.objects.filter(account=self.cheap).update(ip="127.0.0.1:5060")
        r = self.client.post("/api/voice/dialplan/?token=t0k", fs_post(onward.UK_MOBILE, uuid="loop-1", ip="203.0.113.1"))
        self.assertEqual(r.status_code, 200)
        bridges = [v for k, v in actions(r.content.decode()) if k == "bridge"]
        self.assertTrue(bridges)
        self.assertFalse([b for b in bridges if "127.0.0.1" in b], bridges)

    def test_origination_ip_inside_our_network_refused_on_save(self):
        sup = Account.objects.create(title="Loop Supplier", is_supplier=True)
        for ip in ("127.0.0.1", "10.1.2.3", "::1"):
            with self.subTest(ip=ip), self.assertRaises(ValidationError):
                OriginationIp(account=sup, title="loop", ip=ip).full_clean()


    @override_settings(VOICE_OWN_IPS=["15.235.120.18"])
    def test_our_own_public_ip_refused(self):
        with self.assertRaises(ValidationError):
            TerminationIp(account=self.cheap, title="loop", ip="15.235.120.18", priority=1).full_clean()
        sup = Account.objects.create(title="Own IP Supplier", is_supplier=True)
        with self.assertRaises(ValidationError):
            OriginationIp(account=sup, title="loop", ip="15.235.120.18").full_clean()

    def test_host_name_resolving_inside_refused_and_public_saves(self):
        from unittest import mock
        with mock.patch("core.environment.socket.getaddrinfo", return_value=[(2, 2, 17, "", ("10.9.9.9", 0))]):
            with self.assertRaises(ValidationError):
                TerminationIp(account=self.cheap, title="sbc", ip="sbc.internal.example.com", priority=1).full_clean()
        with mock.patch("core.environment.socket.getaddrinfo", return_value=[(2, 2, 17, "", ("93.184.216.9", 0))]):
            TerminationIp(account=self.cheap, title="sbc", ip="sbc.example.com:5080", priority=1).full_clean()
        TerminationIp(account=self.cheap, title="pub", ip="93.184.216.20", priority=1).full_clean()

    @override_settings(OUTBOUND_ALLOW_HOSTS=["10.0.0.5"])
    def test_allow_list_is_the_exception(self):
        TerminationIp(account=self.cheap, title="private link", ip="10.0.0.5", priority=1).full_clean()

    def test_ivr_sip_key_inside_our_network_refused(self):
        from voice.ivr_views import _check_rows
        from voice.models import Ivr, IvrOption
        row = {"action": IvrOption.SIP, "label_key": "1", "target_address": "127.0.0.1:5060", "target_number": "",
               "target_client": "", "target_menu": "", "message_text": "", "message_file": "", "max_seconds": 120}
        self.assertTrue([p for p in _check_rows([row], Ivr()) if "inside our own network" in p])
        row["target_address"] = "93.184.216.20"
        self.assertEqual(_check_rows([row], Ivr()), [])


@override_settings(APP_ENV="staging")
class TestCopyKeepsLoopback(TestCase):
    def test_loopback_allowed_off_live(self):
        from core.environment import voice_address_problem
        self.assertEqual(voice_address_problem("127.0.0.1:5092"), "")


@override_settings(APP_ENV="production", OUTBOUND_ALLOW_HOSTS=[], VOICE_OWN_IPS=[])
class CheckVoiceAddressesCommand(PortalMixin, TestCase):
    def test_lists_only(self):
        from io import StringIO
        from django.core.management import call_command
        acc = Account.objects.create(title="C", is_client=True)
        bad = TerminationIp.objects.create(account=acc, title="loop", ip="127.0.0.1:5060")
        TerminationIp.objects.create(account=acc, title="ok", ip="93.184.216.20", priority=2)
        out = StringIO()
        call_command("check_voice_addresses", stdout=out)
        self.assertIn(f"termination id {bad.pk}", out.getvalue())
        self.assertIn("Addresses inside our network: 1", out.getvalue())
        self.assertTrue(TerminationIp.objects.filter(pk=bad.pk).exists())
