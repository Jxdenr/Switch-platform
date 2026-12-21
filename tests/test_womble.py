"""Number allocations (Jaden's womble protocol, 18-19 Dec 2026): seeds from a Supplier's traffic, one number per
1,000 in each busy 100k range, different ranges per Client, the daily run (apps seen more than 5 times), hits
and the 10k block opened on a hit."""
import io
import random
from datetime import timedelta
from decimal import Decimal

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from connector import tools as ct
from assistant.tools import Ctx
from core import tenancy
from core.models import Country, Currency
from crm.models import Account
from inventory import services as inv
from inventory.models import Allocation, BillingGroup, Number
from sms.models import Message
from tests.base import PortalMixin, make_login, make_portal
from tests.explain_audit import missing
from womble import insights as I
from womble import services as W
from womble.models import WombleClient, WombleHit, WombleNumber, WombleRun, WombleSeed

MZ = "25886"  # Mozambique mobile, 12 digits: 258 86 1234567


class Base(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.eur = Currency.objects.get(code="EUR")
        self.mz = Country.objects.get(iso2="MZ")
        self.mmd = Account.objects.create(title="MMD", is_supplier=True)
        self.dream = Account.objects.create(title="Dream SMS", is_client=True, billing_email="admin@dream.test")
        self.falcon = Account.objects.create(title="Falcon SMS", is_client=True)
        self.now = timezone.now()
        self.rng = random.Random(7)

    def sms(self, dest, sender="PayPal", body="Your code is 123456", ago=1, **kw):
        kw.setdefault("supplier_code", "smpp:0x0B")
        return Message.objects.create(received_at=self.now - timedelta(hours=ago), supplier=self.mmd, source=sender,
                                      destination=dest, body=body, **kw)

    def traffic(self):
        # Busiest block 258861 (3 SMS), then 258862 (2 kakao), then 258863 (1).
        for d in ("258861000001", "258861000001", "258861055555"):
            self.sms(d)
        self.sms("258862100000", sender="kakao", body="[Kakao] 4321 code")
        self.sms("258862100001", sender="kakao", body="[Kakao] 9999 code")
        self.sms("258863000000", sender="TikTok")


class Seeds(Base):
    def test_busiest_100k_blocks_first_with_masked_content(self):
        self.traffic()
        seeds = W.find_seeds(self.mmd, self.now - timedelta(hours=24), self.now)
        self.assertEqual([s["block"] for s in seeds], ["2588610", "2588621", "2588630"])
        top = seeds[0]
        self.assertEqual((top["seed"], top["messages"], top["country"]), ("258861000001", 3, self.mz))
        self.assertEqual(top["sids"], "PayPal")
        self.assertEqual(top["content"], "Your code is ######")  # codes never reach a Client file

    def test_only_chosen_apps_count(self):
        self.traffic()
        seeds = W.find_seeds(self.mmd, self.now - timedelta(hours=24), self.now, apps={"kakao"})
        self.assertEqual([s["block"] for s in seeds], ["2588621"])

    def test_one_free_number_from_every_1000(self):
        group = BillingGroup.objects.create(supplier=self.mmd, title="Held", country=self.mz, currency=self.eur)
        held = [f"2588610{i:05d}" for i in range(1000)]  # the whole first 1,000 is already on the switch
        inv.add_numbers(group, held)
        nums = W.pick_numbers("2588610", 1000, self.rng)
        self.assertEqual(len(nums), 99)
        self.assertEqual(len({n[:-3] for n in nums}), 99)  # one per 1,000 block
        self.assertFalse(set(nums) & set(held))
        self.assertTrue(all(len(n) == 12 and n.startswith("2588610") for n in nums))


class Runs(Base):
    def build(self, client, rate_out="0.0175"):
        seeds = W.find_seeds(self.mmd, self.now - timedelta(hours=24), self.now, exclude=W.used_blocks(), limit=2)
        return W.build_run(self.mmd, client, seeds, Decimal("0.03"), Decimal(rate_out), self.eur,
                           self.now - timedelta(hours=24), self.now, rng=self.rng)

    def test_every_client_gets_different_ranges(self):
        self.traffic()
        a, b = self.build(self.dream), self.build(self.falcon)
        blocks_a = set(a.seeds.values_list("block", flat=True))
        blocks_b = set(b.seeds.values_list("block", flat=True))
        self.assertEqual(len(blocks_a), 2)
        self.assertEqual(blocks_b, {"2588630"})  # only the block left over
        self.assertFalse(blocks_a & blocks_b)
        self.assertEqual(a.numbers.count(), 200)

    def test_a_used_block_is_refused(self):
        self.traffic()
        self.build(self.dream)
        seeds = W.find_seeds(self.mmd, self.now - timedelta(hours=24), self.now, limit=1)
        with self.assertRaises(ValueError):
            W.build_run(self.mmd, self.falcon, seeds, Decimal("0"), Decimal("0.01"), self.eur, self.now, self.now)

    def test_load_puts_numbers_under_the_supplier_and_allocates_them(self):
        self.traffic()
        run = self.build(self.dream)
        one = run.numbers.first().number
        Number.objects.create(number=one, billing_group=BillingGroup.objects.create(
            supplier=self.mmd, title="Someone else", country=self.mz, currency=self.eur))  # taken meanwhile
        allocated, skipped = W.load_run(run)
        self.assertEqual((allocated, skipped), (199, 1))
        run.refresh_from_db()
        self.assertEqual(run.status, WombleRun.LOADED)
        groups = BillingGroup.objects.filter(supplier=self.mmd).exclude(title="Someone else")
        self.assertEqual(groups.count(), 2)  # one per range
        g = groups.first()
        self.assertEqual(g.country, self.mz)
        rate = g.rates.get()
        self.assertEqual((rate.rate_in, rate.rate_out), (Decimal("0.03"), Decimal("0.0175")))
        allocs = Allocation.objects.filter(client=self.dream, ends_at__isnull=True)
        self.assertEqual(allocs.count(), 199)
        self.assertEqual(allocs.first().rates.get().rate_out, Decimal("0.0175"))
        with self.assertRaises(ValueError):
            W.load_run(run)  # never twice

    def test_client_file_has_no_range_columns_and_carries_the_note(self):
        from openpyxl import load_workbook
        self.traffic()
        run = self.build(self.dream)
        wb = load_workbook(io.BytesIO(W.client_file(run)))
        sheet = wb["Numbers"]
        self.assertEqual([c.value for c in sheet[1]], ["Number", "Destination country", "Network", "SID", "Content"])
        self.assertEqual(sheet.max_row, 201)
        texts = " ".join(str(c.value) for row in wb["Ranges"].iter_rows() for c in row if c.value)
        self.assertIn("test all of the numbers", texts)
        self.assertIn("test all of the numbers", W.email_text(run))
        self.assertIn("Mozambique", W.file_name(run))


class HitsAndExpanding(Base):
    def setUp(self):
        super().setUp()
        self.traffic()
        seeds = W.find_seeds(self.mmd, self.now - timedelta(hours=24), self.now, limit=1)
        self.run = W.build_run(self.mmd, self.dream, seeds, Decimal("0.03"), Decimal("0.0175"), self.eur,
                               self.now, self.now, rng=self.rng)
        W.load_run(self.run)
        self.num = self.run.numbers.first().number

    def test_hit_opens_the_10k_block_at_the_same_rate(self):
        st = W.settings_for_portal()
        st.auto_expand = True
        st.save()
        self.sms(self.num, ago=0.5, client=self.dream, status=Message.FORWARDED, supplier_code="smpp:0x00")
        self.sms(self.num, ago=0.4, client=self.dream, status=Message.FAILED)  # Client didn't take it: no hit
        hits, exp = W.check_hits(self.now)
        self.assertEqual((hits, exp), (1, 1))
        block = self.num[:-4]
        mine = Allocation.objects.filter(client=self.dream, ends_at__isnull=True, number__number__startswith=block)
        self.assertEqual(mine.count(), 10000)
        self.assertEqual({r for r in mine.values_list("rates__rate_out", flat=True)}, {Decimal("0.0175")})
        exp_run = WombleRun.objects.get(kind=WombleRun.EXPAND)
        self.assertEqual(exp_run.hit.number.number, self.num)
        # A second hit in the same block doesn't open it again.
        self.sms(self.num, ago=0.1, client=self.dream, status=Message.FORWARDED)
        self.assertEqual(W.check_hits(self.now), (1, 0))
        self.assertEqual(WombleRun.objects.filter(kind=WombleRun.EXPAND).count(), 1)

    def test_without_expand_on_a_hit_is_only_recorded(self):
        self.sms(self.num, ago=0.5, client=self.dream, status=Message.FORWARDED)
        self.assertEqual(W.check_hits(self.now), (1, 0))
        self.assertEqual(WombleHit.objects.count(), 1)
        self.assertFalse(WombleRun.objects.filter(kind=WombleRun.EXPAND).exists())

    def test_tick_runs_every_portal_inside_its_own(self):
        st = W.settings_for_portal()
        st.auto_expand = True
        st.save()
        self.sms(self.num, ago=0.5, client=self.dream, status=Message.FORWARDED)
        with tenancy.all_tenants():
            out = W.tick(self.now)
        self.assertEqual(out[self.tenant.pk], (1, 1, 0))


class Daily(Base):
    def setUp(self):
        super().setUp()
        st = W.settings_for_portal()
        st.daily, st.daily_supplier, st.daily_hour, st.seeds_per_client = True, self.mmd, 0, 2
        st.save()
        self.st = st
        WombleClient.objects.create(client=self.dream, rate_out=Decimal("0.0175"))
        WombleClient.objects.create(client=self.falcon, rate_out=Decimal("0.02"), apps="TikTok")
        for i in range(6):  # PayPal 6 times: more than 5, counts
            self.sms(f"25886100{i:04d}", sender="PayPal")
            self.sms(f"25886200{i:04d}", sender="PayPal")
        for i in range(6):
            self.sms(f"25886300{i:04d}", sender="TikTok")
        for i in range(5):  # exactly 5: doesn't count
            self.sms(f"25886400{i:04d}", sender="Rare")

    def test_daily_run_builds_loads_and_splits_ranges(self):
        runs, notes = W.daily_run(self.now, rng=self.rng)
        self.assertEqual(len(runs), 2)
        by = {r.client: set(r.seeds.values_list("block", flat=True)) for r in runs}
        self.assertEqual(by[self.falcon] & {"2588630"}, {"2588630"})  # asked for TikTok: gets the TikTok range
        self.assertFalse(by[self.falcon] & by[self.dream])
        self.assertNotIn("2588640", set().union(*by.values()))  # "Rare" seen only 5 times
        self.assertTrue(all(r.status == WombleRun.LOADED for r in runs))
        self.assertEqual(Allocation.objects.filter(client=self.dream, ends_at__isnull=True).count(),
                         sum(r.numbers.filter(skipped=False).count() for r in runs if r.client == self.dream))
        self.assertEqual(W.daily_run(self.now)[0], [])  # once a day

    def test_not_before_the_hour_and_not_when_off(self):
        self.st.daily_hour = 23
        self.st.save()
        early = self.now.replace(hour=1)
        self.assertEqual(W.daily_run(early)[0], [])
        self.st.daily = False
        self.st.save()
        self.assertEqual(W.daily_run(self.now.replace(hour=23, minute=30))[0], [])


class Pages(Base):
    def setUp(self):
        super().setUp()
        self.owner = make_login("owner", self.tenant)
        self.client.force_login(self.owner)
        self.traffic()

    def test_build_load_and_file_from_the_pages(self):
        r = self.client.post("/numbers/allocations/new/", {"supplier": self.mmd.pk, "client": self.dream.pk,
                                                           "hours": 24, "seeds": 2, "apps": "", "rate_in": "0.03",
                                                           "rate_out": "0.0175", "currency": self.eur.pk})
        run = WombleRun.objects.get()
        self.assertRedirects(r, f"/numbers/allocations/{run.pk}/")
        self.assertEqual(run.status, WombleRun.DRAFT)
        page = self.client.get(f"/numbers/allocations/{run.pk}/")
        self.assertContains(page, "Load and allocate")
        self.client.post(f"/numbers/allocations/{run.pk}/action/", {"action": "load"})
        run.refresh_from_db()
        self.assertEqual(run.status, WombleRun.LOADED)
        f = self.client.get(f"/numbers/allocations/{run.pk}/file.xlsx")
        self.assertIn("Dream SMS", f["Content-Disposition"])

    def test_settings_need_a_supplier_when_daily_is_on(self):
        r = self.client.post("/numbers/allocations/", {"form": "settings", "s-daily": "on", "s-daily_hour": 6,
                                                       "s-min_sid_count": 5, "s-seeds_per_client": 30})
        self.assertContains(r, "Pick the Supplier")
        r = self.client.post("/numbers/allocations/", {"form": "settings", "s-daily": "on", "s-daily_supplier": self.mmd.pk,
                                                       "s-daily_hour": 99, "s-min_sid_count": 5, "s-seeds_per_client": 30})
        self.assertContains(r, "0 to 23")

    def test_every_page_is_explained(self):
        WombleClient.objects.create(client=self.dream, rate_out=Decimal("0.01"))
        seeds = W.find_seeds(self.mmd, self.now - timedelta(hours=24), self.now, limit=1)
        run = W.build_run(self.mmd, self.dream, seeds, Decimal("0"), Decimal("0.01"), self.eur, self.now, self.now)
        for url in ("/numbers/allocations/", "/numbers/allocations/new/", f"/numbers/allocations/{run.pk}/"):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, url)
            self.assertEqual(missing(r.content.decode(), r.resolver_match.url_name), [], url)

    def test_another_portal_cant_open_a_run(self):
        seeds = W.find_seeds(self.mmd, self.now - timedelta(hours=24), self.now, limit=1)
        run = W.build_run(self.mmd, self.dream, seeds, Decimal("0"), Decimal("0.01"), self.eur, self.now, self.now)
        other = make_portal("Other")
        self.client.force_login(make_login("other", other))
        self.assertEqual(self.client.get(f"/numbers/allocations/{run.pk}/").status_code, 404)
        self.assertEqual(self.client.get(f"/numbers/allocations/{run.pk}/file.xlsx").status_code, 404)


