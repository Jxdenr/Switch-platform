"""Voice margins (voice/profit.py, /voice/margins/, AI voice_profit_summary): by route, product and company,
with calls to our numbers and calls carried on kept apart."""
from datetime import timedelta
from decimal import Decimal

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from assistant import tools
from core.models import Country, Currency
from crm.models import Account
from inventory.models import BillingGroup
from tests.base import PortalMixin, make_login
from voice import profit
from voice.models import Call


class VoiceMargins(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.owner = make_login("owner", self.tenant)
        self.client.force_login(self.owner)
        self.uk = Country.objects.get(name="United Kingdom")
        self.de = Country.objects.get(name="Germany")
        self.core = Account.objects.create(title="Core Telecom", is_supplier=True)
        self.did_client = Account.objects.create(title="BrightNotify", is_client=True, client_kind="numbers")
        self.route_client = Account.objects.create(title="EuroHop", is_client=True, client_kind="route")
        self.g = BillingGroup.objects.create(supplier=self.core, title="UK DIDs", routing_type="voice",
                                             country=self.uk, currency=Currency.objects.get(code="GBP"))
        self.now = timezone.now()
        self.n = 0

    def call(self, client, secs, rin, rout, numbers=True, country=None, ago_hours=2, currency="GBP"):
        self.n += 1
        mins = Decimal(secs) / 60
        return Call.objects.create(
            uuid=f"c{self.n}", start_stamp=self.now - timedelta(hours=ago_hours), number_called="447700900444",
            supplier=self.core, client=client, billsec=secs, billable_seconds=secs, currency=currency,
            billing_group=self.g if numbers else None, service="" if numbers else "Carried on",
            country=country or (self.uk if numbers else self.de), due_in=Decimal(rin) * mins, due_out=Decimal(rout) * mins)

    def test_products_kept_apart_and_route_figures(self):
        for _ in range(3):
            self.call(self.did_client, 120, "0.06", "0.04")          # earns 0.04 each
        self.call(self.did_client, 0, "0.06", "0.04")                 # not answered
        self.call(self.route_client, 60, "0.010", "0.015", numbers=False)  # carried on below cost
        d = profit.summary(7)
        nums, routes = d["products"]["numbers"], d["products"]["routes"]
        self.assertEqual(nums["total"]["calls"], 4)
        self.assertEqual(nums["total"]["margin"], Decimal("0.12"))
        self.assertEqual(routes["total"]["calls"], 1)
        r = nums["routes"][0]
        self.assertEqual((r["supplier"], r["country"], r["client"]), ("Core Telecom", "United Kingdom", "BrightNotify"))
        self.assertEqual(r["asr"], 75.0)
        self.assertEqual(r["acd"], 2.0)
        self.assertEqual(r["minutes"], Decimal("6.0"))
        self.assertEqual([x["client"] for x in d["losing"]], ["EuroHop"])
        self.assertEqual(d["losing"][0]["country"], "Germany")
        self.assertEqual(d["total"]["margin"], Decimal("0.115"))
        self.assertTrue(any("below cost" in n for n in d["worth_a_look"]))
        core = next(c for c in d["companies"] if c["company"] == "Core Telecom")
        self.assertEqual(core["sent_us"], 5)

    def test_old_and_other_currency_calls_left_out(self):
        self.call(self.did_client, 60, "0.06", "0.04", ago_hours=24 * 10)
        self.call(self.did_client, 60, "0.06", "0.04")
        self.call(self.did_client, 6, "0.06", "0.04", currency="EUR")
        d = profit.summary(7)
        self.assertEqual(d["total"]["calls"], 1)
        self.assertEqual(d["other_currencies"], ["EUR"])
        self.assertTrue(any("EUR" in n for n in d["worth_a_look"]))
        self.assertEqual(profit.summary(7, currency="EUR")["total"]["calls"], 1)
        self.assertEqual(profit.summary(7, currency="EUR")["other_currencies"], ["GBP"])

    def test_sent_back_calls_are_not_counted(self):
        Call.objects.create(uuid="sb", start_stamp=self.now - timedelta(hours=1), number_called="491700000000",
                            supplier=self.core, sip_code=503)
        self.assertEqual(profit.summary(7)["total"]["calls"], 0)

    def test_page_and_nav(self):
        self.call(self.did_client, 120, "0.06", "0.04")
        self.call(self.route_client, 60, "0.010", "0.015", numbers=False)
        html = self.client.get("/voice/margins/").content.decode()
        for words in ("Voice margins", "Calls to our numbers", "Calls carried on (routes)", "Routes below cost",
                      "EuroHop", "BrightNotify", "Germany"):
            self.assertIn(words, html)
        self.assertIn('href="/voice/margins/"', self.client.get("/").content.decode())
        self.assertEqual(self.client.get("/voice/margins/?days=custom&from=2026-01-01&to=2026-01-31").status_code, 200)

    def test_needs_voice_and_money(self):
        member = make_login("noc", self.tenant, role="member", sections=["voice"])
        self.client.force_login(member)
        self.assertNotEqual(self.client.get("/voice/margins/").status_code, 200)


class AiMarginTools(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.owner = make_login("owner", self.tenant)
        self.ctx = tools.Ctx(self.owner)
        sup = Account.objects.create(title="Core Telecom", is_supplier=True)
        cli = Account.objects.create(title="EuroHop", is_client=True, client_kind="route")
        Call.objects.create(uuid="x1", start_stamp=timezone.now() - timedelta(days=40), number_called="4930123",
                            supplier=sup, client=cli, billsec=60, billable_seconds=60, currency="GBP",
                            service="Carried on", country=Country.objects.get(name="Germany"),
                            due_in=Decimal("0.02"), due_out=Decimal("0.01"))

    def test_voice_tool_offered_and_answers_any_dates(self):
        names = {d["name"] for d in tools.definitions(self.ctx)}
        self.assertIn("voice_profit_summary", names)
        self.assertEqual(tools.voice_profit_summary(self.ctx)["total"]["calls"], 0)  # last 7 days
        day = (timezone.now() - timedelta(days=40)).date()
        got = tools.voice_profit_summary(self.ctx, date_from=str(day - timedelta(days=1)), date_to=str(day))
        self.assertEqual(got["total"]["calls"], 1)
        self.assertEqual(got["products"]["routes"]["top_routes"][0]["client"], "EuroHop")
        self.assertEqual(tools.voice_profit_summary(self.ctx, days=60)["total"]["calls"], 1)

    def test_bad_dates_and_sms_tool_takes_dates_too(self):
        result, err = tools.run(self.ctx, "voice_profit_summary", {"date_from": "last month"})
        self.assertTrue(err)
        result, err = tools.run(self.ctx, "profit_summary", {"date_from": "2026-11-01", "date_to": "2026-11-30"})
        self.assertFalse(err, result)
        self.assertEqual(result["period"], "1 Nov – 30 Nov 2026")
