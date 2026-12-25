"""route_check (a dry run of one SMS through the live router) and connection_check (one-call bind diagnosis):
the assistant answers 'where would this go?' and 'why is this bind down?' from the switch's own logic."""
from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from assistant import tools
from core.models import Currency, Profile
from crm.models import SmppUser
from inventory.models import BillingGroup, Number
from monitor.models import BindEvent
from tests.base import PortalMixin, make_login
from tests.test_wholesale import world
from wholesale.models import OutboundMessage as M, VendorBind


class RouteCheckTests(PortalMixin, TestCase):
    def setUp(self):
        world(self)
        self.owner = make_login("owner", self.tenant)
        self.ctx = tools.Ctx(self.owner)
        SmppUser.objects.create(account=self.cust_acc, role=SmppUser.WHOLESALE, title="out", username="buyerout",
                                password="pw")
        VendorBind.objects.filter(pk=self.b1.pk).update(bound=True)

    def run_tool(self, ctx, name, **args):
        out, err = tools.run(ctx, name, args)
        self.assertFalse(err, out)
        return out

    def test_carried_to_cheapest_client_with_margin_and_bind_state(self):
        out = self.run_tool(self.ctx, "route_check", supplier_id=self.cust_acc.pk, number="447700900123",
                            sender="MyBank")
        self.assertEqual(out["stream"], "Wholesale (carried on)")
        self.assertIn("sent to Cheap Vendor", out["outcome"])
        first = out["clients_in_order"][0]
        self.assertEqual((first["client"], first["bind_up"]), ("Cheap Vendor", True))
        self.assertEqual(Decimal(str(first["margin_per_message"])), Decimal("0.020"))
        self.assertEqual(out["answer"]["code"], "smpp:0x00")
        self.assertEqual(M.objects.count(), 0)  # nothing saved

    def test_skips_a_client_whose_bind_is_down(self):
        VendorBind.objects.update(bound=False)
        VendorBind.objects.filter(pk=self.b2.pk).update(bound=True)
        out = self.run_tool(self.ctx, "route_check", supplier_id=self.cust_acc.pk, number="447700900123")
        self.assertIn("sent to Good Vendor (Cheap Vendor skipped: bind down)", out["outcome"])

    def test_no_rate_is_refused_with_the_real_code(self):
        out = self.run_tool(self.ctx, "route_check", supplier_id=self.cust_acc.pk, number="33612345678")
        self.assertEqual(out["stream"], "Refused by the router")
        self.assertEqual(out["answer"]["code"], "smpp:0x0B")
        self.assertFalse(out["checks"][-1]["ok"])

    def test_sender_not_allowed(self):
        self.cust.allowed_senders = "Shop"
        self.cust.save()
        out = self.run_tool(self.ctx, "route_check", supplier_id=self.cust_acc.pk, number="447700900123",
                            sender="MyBank")
        self.assertEqual(out["answer"]["code"], "smpp:0x0A")

    def test_without_carry_on_it_is_sent_back(self):
        SmppUser.objects.filter(account=self.cust_acc).delete()
        out = self.run_tool(self.ctx, "route_check", supplier_id=self.cust_acc.pk, number="447700900123")
        self.assertEqual(out["stream"], "Sent back")
        self.assertEqual(out["answer"]["code"], "smpp:0x0B")

    def test_our_number_takes_the_our_numbers_stream(self):
        bg = BillingGroup.objects.create(supplier=self.cust_acc, title="UK block", country=self.uk,
                                         currency=Currency.objects.first())
        Number.objects.create(number="447700900555", billing_group=bg)
        out = self.run_tool(self.ctx, "route_check", supplier_id=self.cust_acc.pk, number="447700900555")
        self.assertEqual(out["stream"], "Our numbers")

    def test_money_hidden_without_the_money_section(self):
        member = make_login("member", self.tenant, role=Profile.ROLE_MEMBER, sections=["wholesale"])
        ctx = tools.Ctx(member)
        out = self.run_tool(ctx, "route_check", supplier_id=self.cust_acc.pk, number="447700900123")
        self.assertNotIn("money_in_per_message", out)
        self.assertNotIn("margin_per_message", out["clients_in_order"][0])


class ConnectionCheckTests(PortalMixin, TestCase):
    def setUp(self):
        world(self)
        self.owner = make_login("owner", self.tenant)
        self.ctx = tools.Ctx(self.owner)
        self.login = SmppUser.objects.create(account=self.cust_acc, role=SmppUser.WHOLESALE, title="out",
                                             username="buyerout", password="pw", ip="10.0.0.1")

    def event(self, kind, obj, event, reason="", ip="", code="", ago=1):
        BindEvent.objects.create(at=timezone.now() - timedelta(hours=ago), account_id=obj.account_id, kind=kind,
                                 bind_id=obj.pk, label="x", event=event, reason=reason, ip=ip, code=code)

    def check(self, bind_type, obj):
        out, err = tools.run(self.ctx, "connection_check", {"bind_type": bind_type, "bind_id": obj.pk})
        self.assertFalse(err, out)
        return out

    def test_never_tried_to_log_in(self):
        out = self.check("smpp_user", self.login)
        self.assertEqual(out["status"], "Down")
        self.assertIn("hasn't tried", " ".join(out["findings"]))
        self.assertIn("buyerout", " ".join(out["next_steps"]))

    def test_ip_not_allowed(self):
        self.event("smpp_user", self.login, "refused", "Connected from 1.2.3.4, which isn't on this login's "
                   "allowed IP list.", ip="1.2.3.4", code="smpp:0x0D")
        out = self.check("smpp_user", self.login)
        self.assertIn("allowed IP list", " ".join(out["findings"]))
        self.assertIn("1.2.3.4", " ".join(out["next_steps"]))
        self.assertEqual(out["latest_problem"]["ip"], "1.2.3.4")

    def test_wrong_password(self):
        self.event("smpp_user", self.login, "refused", "Wrong password.", code="smpp:0x0E")
        out = self.check("smpp_user", self.login)
        self.assertIn("password", " ".join(out["next_steps"]))

    def test_our_bind_times_out_points_at_their_firewall(self):
        self.event("vendor_bind", self.b1, "down", "No answer from their server in time.", code="net:timeout")
        out = self.check("vendor_bind", self.b1)
        self.assertIn("whitelist our IP", " ".join(out["next_steps"]))

    def test_flapping(self):
        VendorBind.objects.filter(pk=self.b1.pk).update(bound=True)
        for i in range(6):
            self.event("vendor_bind", self.b1, "down", "Connection dropped.", ago=i + 1)
        out = self.check("vendor_bind", self.b1)
        self.assertEqual(out["status"], "Up, but unstable")
        self.assertEqual(out["last_7_days"]["dropped_last_24h"], 6)

    def test_switched_off(self):
        VendorBind.objects.filter(pk=self.b1.pk).update(enabled=False)
        self.assertEqual(self.check("vendor_bind", self.b1)["status"], "Switched off")


class RouteCheckLetters(PortalMixin, TestCase):
    """#398: a number with a letter in it is refused, never checked as a different number."""
    setUp = RouteCheckTests.setUp

    def test_letter_in_number_is_refused(self):
        out, err = tools.run(self.ctx, "route_check", {"supplier_id": self.cust_acc.pk, "number": "4477OO900100"})
        self.assertTrue(err, out)
        self.assertIn("letters", str(out))
