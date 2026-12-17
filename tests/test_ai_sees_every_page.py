"""AI help can look up every page the login can see (Jaden, 2026-12-17), with the page's own limits:
sections, Money, owner only, and another portal's data never shows."""
import json
from datetime import date, timedelta
from decimal import Decimal

from django.utils import timezone

from assistant import tools
from core import tenancy
from core.models import Profile
from crm.models import Document
from sms.models import Message
from tests.base import make_login
from tests.test_portals import Base
from voice.models import Call, Ivr, IvrOption, Voicemail

LOOKUPS = ["needs_attention", "dashboard_summary", "sms_stats", "voice_stats", "delivery_quality", "supplier_traffic",
           "rate_card", "invoices", "bill_checks", "route_tests", "captures", "phone_menus", "voicemails",
           "activity_log", "team_and_settings", "traffic_changes"]


class AiSeesEveryPage(Base):
    def setUp(self):
        super().setUp()
        now = timezone.now()
        with tenancy.use_tenant(self.a):
            w = self.wa
            for i in range(3):
                Message.objects.create(received_at=now - timedelta(hours=i + 1), supplier=w["sup"], client=w["cli"],
                                       source="447700900999", destination="447700900100", body="hello",
                                       rate_in=Decimal("0.02"), rate_out=Decimal("0.01"), currency="GBP",
                                       billing_group=w["group"])
            Call.objects.create(uuid="c1", start_stamp=now - timedelta(hours=2), number_called="447700900100",
                                supplier=w["sup"], client=w["cli"], billsec=60, billable_seconds=60, currency="GBP",
                                due_in=Decimal("0.05"), due_out=Decimal("0.03"))
            Document.objects.create(account=w["sup"], kind="invoice", number="INV-A-9", period_start=date(2026, 11, 1),
                                    period_end=date(2026, 11, 30), currency="GBP", total=Decimal("12"),
                                    due_date=timezone.localdate() - timedelta(days=3))
            m = Ivr.objects.create(title="Main menu", greeting_text="Press 1 for sales")
            IvrOption.objects.create(ivr=m, key="1", label="Sales", target_client=w["cli"])
            Voicemail.objects.create(call_uuid="v1", ivr=m, caller_id="447700900555", seconds=7, file="x.wav",
                                     created_at=now)
        with tenancy.use_tenant(self.b):
            Document.objects.create(account=self.wb["sup"], kind="invoice", number="INV-B-9",
                                    period_start=date(2026, 11, 1), period_end=date(2026, 11, 30), currency="GBP")
        self.ctx = tools.Ctx(self.owner_a)

    def run_all(self, ctx):
        out = {}
        with tenancy.use_tenant(self.a):
            names = {d["name"] for d in tools.definitions(ctx)}
            for name in LOOKUPS:
                if name not in names:
                    continue
                args = {"account_id": self.wa["sup"].pk} if name == "rate_card" else {}
                got, err = tools.run(ctx, name, args)
                self.assertFalse(err, f"{name}: {got}")
                json.dumps(got)  # the model gets JSON: nothing in it may fail to serialise
                out[name] = got
        return out

    def test_owner_sees_every_page(self):
        with tenancy.use_tenant(self.a):
            got = self.run_all(self.ctx)
        self.assertEqual(set(got), set(LOOKUPS))
        self.assertEqual(got["dashboard_summary"]["sms_to_our_numbers"], 3)
        self.assertEqual(got["dashboard_summary"]["money_by_currency"][0]["currency"], "GBP")
        self.assertEqual(got["sms_stats"]["rows"][0]["count"], 3)
        self.assertEqual(got["voice_stats"]["rows"][0]["calls"], 1)
        numbers = [d["number"] for d in got["invoices"]["documents"]]
        self.assertEqual(numbers, ["INV-A-9"])  # never another portal's
        self.assertTrue(got["invoices"]["documents"][0]["overdue"])
        menu = got["phone_menus"]["menus"][0]
        self.assertEqual((menu["name"], menu["keys"][0]["goes_to"]), ("Main menu", "Alpha Client"))
        self.assertEqual(got["voicemails"]["voicemails"][0]["caller"], "44770090####")
        self.assertIn("owner-a", [p["username"] for p in got["team_and_settings"]["team"]])
        self.assertNotIn("telegram_bot_token", json.dumps(got["team_and_settings"]))

    def test_member_limited_to_their_sections(self):
        member = make_login("viewer", self.a, role=Profile.ROLE_MEMBER, sections=["sms", "customers"])
        with tenancy.use_tenant(self.a):
            names = {d["name"] for d in tools.definitions(tools.Ctx(member))}
        for hidden in ("sms_stats", "invoices", "voice_stats", "activity_log", "team_and_settings", "supplier_traffic",
                       "phone_menus"):
            self.assertNotIn(hidden, names)
        self.assertIn("needs_attention", names)
        self.assertIn("rate_card", names)
        with tenancy.use_tenant(self.a):
            card, err = tools.run(tools.Ctx(member), "rate_card", {"account_id": self.wa["sup"].pk})
        self.assertFalse(err)
        self.assertIn("No Money section", card.get("note", ""))

    def test_client_login_gets_none_of_them(self):
        cli = make_login("cli", self.a, role=Profile.ROLE_CLIENT, account=self.wa["cli"])
        with tenancy.use_tenant(self.a):
            names = {d["name"] for d in tools.definitions(tools.Ctx(cli))}
        self.assertFalse(names & set(LOOKUPS))
