"""Synthetic, independent failover lists on the two voice paths."""
from django.test import TestCase, override_settings
from django.utils import timezone

from core.tenancy import use_tenant
from crm.models import Account, TerminationIp
from inventory.models import Number
from tests import test_voice_onward as fixtures
from tests.base import PortalMixin, make_login, make_portal
from tests.test_voice_onward import UK_MOBILE
from tests.test_voice_switch import actions, fs_post
from voice.billing import from_freeswitch_json, record_call
from voice.models import VoiceEntry, VoicePlan
from voice.onward import plan


@override_settings(INGEST_TOKEN="t0k")
class PlanTrunks(PortalMixin, TestCase):
    def setUp(self):
        fixtures.CarryOnTests.setUp(self)
        self.route = VoicePlan.objects.create(supplier=self.sup, country=self.uk)
        for priority in (2, 1):
            TerminationIp.objects.create(account=self.cheap, title=f"backup {priority}", trunk="B",
                                         priority=priority, ip=f"192.0.2.{priority}", tech_prefix="202#")

    def test_named_then_main_and_missing(self):
        self.assertEqual(plan(self.sup, UK_MOBILE).legs[0].targets, ["198.51.100.1"])
        entry = VoiceEntry.objects.create(plan=self.route, client=self.cheap, trunk="B")
        acts = fixtures.CarryOnTests.ask(self)
        acts += fixtures.CarryOnTests.retry(self, acts)
        self.assertEqual([v for k, v in acts if k == "bridge"], [
            f"sofia/external/202#{UK_MOBILE}@192.0.2.1|sofia/external/202#{UK_MOBILE}@192.0.2.2",
            f"sofia/external/{UK_MOBILE}@198.51.100.3"])
        self.assertEqual([v for k, v in acts if v and v.startswith("switch_trunk=")],
                         ["switch_trunk=B", "switch_trunk=Main"])
        entry.trunk = "Missing"
        entry.save()
        result = plan(self.sup, UK_MOBILE)
        self.assertEqual([leg.client_id for leg in result.legs], [self.mid.pk])
        self.assertTrue(any(c == self.cheap and "Missing" in why for c, why in result.skipped))

    def test_missing_main_requires_a_choice_but_does_not_prevent_blocking(self):
        from voice.plans import EntryForm
        TerminationIp.objects.filter(account=self.cheap, trunk="").delete()
        data = dict(client=self.cheap.pk, priority=1, share=20)
        self.assertIn("trunk", EntryForm(data).errors)
        self.assertTrue(EntryForm(dict(data, blocked="on")).is_valid())
        self.assertTrue(EntryForm(dict(data, trunk="B")).is_valid())

    def test_choices_and_post_are_scoped(self):
        with use_tenant(make_portal("Other")):
            other = Account.objects.create(title="Elsewhere", is_client=True, client_kind="route",
                                           voice_termination=True)
            TerminationIp.objects.create(account=other, title="Other", trunk="OtherPortalTrunk", ip="192.0.2.9")
        self.client.force_login(make_login("planner", self.tenant))
        url = "/wholesale/routes/?voice=1"
        page = self.client.get(url)
        self.assertContains(page, "data-trunks")
        self.assertNotContains(page, "OtherPortalTrunk")
        data = dict(action="entry", id=self.route.pk, priority=1, share=10, trunk="B")
        self.assertEqual(self.client.post(url, dict(data, client=self.mid.pk)).status_code, 200)
        self.assertFalse(VoiceEntry.objects.exists())
        self.assertRedirects(self.client.post(url, dict(data, client=self.cheap.pk)), url)
        self.assertEqual(self.route.entries.get().trunk, "B")


@override_settings(INGEST_TOKEN="t0k")
class NumberTrunks(PortalMixin, TestCase):
    def test_allocation_bridge_and_record(self):
        fixtures.OwnNumbersOnFullStreamTrunk.setUp(self)
        did = "442079460000"
        self.client.force_login(make_login("allocator", self.tenant))
        TerminationIp.objects.create(account=self.ours, title="Branch", trunk="UK", ip="192.0.2.80")
        response = self.client.post("/numbers/bulk/", {
            "action": "allocate", "confirm": "1", "ids": [Number.objects.get(number=did).pk],
            "client": self.ours.pk, "use_for": "voice", "trunk": "UK",
        })
        self.assertEqual(response.status_code, 302)
        data = fs_post(did, uuid="trunk-test", ip="203.0.113.1")
        acts = actions(self.client.post("/api/voice/dialplan/?token=t0k", data).content)
        self.assertIn(("set", "switch_trunk=UK"), acts)
        self.assertEqual([v for k, v in acts if k == "bridge"], [f"sofia/external/{did}@192.0.2.80"])
        call = record_call(**from_freeswitch_json({"variables": {
            "uuid": "trunk-test", "destination_number": did, "switch_trunk": "UK",
            "sip_network_ip": "203.0.113.1", "billsec": "12", "start_epoch": int(timezone.now().timestamp()),
        }}))
        call.refresh_from_db()
        self.assertEqual(call.trunk, "UK")
        self.assertContains(self.client.get("/voice/cdrs/"), "Trunk UK")
