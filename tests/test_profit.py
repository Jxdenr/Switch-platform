"""Profit page and AI look-ups: losing routes, companies both ways, cheaper-client wins, the what-if,
and that it only reads (no routing changes) and only shows to logins with Wholesale + Money."""
from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from assistant import tools
from core import tenancy
from core.models import Profile
from crm.models import Account
from tests.base import PortalMixin, make_login, make_portal
from tests.test_wholesale import world
from wholesale import profit
from wholesale.models import BuyRate, Customer, OutboundMessage as M, RoutePlan, SellRate


def sent(customer, vendor, country, n, sell, buy, status=M.DELIVERED, charged=None, ago=timedelta(hours=2)):
    at = timezone.now() - ago
    M.objects.bulk_create([M(created_at=at, customer=customer, vendor=vendor, country=country, source="X",
                             destination="447700900123", payload=b"", status=status, sell_rate=Decimal(sell),
                             buy_rate=Decimal(buy), charged=Decimal(sell if charged is None else charged))
                           for _ in range(n)])


class ProfitTests(PortalMixin, TestCase):
    def setUp(self):
        world(self)
        # Buyer Ltd sends 100 to the UK through Good Vendor: 0.030 - 0.020 = 0.010 each.
        sent(self.cust_acc, self.v2, self.uk, 100, "0.030", "0.020")
        # Good Vendor also sends us traffic, sold at 0.005 and carried by Cheap Vendor at 0.010: a loss.
        Customer.objects.create(account=self.v2)
        SellRate.objects.create(account=self.v2, country=self.uk, rate=Decimal("0.005"))
        sent(self.v2, self.v1, self.uk, 60, "0.005", "0.010")
        # Test traffic and refused messages never count.
        sent(self.cust_acc, self.v2, self.uk, 30, "0.030", "0.020", status=M.REFUSED)
        M.objects.filter(status=M.REFUSED).update(status=M.DELIVERED, test=True)

    def test_totals_losing_routes_and_both_ways(self):
        d = profit.summary(7)
        self.assertEqual(d["total"]["messages"], 160)
        self.assertEqual(d["total"]["revenue"], Decimal("3.300"))
        self.assertEqual(d["total"]["cost"], Decimal("2.600"))
        self.assertEqual(d["total"]["margin"], Decimal("0.700"))
        [loss] = d["losing"]
        self.assertEqual((loss["supplier"], loss["client"], loss["n"]), ("Good Vendor", "Cheap Vendor", 60))
        self.assertEqual(loss["margin"], Decimal("-0.300"))
        good = next(c for c in d["companies"] if c["company"] == "Good Vendor")
        self.assertTrue(good["both"])
        self.assertEqual((good["margin_as_supplier"], good["margin_as_client"], good["total"]),
                         (Decimal("-0.300"), Decimal("1.000"), Decimal("0.700")))
        text = " ".join(d["worth_a_look"])
        self.assertIn("1 route ran below cost", text)
        self.assertIn("Good Vendor runs 0.30 below cost on what they send us", text)
        self.assertIn("overall they're 0.70 up", text)
        self.assertNotIn("losing", text.lower())

    def test_cheaper_client_with_similar_delivery_is_a_win(self):
        [w] = profit.opportunities(7)
        self.assertEqual((w["supplier"], w["main_client"], w["cheaper_client"]), ("Buyer Ltd", "Good Vendor", "Cheap Vendor"))
        # 0.010 cheaper x 100 a week at a 30-day month (429 messages)
        self.assertEqual(w["month_gain"], Decimal("4.290"))
        self.assertIn("Easiest win: Buyer Ltd to United Kingdom", " ".join(profit.summary(7)["worth_a_look"]))

    def test_cheaper_client_that_delivers_worse_is_not_suggested(self):
        M.objects.filter(vendor=self.v1).update(status=M.UNDELIVERED)
        self.assertEqual(profit.opportunities(7), [])

    def test_what_if_lists_every_client_with_margin_and_month(self):
        o = profit.options(self.cust_acc.pk, self.uk.pk)
        self.assertTrue(o["found"])
        self.assertEqual((o["sell_rate"], o["messages"], o["month_estimate"]), (Decimal("0.030"), 100, 429))
        cheap, good = o["clients"]
        self.assertEqual((cheap["client"], cheap["margin_per_message"], cheap["routing_uses_it"]),
                         ("Cheap Vendor", Decimal("0.020"), True))
        self.assertEqual(cheap["month_change_vs_now"], Decimal("4.290"))
        self.assertEqual(good["month_change_vs_now"], Decimal("0.000"))
        self.assertEqual(good["messages_carried"], 100)
        # A client outside the supplier's route plan is shown, but marked as not used by routing.
        plan = RoutePlan.objects.create(title="Only good")
        plan.entries.create(vendor=self.v2, country=self.uk)
        Customer.objects.filter(pk=self.cust.pk).update(route_plan=plan)
        cheap = profit.options(self.cust_acc.pk, self.uk.pk)["clients"][0]
        self.assertFalse(cheap["routing_uses_it"])

    def test_what_if_charged_on_delivery_scales_by_delivered_share(self):
        Customer.objects.filter(pk=self.cust.pk).update(charge_on=Customer.DELIVERED)
        ids = list(M.objects.filter(customer=self.cust_acc, vendor=self.v2, test=False).values_list("pk", flat=True)[:50])
        M.objects.filter(pk__in=ids).update(status=M.UNDELIVERED)
        good = next(c for c in profit.options(self.cust_acc.pk, self.uk.pk)["clients"] if c["client"] == "Good Vendor")
        self.assertEqual(good["delivered_pct"], 50.0)
        self.assertEqual(good["margin_per_message"], Decimal("0.030") * Decimal("0.5") - Decimal("0.020"))
        self.assertTrue(good["loss"])

    def test_it_only_reads(self):
        before = (list(BuyRate.objects.values_list("rate", flat=True)), RoutePlan.objects.count(),
                  M.objects.count())
        profit.summary(30)
        profit.options(self.cust_acc.pk, self.uk.pk)
        self.assertEqual(before, (list(BuyRate.objects.values_list("rate", flat=True)), RoutePlan.objects.count(),
                                  M.objects.count()))

    def test_other_portals_traffic_is_not_counted(self):
        other = make_portal("Other")
        with tenancy.use_tenant(other):
            a, b = Account.objects.create(title="Theirs"), Account.objects.create(title="Their client")
            sent(a, b, self.uk, 500, "0.001", "0.900")
        self.assertEqual(profit.summary(7)["total"]["messages"], 160)

    def test_page_and_menu_need_wholesale_and_money(self):
        owner = make_login("boss", self.tenant)
        self.client.force_login(owner)
        r = self.client.get(f"/wholesale/profit/?days=7&supplier={self.cust_acc.pk}&country={self.uk.pk}")
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "Losing money")
        self.assertContains(r, '<details class="card fold" id="whatif" style="margin-top:12px" open>')
        for words in ("SMS margins", "Summary", "Routes below cost", "Each company, both ways", "Cheap Vendor", "What if",
                      'href="/wholesale/profit/"'):
            self.assertContains(r, words)
        # Folded until opened: without a what-if picked, no section starts open.
        self.assertNotContains(self.client.get("/wholesale/profit/"), " open>")
        no_money = make_login("ops", self.tenant, role=Profile.ROLE_MEMBER, sections=["wholesale"])
        self.client.force_login(no_money)
        self.assertEqual(self.client.get("/wholesale/profit/").status_code, 403)
        self.assertNotContains(self.client.get("/wholesale/"), 'href="/wholesale/profit/"')

    def test_ai_tools(self):
        ctx = tools.Ctx(make_login("boss", self.tenant))
        names = {d["name"] for d in tools.definitions(ctx)}
        self.assertTrue({"profit_summary", "route_options"} <= names)
        s = tools.profit_summary(ctx, days=7)
        self.assertEqual(s["total"]["margin"], "0.70000")
        self.assertEqual(s["losing_routes"][0]["client"], "Cheap Vendor")
        for country in ("United Kingdom", "gb", "44"):
            o = tools.route_options(ctx, self.cust_acc.pk, country)
            self.assertEqual(o["clients"][0]["client"], "Cheap Vendor")
        with self.assertRaises(tools.ToolError):
            tools.route_options(ctx, self.cust_acc.pk, "Atlantis")
        member = tools.Ctx(make_login("ops", self.tenant, role=Profile.ROLE_MEMBER, sections=["wholesale"]))
        self.assertFalse({"profit_summary", "route_options"} & {d["name"] for d in tools.definitions(member)})
        with self.assertRaises(tools.ToolError):
            tools.profit_summary(member)

    def test_what_if_says_why_routing_skips_a_client(self):
        from wholesale.models import VendorBind
        notes = {c["client"]: c["routing_note"] for c in profit.options(self.cust_acc.pk, self.uk.pk)["clients"]}
        self.assertEqual(notes["Cheap Vendor"], "Yes, but its bind is down right now")
        VendorBind.objects.filter(account=self.v1).update(bound=True)
        BuyRate.objects.filter(account=self.v2).update(rate=Decimal("0.040"))
        notes = {c["client"]: c["routing_note"] for c in profit.options(self.cust_acc.pk, self.uk.pk)["clients"]}
        self.assertEqual(notes["Cheap Vendor"], "Yes")
        self.assertEqual(notes["Good Vendor"], "No: below cost, and Allow routing at a loss is off")


