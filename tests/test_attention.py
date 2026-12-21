"""Dashboard "Needs attention" (Jaden, 2026-12-16): only real problems. Binds down, traffic drops against the
day before and the same day last week, errors, and losses (which can be marked intentional). No numbers-allocated
line any more."""
from datetime import timedelta
from decimal import Decimal

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from core import attention
from crm.models import Account, SmppUser
from monitor.models import AlertSettings, IntentionalLoss
from sms.models import Message
from tests.base import PortalMixin, make_login
from voice.models import Call
from wholesale.models import OutboundMessage as Out

SEE_ALL = {"customers": True, "sms": True, "voice": True, "wholesale": True, "money": True, "numbers": True}


class NeedsAttention(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.owner = make_login("owner", self.tenant)
        self.client.force_login(self.owner)
        self.sup = Account.objects.create(title="Core Telecom", is_supplier=True)
        self.cli = Account.objects.create(title="Dream SMS", is_client=True)
        self.now = timezone.now()

    def sms(self, n, ago_hours, status=Message.FORWARDED, rate_in="0.010", rate_out="0.004", client=True):
        at = self.now - timedelta(hours=ago_hours)
        Message.objects.bulk_create([Message(
            tenant=self.tenant, supplier=self.sup, client=self.cli if client else None, source="447700900000",
            destination="447700900111", status=status, received_at=at, currency="GBP",
            rate_in=Decimal(rate_in), rate_out=Decimal(rate_out)) for _ in range(n)])

    def items(self, kind=None):
        got = attention.items(self.owner, SEE_ALL, now=self.now)
        return [i for i in got if kind is None or i["kind"] == kind]

    # --- what's gone ---
    def test_no_numbers_allocated_line(self):
        html = self.client.get("/").content.decode()
        self.assertNotIn("numbers allocated", html)
        self.assertIn("Needs attention", html)
        self.assertIn("Nothing needs you right now", html)

    # --- drops ---
    def test_drop_against_day_before_is_flagged_for_supplier_and_client(self):
        self.sms(300, 30)   # the day before
        self.sms(100, 2)    # last 24 hours: down 67%
        drops = self.items("drop")
        titles = " | ".join(d["title"] for d in drops)
        self.assertIn("Core Telecom (Supplier): SMS dropped", titles)
        self.assertIn("Dream SMS (Client): SMS dropped", titles)
        self.assertIn("down 67% on the day before (300)", drops[0]["detail"])
        self.assertEqual(drops[0]["level"], "warn")

    def test_drop_against_same_day_last_week(self):
        self.sms(200, 24 * 7 + 3)  # same 24 hours a week ago
        self.sms(85, 30)           # day before: about the same as now, no drop there
        self.sms(80, 3)
        d = self.items("drop")[0]
        self.assertIn("same day last week (200)", d["detail"])
        self.assertNotIn("day before", d["detail"])

    def test_both_comparisons_must_agree(self):
        # Quiet weekend: well down on the busy day before, but the same as the same day last week.
        self.sms(300, 30)
        self.sms(110, 24 * 7 + 3)
        self.sms(100, 2)
        self.assertEqual(self.items("drop"), [])
        # Down on both: flagged, and the detail names both.
        Message.objects.all().delete()
        self.sms(300, 30)
        self.sms(280, 24 * 7 + 3)
        self.sms(100, 2)
        d = self.items("drop")[0]
        self.assertIn("day before (300)", d["detail"])
        self.assertIn("same day last week (280)", d["detail"])

    def test_default_is_30_and_a_login_can_watch_closer(self):
        from monitor.models import DropWatch
        self.sms(300, 30)
        self.sms(300, 24 * 7 + 3)
        self.sms(225, 2)   # down 25% on both
        self.assertEqual(self.items("drop"), [])
        self.sms(15, 2)    # 240: down 20%... still nothing at 30%
        DropWatch.objects.create(user=self.owner, percent=10)  # "tell me if it drops 10%"
        self.assertTrue(self.items("drop"))

    def test_small_dips_and_tiny_volumes_are_ignored(self):
        self.sms(300, 30)
        self.sms(250, 2)   # down 17%: under the 40% default
        self.assertEqual(self.items("drop"), [])
        Message.objects.all().delete()
        self.sms(20, 30)   # below the 100 SMS floor
        self.assertEqual(self.items("drop"), [])

    def test_stopped_is_red(self):
        self.sms(300, 30)
        d = self.items("drop")[0]
        self.assertEqual(d["level"], "bad")
        self.assertIn("SMS stopped", d["title"])

    def test_thresholds_are_adjustable(self):
        self.sms(300, 30)
        self.sms(250, 2)
        cfg = AlertSettings.for_tenant(self.tenant)
        cfg.drop_percent = 25
        cfg.drop_min_sms = 100
        cfg.save()
        self.assertEqual(self.items("drop"), [])  # 17% still under 25%
        self.client.post("/settings/alerts/", {"action": "attention", "att-drop_percent": "25",
                                               "att-drop_min_sms": "10", "att-drop_min_minutes": "5"})
        cfg.refresh_from_db()
        self.assertEqual((cfg.drop_percent, cfg.drop_min_sms), (25, 10))

    def test_voice_minutes_drop(self):
        for h, secs in ((30, 3600 * 2), (2, 600)):
            Call.objects.create(uuid=f"c{h}", start_stamp=self.now - timedelta(hours=h), number_called="447700900444",
                                supplier=self.sup, client=self.cli, billable_seconds=secs, currency="GBP")
        d = [x for x in self.items("drop") if "calls" in x["title"]]
        self.assertTrue(d)
        self.assertIn("minutes in the last 24 hours", d[0]["detail"])

    def test_outbound_drop_counts_supplier_and_client(self):
        for h, n in ((30, 150), (2, 10)):
            Out.objects.bulk_create([Out(tenant=self.tenant, created_at=self.now - timedelta(hours=h), customer=self.sup,
                                         vendor=self.cli, source="Shop", destination="447700900555",
                                         status=Out.DELIVERED) for _ in range(n)])
        titles = [x["title"] for x in self.items("drop")]
        self.assertIn("Core Telecom (Supplier): SMS dropped", titles)
        self.assertIn("Dream SMS (Client): SMS dropped", titles)

    # --- losses ---
    def test_loss_flagged_and_can_be_marked_intentional(self):
        self.sms(10, 1, rate_in="0.002", rate_out="0.005")
        loss = self.items("loss")
        self.assertEqual(len(loss), 1)
        self.assertIn("Core Telecom → Dream SMS is losing money", loss[0]["title"])
        self.assertIn("0.03 GBP more than money in", loss[0]["detail"])
        html = self.client.get("/").content.decode()
        self.assertIn("Loss is intentional", html)
        r = self.client.post("/attention/loss-intentional/", {**loss[0]["mute"], "next": "/"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(IntentionalLoss.objects.count(), 1)
        self.assertEqual(self.items("loss"), [])
        # Shown on the Alerts page, where it can be undone
        page = self.client.get("/settings/alerts/").content.decode()
        self.assertIn("Routes you lose money on by choice", page)
        m = IntentionalLoss.objects.get()
        self.client.post(f"/attention/loss-intentional/{m.pk}/undo/")
        self.assertEqual(len(self.items("loss")), 1)

    def test_profitable_route_not_flagged_and_losses_need_money_rights(self):
        self.sms(10, 1)
        self.assertEqual(self.items("loss"), [])
        Message.objects.all().delete()
        self.sms(10, 1, rate_in="0.002", rate_out="0.005")
        no_money = {**SEE_ALL, "money": False}
        self.assertEqual([i for i in attention.items(self.owner, no_money, now=self.now) if i["kind"] == "loss"], [])

    def test_outbound_loss_links_to_whatif(self):
        from core.models import Country
        gb = Country.objects.filter(iso2="GB").first() or Country.objects.first()
        Out.objects.create(created_at=self.now - timedelta(hours=1), customer=self.sup, vendor=self.cli, country=gb,
                           source="Shop", destination="447700900555", status=Out.DELIVERED,
                           charged=Decimal("0.01"), buy_rate=Decimal("0.02"))
        loss = self.items("loss")[0]
        self.assertEqual(loss["href"], f"/wholesale/profit/?supplier={self.sup.pk}&country={gb.pk}")
        self.assertIn(f" to {gb}", loss["title"])

    # --- errors and binds ---
    def test_failures_flagged_and_spike_is_red(self):
        self.sms(95, 30 + 24)           # normal week: no failures
        self.sms(20, 2, status=Message.FAILED)
        self.sms(80, 2)
        e = self.items("error")[0]
        self.assertEqual(e["level"], "bad")
        self.assertIn("20 SMS we couldn't deliver to clients (higher than usual)", e["title"])
        self.assertEqual(e["href"], "/sms/records/?status=failed")

    def test_a_couple_of_failures_are_not_a_problem(self):
        self.sms(2, 2, status=Message.FAILED)
        self.assertEqual(self.items("error"), [])

    def test_bind_down_comes_first(self):
        from monitor.models import Watch
        b = SmppUser.objects.create(account=self.sup, title="main", username="coremain", password="pw",
                                    enabled=True, bound=False)
        Watch.objects.create(key=f"smpp_user:{b.pk}", tenant=self.tenant, label="x", since=self.now, ever_up=True)
        self.sms(300, 30)
        got = self.items()
        self.assertEqual(got[0]["kind"], "bind")
        self.assertEqual(got[0]["href"], f"/accounts/{self.sup.pk}/")
        self.assertIn("Core Telecom · main is down", got[0]["title"])

    def test_mute_needs_a_real_route(self):
        r = self.client.post("/attention/loss-intentional/", {"channel": "sms", "supplier": "999", "client": "998"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(IntentionalLoss.objects.count(), 0)

    def test_never_connected_bind_is_amber_and_many_are_one_line(self):
        SmppUser.objects.create(account=self.sup, title="new", username="corenew", password="pw", enabled=True)
        b = self.items("bind")
        self.assertEqual((b[0]["level"], b[0]["title"]), ("warn", "Core Telecom · new is not connected yet"))
        for i in range(4):
            SmppUser.objects.create(account=self.cli, title=f"b{i}", username=f"dream{i}", password="pw", enabled=True)
        b = self.items("bind")
        self.assertEqual(len(b), 1)
        self.assertEqual((b[0]["title"], b[0]["href"]), ("5 connections down", "/binds/"))

    def test_normal_failure_rate_is_not_flagged(self):
        self.sms(95, 30 + 24)
        self.sms(5, 30 + 24, status=Message.FAILED)   # usually 5%
        self.sms(95, 2)
        self.sms(5, 2, status=Message.FAILED)         # still 5%: normal here
        self.assertEqual(self.items("error"), [])
