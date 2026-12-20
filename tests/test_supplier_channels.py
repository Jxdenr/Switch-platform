"""Synthetic calls sharing the same Supplier channel pool."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch

from django.db import OperationalError, connections
from django.test import TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature

from crm.models import OriginationIp
from tests import test_voice_onward as fixtures
from tests.base import PortalMixin, make_login
from tests.test_voice_switch import actions, fs_post
from voice import routing
from voice.models import ActiveCall


OWN = "442079460000"
CARRIED = fixtures.UK_MOBILE
IP = "203.0.113.1"


class SupplierFixture:
    def setUp(self):
        fixtures.OwnNumbersOnFullStreamTrunk.setUp(self)
        self.sup.voice_channels_in = 1
        self.sup.save(update_fields=["voice_channels_in"])

    def call(self, dest, uuid, ip=IP):
        return routing.authorise(uuid=uuid, to=dest, from_ip=ip)


@override_settings(INGEST_TOKEN="t0k")
class SupplierChannelTests(SupplierFixture, PortalMixin, TestCase):
    def test_failed_admission_rolls_back_before_dialplan_refusal(self):
        reserve = routing._reserve

        def fail_after_reservation(*args, **kwargs):
            self.assertIsNone(reserve(*args, **kwargs))
            self.assertTrue(ActiveCall.objects.filter(uuid="interrupted").exists())
            raise OperationalError("synthetic failure after reservation")

        for dest, next_dest in ((OWN, CARRIED), (CARRIED, OWN)):
            with self.subTest(dest=dest):
                with patch.object(routing, "_reserve", side_effect=fail_after_reservation) as attempt:
                    response = self.client.post("/api/voice/dialplan/?token=t0k",
                                                fs_post(dest, uuid="interrupted", ip=IP))
                attempt.assert_called_once()
                self.assertEqual(response.status_code, 200)
                steps = actions(response.content)
                self.assertIn(("set", "sip_rh_Reason=Q.850;cause=34"), steps)
                self.assertIn(("respond", "503 Service Unavailable"), steps)
                self.assertNotIn("bridge", dict(steps))
                self.assertFalse(ActiveCall.objects.filter(uuid="interrupted").exists())
                self.assertTrue(self.call(next_dest, "replacement").allow)
                routing.hangup("replacement")

    def test_shared_limit_across_trunks_and_paths_and_hangup(self):
        other = "203.0.113.2"
        OriginationIp.objects.create(account=self.sup, title="Second", ip=other)
        for first, second in ((OWN, CARRIED), (CARRIED, OWN)):
            with self.subTest(first=first):
                self.assertTrue(self.call(first, "first").allow)
                response = self.client.post("/api/voice/dialplan/?token=t0k", fs_post(second, uuid="next", ip=other))
                self.assertEqual(response.status_code, 200)
                acts = actions(response.content)
                self.assertIn(("set", "sip_rh_Reason=Q.850;cause=34"), acts)
                self.assertTrue(any(k == "respond" and v.startswith("503") for k, v in acts))
                self.assertFalse(ActiveCall.objects.filter(uuid="next").exists())
                routing.hangup("first")
                self.assertTrue(self.call(second, "next", other).allow)
                routing.hangup("next")

    def test_stale_rows_and_other_suppliers_do_not_consume_slots(self):
        from django.utils import timezone
        from crm.models import Account
        other = Account.objects.create(title="Another Supplier", is_supplier=True)
        ActiveCall.objects.create(uuid="other", supplier=other, started_at=timezone.now())
        ActiveCall.objects.create(uuid="expired", supplier=self.sup,
                                  started_at=routing.stale_before() - timedelta(minutes=1))
        self.assertTrue(self.call(OWN, "fresh").allow)
        self.client.force_login(make_login("channel-owner", self.tenant))
        page = self.client.get(f"/accounts/{self.sup.pk}/edit/")
        self.assertContains(page, 'name="voice_channels_in"')
        self.assertContains(page, "1 active now")
        self.assertNotContains(self.client.get(f"/accounts/{self.ours.pk}/edit/"), 'name="voice_channels_in"')

    def test_blank_limit_preserves_default_tracking(self):
        self.sup.voice_channels_in = None
        self.sup.save(update_fields=["voice_channels_in"])
        self.assertTrue(self.call(OWN, "direct").allow)
        self.assertFalse(ActiveCall.objects.filter(uuid="direct").exists())
        self.assertTrue(self.call(CARRIED, "onward").allow)
        self.assertEqual(routing.supplier_calls(self.sup.pk).get().uuid, "onward")


class ConcurrentSupplierTests(SupplierFixture, PortalMixin, TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_only_one_simultaneous_setup_can_reserve_the_last_channel(self):
        ready = Barrier(2)
        reserve = routing._reserve

        def simultaneous(*args, **kwargs):
            ready.wait(timeout=15)
            return reserve(*args, **kwargs)

        def attempt(dest):
            try:
                return self.call(dest, "race-" + dest)
            finally:
                connections.close_all()

        with patch.object(routing, "_reserve", simultaneous), ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, (OWN, CARRIED)))
        self.assertEqual(sorted((r.allow, r.sip_code) for r in results), [(False, 503), (True, 200)])
        self.assertEqual(routing.supplier_calls(self.sup.pk).count(), 1)