class ConnectorTools(Base):
    def test_status_file_and_mark_sent(self):
        self.traffic()
        owner = make_login("owner", self.tenant)
        seeds = W.find_seeds(self.mmd, self.now - timedelta(hours=24), self.now, limit=1)
        run = W.build_run(self.mmd, self.dream, seeds, Decimal("0.03"), Decimal("0.0175"), self.eur, self.now,
                          self.now, rng=self.rng)
        W.load_run(run)
        ctx = Ctx(owner)
        st = ct.womble_status(ctx)
        self.assertEqual(st["not_sent_yet"], [run.pk])
        f = ct.womble_client_file(ctx, run.pk)
        self.assertEqual(len(f["rows"]), 100)
        self.assertEqual(f["client_email"], "admin@dream.test")
        self.assertIn("test all", f["disclaimer"])
        ct.womble_mark_emailed(ctx, run.pk, "Connie")
        self.assertEqual(ct.womble_status(ctx)["not_sent_yet"], [])
        self.assertIn("womble_status", ct.available(ctx))


class Adopt(Base):
    def test_numbers_loaded_by_hand_become_runs(self):
        g = BillingGroup.objects.create(supplier=self.mmd, title="MZ by hand", country=self.mz, currency=self.eur)
        inv.add_numbers(g, ["258861000123", "258861001456", "258870000001"])
        inv.allocate(list(Number.objects.all()), self.dream, None,
                     rates=[dict(slot=1, payment_terms=None, time_of_day=None, rate_out=Decimal("0.0175"))])
        self.assertEqual(W.adopt(self.mmd), {self.dream: 3})
        run = WombleRun.objects.get()
        self.assertEqual((run.status, run.rate_out), (WombleRun.LOADED, Decimal("0.0175")))
        self.assertEqual(W.used_blocks(), {"2588610", "2588700"})
        self.assertEqual(W.adopt(self.mmd), {})  # never twice


