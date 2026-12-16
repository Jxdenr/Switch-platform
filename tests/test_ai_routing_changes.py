"""AI routing changes: off by default (advice only); when the portal owner allows them, AI can prepare one
with money in/out per SMS before and after, and it still only happens on Confirm, with undo."""
from decimal import Decimal

from django.test import TestCase

from assistant import changes
from assistant.models import ChangeRequest
from assistant.tools import Ctx
from connector import tools as ct
from core.models import ActivityLog, Profile, Tenant
from tests.base import PortalMixin, make_login
from tests.test_profit import sent
from tests.test_wholesale import world
from wholesale.models import Customer, RoutePlan


class RoutingChanges(PortalMixin, TestCase):
    def setUp(self):
        world(self)
        self.owner = make_login("owner", self.tenant)
        self.plan = RoutePlan.objects.create(title="UK plan", mode=RoutePlan.PRIORITY)
        self.entry = self.plan.entries.create(vendor=self.v2, country=self.uk, priority=1)
        Customer.objects.filter(pk=self.cust.pk).update(route_plan=self.plan)
        sent(self.cust_acc, self.v2, self.uk, 100, "0.030", "0.020")

    def allow(self, on=True):
        Tenant.objects.filter(pk=self.tenant.pk).update(ai_routing_changes=on)
        self.owner.refresh_from_db()
        self.owner.profile.refresh_from_db()

    def prepare(self, user=None, **params):
        return ct.run(Ctx(user or self.owner), "prepare_change",
                      {"kind": "set_route_vendor", "params": {"id": self.entry.pk, **params}})

    def test_off_by_default_advice_only(self):
        self.assertFalse(self.tenant.ai_routing_changes)
        res, err = self.prepare(vendor_id=self.v1.pk)
        self.assertTrue(err)
        self.assertIn("switched off", res["error"])
        names = changes.propose_tool(Ctx(self.owner))["input_schema"]["properties"]["kind"]["enum"]
        self.assertFalse({"set_route_vendor", "set_route_share", "set_route_priority"} & set(names))
        self.assertFalse(ChangeRequest.objects.exists())

    def test_allowed_shows_money_and_waits_for_confirm(self):
        self.allow()
        res, err = self.prepare(vendor_id=self.v1.pk)
        self.assertFalse(err, res)
        self.assertIn("send via Cheap Vendor instead of Good Vendor", res["summary"])
        money = " ".join(res["money"])
        self.assertIn("money in 0.03 per SMS", money)
        self.assertIn("Money out 0.02 → 0.01", money)
        self.assertIn("Margin 0.01 → 0.02 per SMS", money)
        self.assertIn("about 1 a week on last week's 100 SMS", money)
        self.entry.refresh_from_db()
        self.assertEqual(self.entry.vendor_id, self.v2.pk, "nothing changes before Confirm")
        res, err = ct.run(Ctx(self.owner), "confirm_change", {"change_id": res["change_id"]})
        self.assertFalse(err, res)
        self.entry.refresh_from_db()
        self.assertEqual(self.entry.vendor_id, self.v1.pk)
        self.assertTrue(ActivityLog.objects.filter(action="connector.set_route_vendor").exists())
        ok, msg = changes.undo(ChangeRequest.objects.get(), self.owner)
        self.assertTrue(ok, msg)
        self.entry.refresh_from_db()
        self.assertEqual(self.entry.vendor_id, self.v2.pk)

    def test_switching_off_stops_a_prepared_change(self):
        self.allow()
        res, _ = self.prepare(vendor_id=self.v1.pk)
        self.allow(False)
        ok, msg = changes.approve(ChangeRequest.objects.get(pk=res["change_id"]), self.owner)
        self.assertFalse(ok)
        self.assertIn("switched off", msg)
        self.entry.refresh_from_db()
        self.assertEqual(self.entry.vendor_id, self.v2.pk)

    def test_priority_and_loss_note(self):
        self.allow()
        res, err = ct.run(Ctx(self.owner), "prepare_change",
                          {"kind": "set_route_priority", "params": {"id": self.entry.pk, "priority": 2}})
        self.assertFalse(err, res)
        self.assertIn("try Good Vendor second instead of first", res["summary"])
        self.v1.buy_rates.update(rate=Decimal("0.050"))
        res, err = self.prepare(vendor_id=self.v1.pk)
        self.assertIn("runs at a loss", " ".join(res["money"]))

    def test_no_money_lines_without_money_section(self):
        self.allow()
        member = make_login("ops", self.tenant, role=Profile.ROLE_MEMBER, sections=["customers", "wholesale"])
        res, err = self.prepare(user=member, vendor_id=self.v1.pk)
        self.assertFalse(err, res)
        self.assertEqual(res["money"], [])

    def test_owner_switch_on_connector_page(self):
        self.client.force_login(self.owner)
        page = self.client.get("/claude/")
        self.assertContains(page, "Routing: advice only")
        self.client.post("/claude/switch/", {"field": "ai_routing_changes", "on": "1"})
        self.tenant.refresh_from_db()
        self.assertTrue(self.tenant.ai_routing_changes)