class WhatIfReworkTests(PortalMixin, TestCase):
    """The reworked what-if: one plain answer (verdict), picks that never dead-end, in-place updates,
    suggestions that say what to do, and an empty state that says what was checked."""

    def setUp(self):
        world(self)
        # Buyer Ltd's UK traffic is split: 60 via Good Vendor (0.020) and 50 via Cheap Vendor (0.010).
        sent(self.cust_acc, self.v2, self.uk, 60, "0.030", "0.020")
        sent(self.cust_acc, self.v1, self.uk, 50, "0.030", "0.010")
        from wholesale.models import VendorBind
        VendorBind.objects.update(bound=True)  # both Clients are connected now

    def test_verdict_says_nothing_can_carry_it_when_every_client_bind_is_down(self):
        from wholesale.models import VendorBind
        VendorBind.objects.update(bound=False)
        v = profit.options(self.cust_acc.pk, self.uk.pk)["verdict"]
        self.assertEqual(v["tone"], "warn")
        self.assertIn("Nothing can carry", v["title"])
        self.assertIn("bind down", v["text"])
        self.assertEqual(v["link"][1], "/binds/")

    def test_verdict_names_the_best_move_with_the_gain(self):
        v = profit.options(self.cust_acc.pk, self.uk.pk)["verdict"]
        self.assertEqual(v["tone"], "good")
        self.assertIn("Send all of it to Cheap Vendor", v["title"])
        self.assertIn("Good Vendor carries most of it now", v["text"])
        self.assertEqual(v["link"][1], "/wholesale/routes/")

    def test_verdict_when_supplier_has_no_rate_says_where_to_add_one(self):
        from core.models import Country
        de = Country.objects.create(name="Testland", iso2="TL", dial_code="999")
        v = profit.options(self.cust_acc.pk, de.pk)["verdict"]
        self.assertEqual(v["tone"], "warn")
        self.assertIn("has no rate for Testland", v["title"])
        self.assertEqual(v["link"][1], f"/wholesale/accounts/{self.cust_acc.pk}/")

    def test_verdict_when_no_client_has_a_bind_points_to_set_one_up(self):
        from wholesale.models import VendorBind
        VendorBind.objects.all().delete()
        o = profit.options(self.cust_acc.pk, self.uk.pk)
        self.assertEqual(o["verdict"]["tone"], "warn")
        self.assertIn("has no bind yet", o["verdict"]["text"])
        self.assertTrue(o["verdict"]["link"][1].endswith("/vendor-bind/new/"))
        self.assertTrue(all(r["fix"] for r in o["clients"]))

    def test_already_on_best_client(self):
        M.objects.filter(vendor=self.v2).update(vendor=self.v1, buy_rate=Decimal("0.010"))
        v = profit.options(self.cust_acc.pk, self.uk.pk)["verdict"]
        self.assertEqual(v["tone"], "ok")
        self.assertIn("Already on the best client: Cheap Vendor", v["title"])

    def test_split_route_suggests_the_cheaper_client(self):
        [w] = profit.opportunities(7)
        self.assertTrue(w["ready"])
        self.assertEqual((w["kind"], w["action"]), ("switch", "Move it to Cheap Vendor"))
        self.assertTrue(w["split_now"])
        self.assertEqual(w["cheaper_client"], "Cheap Vendor")

    def test_cheaper_client_without_bind_is_a_blocked_suggestion(self):
        from wholesale.models import VendorBind
        VendorBind.objects.filter(account=self.v1).delete()
        [w] = profit.opportunities(7)
        self.assertFalse(w["ready"])
        self.assertEqual(w["kind"], "blocked")
        self.assertIn("has no bind yet", w["action"])
        self.assertTrue(w["fix"][1].endswith("/vendor-bind/new/"))

    def test_choices_only_offer_countries_with_a_rate_or_traffic(self):
        from core.models import Country
        Country.objects.create(name="Nowhere", iso2="NW", dial_code="998")
        [buyer] = [c for c in profit.whatif_choices() if c["id"] == self.cust_acc.pk]
        self.assertEqual([c["name"] for c in buyer["countries"]], ["United Kingdom"])
        self.assertTrue(buyer["countries"][0]["rate"] and buyer["countries"][0]["clients"])

    def test_page_updates_in_place_and_explains_an_empty_suggestion_list(self):
        self.client.force_login(make_login("boss", self.tenant))
        r = self.client.get(f"/wholesale/profit/?days=7&supplier={self.cust_acc.pk}&country={self.uk.pk}&partial=whatif")
        self.assertNotContains(r, "<html")
        self.assertContains(r, 'class="verdict good"')
        page = self.client.get("/wholesale/profit/?days=7")
        self.assertContains(page, 'id="whatif-choices"')
        self.assertContains(page, 'action="#whatif"')
        self.assertContains(page, "Money in")
        self.assertContains(page, "Money out")
        M.objects.filter(vendor=self.v2).update(vendor=self.v1, buy_rate=Decimal("0.010"))
        page = self.client.get("/wholesale/profit/?days=7")
        self.assertContains(page, "Nothing to change on 1 busy route")
        self.assertContains(page, "each already uses the cheapest client")