class Insights(Base):
    """Jaden, 20 Dec: the agent should know what's going in and out, which numbers and apps appear most and which
    destination + app pairings are strong."""

    def setUp(self):
        super().setUp()
        # Keep each day's batch on one calendar date: just after midnight UTC, "1-3 hours ago" would straddle it
        # and the pair would spread over 4 dates instead of 3.
        base = 1 if self.now.hour >= 4 else self.now.hour + 1
        for day in range(3):  # PayPal to 258861 every day: a steady, strong pair
            for i in range(5):
                self.sms(f"25886100{i:04d}", ago=day * 24 + base + i % 3)
        self.sms("258862100000", sender="kakao", body="[Kakao] 4321 code", ago=2)
        self.sms("258862100000", sender="KAKAO", body="[Kakao] 4321 code", ago=3)
        self.sms("258861000000", sender="PayPal", ago=200)  # the window before

    def test_apps_pairs_ranges_and_numbers(self):
        r = I.traffic(self.mmd, self.now - timedelta(days=7), self.now + timedelta(minutes=1))
        self.assertEqual(r["totals"]["sms"], 17)
        self.assertEqual(r["totals"]["sent_back"], 17)
        self.assertEqual([a["app"] for a in r["apps"]], ["PayPal", "kakao"])
        self.assertEqual(r["apps"][1]["sms"], 2)  # KAKAO and kakao are one app
        top = r["pairs"][0]
        self.assertEqual((top["app"], top["country"], top["sms"], top["label"]), ("PayPal", "MZ", 15, "Strong"))
        self.assertEqual(top["spread"], 3)
        self.assertEqual(r["ranges"][0]["range"], "2588610")
        self.assertFalse(r["ranges"][0]["new"])  # PayPal hit it in the week before too
        self.assertTrue(next(g for g in r["ranges"] if g["range"] == "2588621")["new"])
        self.assertEqual(r["free_ranges"][0]["range"], "2588610")
        self.assertEqual(r["numbers"][0]["sms"], 3)
        self.assertTrue(any("PayPal" in h for h in r["headlines"]))

    def test_given_ranges_and_hits_per_client(self):
        seeds = W.find_seeds(self.mmd, self.now - timedelta(days=7), self.now, limit=1)
        run = W.build_run(self.mmd, self.dream, seeds, Decimal("0.03"), Decimal("0.0175"), self.eur, self.now,
                          self.now, rng=self.rng)
        W.load_run(run)
        n = run.numbers.first().number
        self.sms(n, status=Message.FORWARDED, client=self.dream, supplier_code="smpp:0x00")
        self.sms(n)
        r = I.traffic(self.mmd, self.now - timedelta(days=1), self.now + timedelta(minutes=1))
        c = r["allocations"]["clients"][0]
        self.assertEqual((c["client"], c["sms"], c["accepted"], c["sent_back"]), ("Dream SMS", 2, 1, 1))
        self.assertEqual(r["out_by_client"][0]["client"], "Dream SMS")
        self.assertNotIn("2588610", [g["range"] for g in r["free_ranges"]])
        self.assertEqual(next(g for g in r["ranges"] if g["range"] == "2588610")["given_to"], ["Dream SMS"])

    def test_page_tool_and_command(self):
        owner = make_login("owner", self.tenant)
        self.client.force_login(owner)
        page = self.client.get(f"/numbers/allocations/insights/?supplier={self.mmd.pk}&days=7")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "PayPal")
        self.assertEqual(missing(page.content.decode(), page.resolver_match.url_name), [])
        ov = self.client.get("/numbers/allocations/")
        self.assertContains(ov, "/numbers/allocations/insights/")
        ctx = Ctx(owner)
        self.assertIn("womble_insights", ct.available(ctx))
        res = ct.womble_insights(ctx, supplier="MMD", hours=24 * 7)
        self.assertEqual(res["apps"][0]["app"], "PayPal")
        out = io.StringIO()
        call_command("womble", portal=self.tenant.name, insights=168, supplier="MMD", stdout=out)
        self.assertIn("Strong", out.getvalue())

    def test_not_private_hides_phone_senders_and_short_numbers(self):
        self.sms("258861000777", sender="+447700900123", body="Call me")
        self.sms("258861000777", sender="+447700900123", body="Call me")
        self.sms("12345", sender="PayPal")
        self.sms("12345", sender="PayPal")
        owner = make_login("owner", self.tenant)
        ctx = Ctx(owner)
        ctx.private = False
        res = str(ct.womble_insights(ctx, supplier="MMD", hours=24 * 7, top=100))
        self.assertNotIn("447700900123", res)
        self.assertNotIn("12345", res)
        self.assertNotIn("258861000777", res)
        self.assertIn("(phone number)", res)

    def test_unknown_supplier_is_refused(self):
        self.client.force_login(make_login("owner", self.tenant))
        self.assertEqual(self.client.get("/numbers/allocations/insights/?supplier=999999").status_code, 404)
        self.assertEqual(self.client.get("/numbers/allocations/insights/?supplier=abc").status_code, 404)
        self.assertEqual(self.client.get("/numbers/allocations/insights/?supplier=all").status_code, 200)

    def test_another_portal_sees_none_of_it(self):
        other = make_portal("Other")
        with tenancy.use_tenant(other):
            r = I.traffic(None, self.now - timedelta(days=7), self.now)
        self.assertEqual(r["totals"]["sms"], 0)
