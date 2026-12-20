"""Synthetic voice route selection, including the allocated-number boundary."""
import random
from collections import Counter

from django.test import TestCase

from tests.base import PortalMixin, make_login
from tests import test_voice_onward as fixtures
from tests.test_voice_onward import UK_MOBILE
from voice.models import VoicePlan, VoiceEntry
from voice.onward import order_legs, plan
from voice.routing import authorise


class VoicePlanTests(PortalMixin, TestCase):
    def setUp(self):
        fixtures.CarryOnTests.setUp(self)

    def routes(self):
        return [leg.client_id for leg in plan(self.sup, UK_MOBILE).legs]

    def test_default_priority_and_block(self):
        self.assertEqual(self.routes(), [self.cheap.pk, self.mid.pk])
        route = VoicePlan.objects.create(supplier=self.sup, country=self.uk, mode="priority")
        VoiceEntry.objects.create(plan=route, client=self.mid, priority=1)
        VoiceEntry.objects.create(plan=route, client=self.cheap, priority=2)
        VoiceEntry.objects.create(plan=route, client=self.dear, priority=0)
        self.assertEqual(self.routes(), [self.mid.pk, self.cheap.pk])
        VoiceEntry.objects.filter(client=self.mid).update(blocked=True)
        self.assertEqual(self.routes(), [self.cheap.pk])

    def test_split_and_lcr_failover(self):
        route = VoicePlan.objects.create(supplier=self.sup, country=self.uk, mode="split")
        for client, share in ((self.cheap, 60), (self.mid, 40)):
            VoiceEntry.objects.create(plan=route, client=client, share=share)
        legs = plan(self.sup, UK_MOBILE).legs
        entries = list(route.entries.all())
        rng = random.Random(187)
        counts = Counter()
        for _ in range(5000):
            ordered = order_legs(legs, "split", entries, rng)
            counts[ordered[0].client_id] += 1
            self.assertEqual({leg.client_id for leg in ordered}, {self.cheap.pk, self.mid.pk})
        self.assertAlmostEqual(counts[self.cheap.pk] / 5000, 0.60, delta=0.03)

    def test_prefix_cannot_bypass_country_block_or_numbers_boundary(self):
        broad = VoicePlan.objects.create(supplier=self.sup, country=self.uk)
        VoiceEntry.objects.create(plan=broad, client=self.cheap, blocked=True)
        narrow = VoicePlan.objects.create(supplier=self.sup, country=self.uk, prefix="4477", mode="priority")
        VoiceEntry.objects.create(plan=narrow, client=self.cheap)
        self.assertEqual(self.routes(), [self.mid.pk])
        self.mid.client_kind = "numbers"
        self.mid.save()
        self.assertEqual(self.routes(), [])

    def test_edit_and_preview(self):
        self.client.force_login(make_login("editor", self.tenant))
        url = "/wholesale/routes/?voice=1"
        response = self.client.post(url, dict(action="plan", supplier=self.sup.pk,
                                              country=self.uk.pk, mode="split"))
        self.assertRedirects(response, url)
        row = VoicePlan.objects.get()
        data = dict(action="entry", id=row.pk, client=self.mid.pk, priority=1, share=101)
        self.assertEqual(self.client.post(url, data).status_code, 200)
        self.assertFalse(VoiceEntry.objects.exists())
        data["share"] = 100
        self.assertRedirects(self.client.post(url, data), url)
        self.assertEqual(self.routes(), [self.mid.pk, self.cheap.pk])
        data["blocked"] = "on"
        self.assertRedirects(self.client.post(url, data), url)
        self.assertEqual(self.routes(), [self.cheap.pk])
        entry = row.entries.get()
        self.assertRedirects(self.client.post(url, dict(action="clear", id=entry.pk)), url)
        self.assertFalse(row.entries.exists())
        self.assertRedirects(self.client.post(url, dict(action="remove", id=row.pk)), url)
        self.assertFalse(VoicePlan.objects.exists())

    def test_explain(self):
        self.client.force_login(make_login("planner", self.tenant))
        VoicePlan.objects.create(supplier=self.sup, country=self.uk, mode="priority")
        response = self.client.get("/wholesale/routes/", {"voice": "1", "supplier": self.sup.pk,
                                                          "dialled": UK_MOBILE})
        self.assertContains(response, "Priority order")
        self.assertContains(response, "Cheap")


class OwnNumberPlanTests(PortalMixin, TestCase):
    def test_own_number_ignores_plan(self):
        fixtures.OwnNumbersOnFullStreamTrunk.setUp(self)
        from core.models import Country
        route = VoicePlan.objects.create(supplier=self.sup, country=Country.objects.get(name="United Kingdom"))
        VoiceEntry.objects.create(plan=route, client=self.ours, blocked=True)
        d = authorise(uuid="own-plan", to="442079460000", from_ip="203.0.113.1")
        self.assertEqual(d.client, str(self.ours))
        self.assertFalse(d.legs)
