"""AI traffic_changes: "which route dropped the most today?" compares each route with the same hours the day
before and a week earlier, biggest drops first."""
from datetime import timedelta

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from assistant import tools
from core.models import Country, Profile
from crm.models import Account
from tests.base import PortalMixin, make_login
from wholesale.models import OutboundMessage as OM


class TrafficChanges(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.owner = make_login("owner", self.tenant)
        self.ctx = tools.Ctx(self.owner)
        self.ctx.now = timezone.now()
        self.sup = Account.objects.create(title="Orbis OTP", is_supplier=True)
        self.a = Account.objects.create(title="Aldwych", is_client=True, client_kind="route")
        self.b = Account.objects.create(title="Corvus", is_client=True, client_kind="route")
        self.eg = Country.objects.get(name="Egypt")
        self.ng = Country.objects.get(name="Nigeria")

    def sms(self, n, vendor, country, hours_ago, test=False):
        for _ in range(n):
            OM.objects.create(created_at=self.ctx.now - timedelta(hours=hours_ago), customer=self.sup, vendor=vendor,
                              country=country, source="Bank", destination="201001234567", payload=b"x", test=test)

    def test_biggest_drop_first_and_stopped_routes(self):
        # last 3 hours vs the same 3 hours yesterday and last week
        self.sms(2, self.a, self.eg, 1)     # Egypt via Aldwych: 2 now
        self.sms(10, self.a, self.eg, 25)   # 10 the day before
        self.sms(9, self.a, self.eg, 24 * 7 + 1)
        self.sms(4, self.b, self.ng, 26)    # Nigeria via Corvus: 4 the day before...
        self.sms(5, self.b, self.ng, 2)     # ...5 now: a rise, not a drop
        self.sms(9, self.b, self.ng, 1, test=True)  # test binds never count
        self.sms(1, self.b, self.eg, 2)
        got = tools.traffic_changes(self.ctx, period="hours", hours=3, what="outbound_sms")["outbound_sms"]
        top = got["biggest_drops"][0]
        self.assertEqual((top["supplier"], top["country"], top["client"]), ("Orbis OTP", "Egypt", "Aldwych"))
        self.assertEqual((top["now"], top["day_before"], top["week_ago"]), (2, 10, 9))
        self.assertEqual(top["pct_vs_day_before"], -80.0)
        self.assertFalse(top["stopped"])
        self.assertEqual(got["total_now"], 8)
        self.assertEqual([(r["country"], r["change_vs_day_before"]) for r in got["biggest_rises"]],
                         [("Nigeria", 1), ("Egypt", 1)] if got["biggest_rises"][0]["country"] == "Nigeria"
                         else [("Egypt", 1), ("Nigeria", 1)])
        self.assertEqual(len(got["biggest_drops"]), 1)

    def test_stopped(self):
        self.sms(4, self.b, self.ng, 25)
        got = tools.traffic_changes(self.ctx, period="hours", hours=3)
        row = got["outbound_sms"]["biggest_drops"][0]
        self.assertTrue(row["stopped"])
        self.assertIn("inbound_sms", got)
        self.assertIn("calls", got)

    def test_offered_to_team_not_clients(self):
        names = {d["name"] for d in tools.definitions(self.ctx)}
        self.assertIn("traffic_changes", names)
        cli = make_login("cli", self.tenant, role=Profile.ROLE_CLIENT, account=self.a)
        self.assertNotIn("traffic_changes", {d["name"] for d in tools.definitions(tools.Ctx(cli))})

    def test_today_window(self):
        got = tools.traffic_changes(self.ctx)
        self.assertIn("outbound_sms", got)
        self.assertTrue(got["period"].startswith(("today so far", "the last 24 hours")))

    def test_only_real_drops_are_called_drops(self):
        # Egypt via Aldwych: busy and down 80% on both yesterday and last week = a real drop.
        self.sms(40, self.a, self.eg, 25)
        self.sms(40, self.a, self.eg, 24 * 7 + 1)
        self.sms(8, self.a, self.eg, 1)
        # Nigeria via Corvus: down on yesterday, but the same as last week (a quiet weekday) = normal.
        self.sms(40, self.b, self.ng, 25)
        self.sms(15, self.b, self.ng, 24 * 7 + 1)
        self.sms(15, self.b, self.ng, 1)
        # Egypt via Corvus: 4 -> 1 is too small to say anything about.
        self.sms(4, self.b, self.eg, 25)
        self.sms(1, self.b, self.eg, 1)
        got = tools.traffic_changes(self.ctx, period="hours", hours=3, what="outbound_sms")["outbound_sms"]
        verdicts = {(r["country"], r["client"]): r["verdict"] for r in got["biggest_drops"]}
        self.assertEqual(verdicts, {("Egypt", "Aldwych"): "real drop", ("Nigeria", "Corvus"): "normal variation",
                                    ("Egypt", "Corvus"): "too small to judge"})
        self.assertEqual([(r["country"], r["client"]) for r in got["real_drops"]], [("Egypt", "Aldwych")])
        self.assertIn("BOTH", got["rule"])

    def test_my_own_threshold_via_the_ai(self):
        from monitor.models import DropWatch
        # Down 25% on both days: under the portal's 30%, so normal...
        self.sms(40, self.a, self.eg, 25)
        self.sms(40, self.a, self.eg, 24 * 7 + 1)
        self.sms(30, self.a, self.eg, 1)
        row = lambda: tools.traffic_changes(self.ctx, period="hours", hours=3, what="outbound_sms")["outbound_sms"]["biggest_drops"][0]  # noqa: E731
        self.assertEqual(row()["verdict"], "normal variation")
        # ...until the boss says "tell me if Aldwych drops 10% to Egypt".
        out, err = tools.run(self.ctx, "set_my_drop_alert", {"percent": 10, "account_id": self.a.pk, "country": "EG"})
        self.assertFalse(err, out)
        self.assertEqual(out["now"]["mine"][0]["scope"], "Aldwych to Egypt")
        self.assertEqual(row()["verdict"], "real drop")
        # Another login still gets the portal's rule.
        other = tools.Ctx(make_login("other", self.tenant))
        other.now = self.ctx.now
        got = tools.traffic_changes(other, period="hours", hours=3, what="outbound_sms")["outbound_sms"]
        self.assertEqual(got["biggest_drops"][0]["verdict"], "normal variation")
        # Same scope again updates, remove deletes.
        tools.run(self.ctx, "set_my_drop_alert", {"percent": 20, "account_id": self.a.pk, "country": "Egypt"})
        self.assertEqual(DropWatch.objects.get().percent, 20)
        tools.run(self.ctx, "set_my_drop_alert", {"remove": True, "account_id": self.a.pk, "country": "Egypt"})
        self.assertFalse(DropWatch.objects.exists())
        self.assertTrue(tools.run(self.ctx, "set_my_drop_alert", {"percent": 0})[1])

    def test_country_threshold_finds_one_destination_drop_inside_a_flat_account(self):
        from core import attention
        from tests.test_attention import SEE_ALL
        # Aldwych: Egypt down 20%, Nigeria up the same amount, so the account total is flat.
        for c, before, now in ((self.eg, 50, 40), (self.ng, 50, 60)):
            self.sms(before, self.a, c, 25)
            self.sms(before, self.a, c, 24 * 7 + 1)
            self.sms(now, self.a, c, 1)
        tools.run(self.ctx, "set_my_drop_alert", {"percent": 10, "country": "Egypt"})
        got = tools.traffic_changes(self.ctx, period="hours", hours=3, what="outbound_sms")["outbound_sms"]
        self.assertEqual([(r["country"], r["verdict"]) for r in got["real_drops"]], [("Egypt", "real drop")])
        # Needs attention compares whole companies: the flat total isn't a drop there (documented limit).
        self.assertEqual([i for i in attention.items(self.owner, SEE_ALL, now=self.ctx.now) if i["kind"] == "drop"], [])
