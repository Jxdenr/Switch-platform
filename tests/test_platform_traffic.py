"""Master admin: traffic and money per portal, and the one-page view of a portal.
Counts and money only: SMS text and phone numbers never reach these pages."""
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone

from core import platform_stats, tenancy, totp
from crm.models import Account
from sms.models import Message
from tests.base import make_login, make_portal
from voice.models import Call
from wholesale.models import OutboundMessage as Out


class PortalTraffic(TestCase):
    def setUp(self):
        cache.clear()
        self.a, self.b, self.c = make_portal("Alpha Telecom"), make_portal("Bravo Comms"), make_portal("Charlie Quiet")
        now = timezone.now() - timedelta(minutes=5)
        with tenancy.use_tenant(self.a):
            sup = Account.objects.create(title="Alpha Supplier", is_supplier=True)
            cli = Account.objects.create(title="Alpha Client", is_client=True)
            for _ in range(3):
                Message.objects.create(supplier=sup, client=cli, source="447700900000", destination="447700900111",
                                       body="Your code is 987654", status=Message.FORWARDED, received_at=now,
                                       currency="GBP", rate_in=Decimal("0.01"), rate_out=Decimal("0.004"))
            # Unrouted: not counted, as on the portal's own dashboard
            Message.objects.create(supplier=sup, source="x", destination="447700900222", status=Message.NO_ROUTE,
                                   received_at=now, currency="GBP", rate_in=Decimal("5"))
            # Old: outside the period
            Message.objects.create(supplier=sup, client=cli, source="x", destination="447700900333",
                                   status=Message.FORWARDED, received_at=now - timedelta(days=60), currency="GBP",
                                   rate_in=Decimal("9"))
            Call.objects.create(uuid="c1", start_stamp=now, answer_stamp=now, number_called="447700900444",
                                supplier=sup, client=cli, billable_seconds=120, currency="USD",
                                due_in=Decimal("0.50"), due_out=Decimal("0.20"))
        with tenancy.use_tenant(self.b):
            cust = Account.objects.create(title="Bravo Customer", is_client=True)
            vend = Account.objects.create(title="Bravo Vendor", is_supplier=True)
            Out.objects.create(created_at=now, customer=cust, source="Shop", destination="447700900555",
                               body="Sale now on", vendor=vend, status=Out.DELIVERED, charged=Decimal("0.05"),
                               buy_rate=Decimal("0.02"))
            Out.objects.create(created_at=now, customer=cust, source="Shop", destination="447700900556",
                               vendor=vend, status=Out.UNDELIVERED, charged=Decimal("0.05"), buy_rate=Decimal("0.02"))
            # Test and refused traffic: not counted
            Out.objects.create(created_at=now, customer=cust, source="Shop", destination="447700900557", test=True,
                               status=Out.DELIVERED, charged=Decimal("1"))
            Out.objects.create(created_at=now, customer=cust, source="Shop", destination="447700900558",
                               status=Out.REFUSED, charged=Decimal("0"))
        self.admin = User.objects.create_superuser("platform", "p@example.com", "a-long-platform-pass")
        p = self.admin.profile
        p.totp_secret, p.totp_enabled = totp.new_secret(), True
        p.save()

    def rows(self, period="7d"):
        return {r["t"].name: r for r in platform_stats.portal_traffic(period)["rows"]}

    def test_counts_and_money_per_portal(self):
        rows = self.rows()
        a, b, c = rows["Alpha Telecom"], rows["Bravo Comms"], rows["Charlie Quiet"]
        self.assertEqual((a["sms_in"], a["sms_out"], a["calls"]), (3, 0, 1))
        self.assertEqual(a["minutes"], Decimal(2))
        money = {m["cur"]: m for m in a["money"]}
        self.assertEqual(money["GBP"]["revenue"], Decimal("0.03"))
        self.assertEqual(money["GBP"]["cost"], Decimal("0.012"))
        self.assertEqual(money["GBP"]["margin"], Decimal("0.018"))
        self.assertEqual(money["USD"]["margin"], Decimal("0.30"))  # kept apart: currencies never added
        self.assertEqual(a["main"]["cur"], "USD")  # its biggest earner
        self.assertEqual((b["sms_in"], b["sms_out"]), (0, 2))
        self.assertEqual(b["main"]["revenue"], Decimal("0.10"))
        self.assertEqual(b["main"]["cost"], Decimal("0.04"))
        self.assertEqual((c["sms_in"], c["sms_out"], c["money"]), (0, 0, []))

    def test_totals_across_portals_per_currency(self):
        t = platform_stats.portal_traffic("7d")["totals"]
        self.assertEqual((t["sms_in"], t["sms_out"]), (3, 2))
        money = {m["cur"]: m for m in t["money"]}
        self.assertEqual(money["GBP"]["revenue"], Decimal("0.13"))
        self.assertEqual(money["USD"]["revenue"], Decimal("0.50"))

    def test_periods_change_what_is_counted(self):
        with tenancy.use_tenant(self.a):
            Message.objects.filter(rate_in=Decimal("9")).update(received_at=timezone.now() - timedelta(days=20))
        self.assertEqual(self.rows("30d")["Alpha Telecom"]["sms_in"], 4)
        self.assertEqual(self.rows("7d")["Alpha Telecom"]["sms_in"], 3)

    def test_sorting(self):
        rows = platform_stats.portal_traffic("7d")["rows"]
        names = lambda s: [r["t"].name for r in platform_stats.sort_rows(rows, s)[0]]  # noqa: E731
        self.assertEqual(names("name"), ["Alpha Telecom", "Bravo Comms", "Charlie Quiet"])
        self.assertEqual(names("-sms_out")[0], "Bravo Comms")
        self.assertEqual(names("-sms_in")[0], "Alpha Telecom")
        self.assertEqual(names("-revenue")[-1], "Charlie Quiet")  # no traffic sorts last
        self.assertEqual(platform_stats.sort_rows(rows, "nonsense")[1], "-revenue")

    def test_overview_shows_table_without_text_or_numbers(self):
        self.client.force_login(self.admin)
        r = self.client.get("/platform/?period=7d&sort=-sms_out")
        html = r.content.decode()
        self.assertContains(r, "Traffic and money by portal")
        self.assertContains(r, "All portals")
        self.assertContains(r, "/platform/%d/activity/" % self.b.pk)
        self.assertEqual(r.context["traffic"]["rows"][0]["t"], self.b)
        for secret in ("Your code is 987654", "447700900111", "Sale now on", "447700900555"):
            self.assertNotIn(secret, html)

    def test_portal_page_puts_everything_in_one_place(self):
        self.client.force_login(self.admin)
        r = self.client.get(f"/platform/{self.a.pk}/activity/?period=30d")
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        for part in ("Money in and margin", "Top customers", "By service", "Binds", "Health", "Alerts sent",
                     "Billing", "Alpha Supplier", "Inbound SMS (numbers)", "Voice calls"):
            self.assertIn(part, html)
        d = r.context["d"]
        self.assertEqual(d["traffic"]["sms_in"], 3)
        self.assertEqual(d["head"]["cur"], "USD")
        for secret in ("Your code is 987654", "447700900111", "447700900444"):
            self.assertNotIn(secret, html)
        # Bravo's page shows only Bravo
        r = self.client.get(f"/platform/{self.b.pk}/activity/")
        self.assertNotIn("Alpha Supplier", r.content.decode())
        self.assertIn("Bravo Customer", r.content.decode())
        self.assertEqual(r.context["d"]["head"]["revenue"], Decimal("0.10"))

    def test_only_the_platform_admin(self):
        url = f"/platform/{self.a.pk}/activity/"
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(make_login("owner-a", self.a))
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.get("/platform/").status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get("/platform/999999/activity/").status_code, 404)
