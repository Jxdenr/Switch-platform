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

    @unittest.expectedFailure  # #355
    def test_termination_ip_inside_our_network_refused_on_save(self):
        for ip in ("127.0.0.1", "127.0.0.1:5080", "10.0.0.5", "169.254.169.254", "[::1]"):
            with self.subTest(ip=ip), self.assertRaises(ValidationError):
                TerminationIp(account=self.cheap, title="loop", ip=ip, priority=1).full_clean()

    @unittest.expectedFailure  # #355
    def test_internal_termination_ip_skipped_at_call_time(self):
        # A row that got in before the rule (or by import) is never dialled: the call fails over.
        TerminationIp.objects.filter(account=self.cheap).update(ip="127.0.0.1:5060")
        r = self.client.post("/api/voice/dialplan/?token=t0k", fs_post(onward.UK_MOBILE, uuid="loop-1", ip="203.0.113.1"))
        self.assertEqual(r.status_code, 200)
        bridges = [v for k, v in actions(r.content.decode()) if k == "bridge"]
        self.assertTrue(bridges)
        self.assertFalse([b for b in bridges if "127.0.0.1" in b], bridges)

    @unittest.expectedFailure  # #355
    def test_origination_ip_inside_our_network_refused_on_save(self):
        sup = Account.objects.create(title="Loop Supplier", is_supplier=True)
        for ip in ("127.0.0.1", "10.1.2.3", "::1"):
            with self.subTest(ip=ip), self.assertRaises(ValidationError):
                OriginationIp(account=sup, title="loop", ip=ip).full_clean()

