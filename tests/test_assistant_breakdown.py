"""traffic_breakdown and the slimmer record searches: the assistant sees patterns across every record (by error,
Client, country, hour) instead of the newest 25 records, each code's meaning comes once, and client logins never
see the other side of the hop."""
import json
from datetime import timedelta

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from assistant import tools
from core.models import Country, Profile
from crm.models import Account
from sms.models import Message
from tests.base import PortalMixin, make_login
from voice.models import Call
from wholesale.models import OutboundMessage as OM


class BreakdownTests(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.owner = make_login("owner", self.tenant)
        self.ctx = tools.Ctx(self.owner)
        self.sup = Account.objects.create(title="Ardent", is_supplier=True)
        self.corvus = Account.objects.create(title="Corvus", is_client=True, client_kind="route")
        self.bright = Account.objects.create(title="Brightwave", is_client=True, client_kind="route")
        self.india = Country.objects.get(name="India")
        self.kenya = Country.objects.get(name="Kenya")
        now = self.ctx.now
        # India via Corvus: 6 unknown subscriber, 2 delivered. India via Brightwave: 4 delivered.
        self.sms(6, self.corvus, self.india, OM.UNDELIVERED, "UNDELIV", "001", now - timedelta(hours=2))
        self.sms(2, self.corvus, self.india, OM.DELIVERED, "DELIVRD", "000", now - timedelta(hours=2))
        self.sms(4, self.bright, self.india, OM.DELIVERED, "DELIVRD", "000", now - timedelta(hours=3))
        # Kenya, 10 days ago: outside the default 7 days
        self.sms(5, self.corvus, self.kenya, OM.UNDELIVERED, "UNDELIV", "034", now - timedelta(days=10))
        self.sms(3, self.corvus, self.india, OM.DELIVERED, "DELIVRD", "000", now - timedelta(hours=1), test=True)

    def sms(self, n, client, country, status, stat, err, at, test=False):
        for _ in range(n):
            OM.objects.create(created_at=at, customer=self.sup, vendor=client, country=country, status=status,
                              stat=stat, err=err, source="Bank", destination="919812345678", payload=b"x",
                              answer_code="smpp:0x00", test=test)

    def run_tool(self, ctx, name, **args):
        out, err = tools.run(ctx, name, args)
        self.assertFalse(err, out)
        return out

    def test_groups_by_client_and_error_with_meanings_once(self):
        out = self.run_tool(self.ctx, "traffic_breakdown", what="outbound_sms", by=["client", "error"])
        self.assertEqual(out["total"]["messages"], 12)  # test-bind traffic and older traffic left out
        self.assertEqual(out["total"]["delivered_pct"], 50.0)
        top = out["groups"][0]
        self.assertEqual((top["client"], top["error"], top["messages"]), ("Corvus", "001 unknownSubscriber", 6))
        self.assertEqual(top["share_pct"], 50.0)
        self.assertIn("001 unknownSubscriber", out["code_meanings"])
        self.assertIn("doesn't exist", out["code_meanings"]["001 unknownSubscriber"]["meaning"])

    def test_delivery_per_client_and_filters(self):
        out = self.run_tool(self.ctx, "traffic_breakdown", what="outbound_sms", by="client", country="IN")
        by = {g["client"]: g for g in out["groups"]}
        self.assertEqual(by["Corvus"]["delivered_pct"], 25.0)
        self.assertEqual(by["Brightwave"]["delivered_pct"], 100.0)
        self.assertEqual(out["filters"]["country"], "India")
        old = self.run_tool(self.ctx, "traffic_breakdown", what="outbound_sms", by="country", days=30)
        self.assertEqual({g["country"] for g in old["groups"]}, {"India", "Kenya"})
        one = self.run_tool(self.ctx, "traffic_breakdown", what="outbound_sms", by="client", code="err:001")
        self.assertEqual([(g["client"], g["messages"]) for g in one["groups"]], [("Corvus", 6)])

    def test_by_hour_is_in_time_order(self):
        out = self.run_tool(self.ctx, "traffic_breakdown", what="outbound_sms", by="hour")
        hours = [g["hour"] for g in out["groups"]]
        self.assertEqual(hours, sorted(hours))

    def test_bad_dimension_says_what_is_allowed(self):
        out, err = tools.run(self.ctx, "traffic_breakdown", {"what": "calls", "by": ["error"]})
        self.assertTrue(err)
        self.assertIn("hangup", out["error"])

    def test_calls_asr_acd(self):
        now = self.ctx.now
        for i, (billsec, cause, sip) in enumerate([(60, "NORMAL_CLEARING", 200), (120, "NORMAL_CLEARING", 200),
                                                   (0, "USER_BUSY", 486), (0, "USER_BUSY", 486)]):
            Call.objects.create(uuid=f"c{i}", start_stamp=now - timedelta(hours=1), number_called="254700000000",
                                billsec=billsec, billable_seconds=billsec, hangup_cause=cause, sip_code=sip,
                                supplier=self.sup, client=self.corvus, country=self.kenya)
        out = self.run_tool(self.ctx, "traffic_breakdown", what="calls", by="hangup")
        self.assertEqual(out["total"]["asr_pct"], 50.0)
        self.assertEqual(out["total"]["acd_seconds"], 90.0)
        self.assertEqual(out["total"]["billable_minutes"], 3.0)
        self.assertEqual({g["hangup"] for g in out["groups"]}, {"NORMAL_CLEARING", "USER_BUSY"})
        sip = self.run_tool(self.ctx, "traffic_breakdown", what="calls", by="sip")
        self.assertIn("486 Busy Here", sip["code_meanings"])
        failed = self.run_tool(self.ctx, "find_calls", answered=False, client_id=self.corvus.pk)
        self.assertEqual(failed["matching"], 2)
        self.assertEqual(failed["calls"][0]["sip_answer"], "486 Busy Here")
        self.assertEqual(failed["calls"][0]["supplier"], "Ardent")

    def test_inbound(self):
        for status in (Message.FORWARDED, Message.FORWARDED, Message.FAILED):
            Message.objects.create(received_at=self.ctx.now - timedelta(hours=1), supplier=self.sup,
                                   client=self.corvus, source="447700900001", destination="447700900002",
                                   status=status)
        out = self.run_tool(self.ctx, "traffic_breakdown", what="inbound_sms", by=["client", "sender"])
        g = out["groups"][0]
        self.assertEqual((g["messages"], g["forwarded"], g["forward_failed"]), (3, 2, 1))
        self.assertNotIn("900001", g["sender"])  # a person's number is only hinted at

    def test_client_login_sees_only_its_own_side(self):
        cli = make_login("cli", self.tenant, role=Profile.ROLE_CLIENT, account=self.sup)
        ctx = tools.Ctx(cli)
        out = self.run_tool(ctx, "traffic_breakdown", what="outbound_sms", by="country")
        self.assertEqual(out["total"]["messages"], 12)
        out, err = tools.run(ctx, "traffic_breakdown", {"what": "outbound_sms", "by": ["client"]})
        self.assertTrue(err)  # they never see which Client carried it
        other = make_login("other", self.tenant, role=Profile.ROLE_CLIENT, account=self.bright)
        mine = self.run_tool(tools.Ctx(other), "traffic_breakdown", what="outbound_sms", by="status")
        self.assertEqual(mine["total"]["messages"], 0)

    def test_team_member_needs_the_section(self):
        tm = make_login("tm", self.tenant, role=Profile.ROLE_MEMBER, sections=["sms"])
        out, err = tools.run(tools.Ctx(tm), "traffic_breakdown", {"what": "outbound_sms"})
        self.assertTrue(err)
        out, err = tools.run(tools.Ctx(tm), "traffic_breakdown", {"what": "inbound_sms"})
        self.assertFalse(err)

    def test_record_search_sends_each_meaning_once_and_says_how_many_are_hidden(self):
        self.sms(30, self.corvus, self.india, OM.UNDELIVERED, "UNDELIV", "001", self.ctx.now - timedelta(hours=1))
        out = self.run_tool(self.ctx, "find_outbound_sms", customer_id=self.sup.pk, client_id=self.corvus.pk,
                            code="err:001")
        self.assertEqual(len(out["messages"]), 25)
        self.assertEqual(out["more_not_shown"], 11)
        self.assertEqual(out["messages"][0]["codes"]["receipt_err"], "001 unknownSubscriber")
        self.assertEqual(len(out["code_meanings"]), 3)  # 0x00, UNDELIV, 001: once each, not 36 times
        from assistant.engine import MAX_TOOL_CHARS
        self.assertLess(len(json.dumps(out, default=str)), MAX_TOOL_CHARS)  # the model sees all 25, uncut


class SmallFixes(PortalMixin, TestCase):
    def setUp(self):
        self.owner = make_login("owner", self.tenant)
        self.ctx = tools.Ctx(self.owner)

    def test_find_accounts_says_when_some_are_not_shown(self):
        for i in range(105):
            Account.objects.create(title=f"Carrier {i:03d}", is_client=True)
        out = tools.find_accounts(self.ctx)
        self.assertEqual((len(out["accounts"]), out["total"]), (100, 105))
        self.assertIn("5 more", out["note"])
        self.assertNotIn("note", tools.find_accounts(self.ctx, "Carrier 001"))

    def test_stopped_matches_the_verdict_when_only_last_week_had_traffic(self):
        call_command("seed_lookups", verbosity=0)
        sup = Account.objects.create(title="Kestrel", is_supplier=True)
        cl = Account.objects.create(title="Fennick", is_client=True, client_kind="route")
        uk = Country.objects.get(name="United Kingdom")
        for _ in range(200):
            OM.objects.create(created_at=self.ctx.now - timedelta(days=7, hours=1), customer=sup, vendor=cl,
                              country=uk, source="Bank", destination="447700900000", payload=b"x")
        got = tools.traffic_changes(self.ctx, period="hours", hours=3, what="outbound_sms")["outbound_sms"]
        row = got["real_drops"][0]
        self.assertEqual(row["verdict"], "stopped")
        self.assertTrue(row["stopped"])
