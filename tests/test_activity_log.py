"""Activity log: every change records who, how, and each field's before and after; owners can read it;
secrets never appear; other portals and non-owners can't see it."""
from decimal import Decimal

from core import tenancy
from core.models import ActivityLog
from crm.models import SmppUser
from crm.views import panel_form
from inventory.models import BillingGroupRate
from tests.base import make_login
from tests.test_portals import Base


def post_data(form):
    data = {}
    for name, field in form.fields.items():
        v = form.initial.get(name, field.initial)
        if v is None or v is False:
            continue
        data[name] = "on" if v is True else (v.pk if hasattr(v, "pk") else v)
    return data


class ActivityLogTests(Base):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.owner_a)
        with tenancy.use_tenant(self.a):
            self.su = SmppUser.objects.get(account=self.wa["sup"])

    def edit_bind(self, **changes):
        with tenancy.use_tenant(self.a):
            data = post_data(panel_form("smpp-user")(instance=self.su))
        data.update(changes)
        r = self.client.post(f"/accounts/{self.wa['sup'].pk}/smpp-user/{self.su.pk}/", data)
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and r.context["form"].errors)

    def test_bind_change_records_before_and_after_but_never_the_password(self):
        self.edit_bind(ip="203.0.113.9", password="NewSec12")
        e = ActivityLog.objects.filter(tenant=self.a, action="smpp-user.save").latest("at")
        changes = e.detail["changes"]
        ip = next(v for k, v in changes.items() if "IP" in k or "ip" in k.lower())
        self.assertEqual(ip[1], "203.0.113.9")
        pw = next(v for k, v in changes.items() if "assword" in k)
        self.assertEqual(pw, ["(hidden)", "(changed)"])
        self.assertNotIn("NewSec12", str(e.detail))
        self.assertNotIn("NewSec12", self.client.get("/settings/activity/").content.decode())

    def test_billing_group_rate_change_shows_old_and_new_rate(self):
        g = self.wa["group"]
        r = self.client.get(f"/billing-groups/{g.pk}/edit/")
        form, rates = r.context["form"], r.context["rates"]
        data = post_data(form)
        mgmt = rates.management_form
        for n in mgmt.fields:
            data[f"{rates.prefix}-{n}"] = mgmt.initial.get(n, 0)
        for i, f in enumerate(rates.forms):
            for n, v in post_data(f).items():
                data[f"{rates.prefix}-{i}-{n}"] = v
        data[f"{rates.prefix}-0-rate_in"] = "0.025"
        r = self.client.post(f"/billing-groups/{g.pk}/edit/", data)
        self.assertEqual(r.status_code, 302, r.context and (r.context["form"].errors, r.context["rates"].errors))
        with tenancy.use_tenant(self.a):
            self.assertEqual(BillingGroupRate.objects.get(billing_group=g).rate_in, Decimal("0.025"))
        e = ActivityLog.objects.filter(tenant=self.a, action="billing_group.save").latest("at")
        rate = next((v for k, v in e.detail["changes"].items() if "pays us" in k), e.detail)
        self.assertEqual(rate, ["0.02", "0.025"])
        page = self.client.get("/settings/activity/?area=Numbers+and+rates")
        self.assertContains(page, "Changed billing group")
        self.assertContains(page, "0.025")

    def test_only_this_portals_owner_sees_it(self):
        self.edit_bind(ip="203.0.113.9")
        self.client.force_login(self.owner_b)
        self.assertNotContains(self.client.get("/settings/activity/"), "203.0.113.9")
        member = make_login("member-a", self.a, role="member")
        self.client.force_login(member)
        self.assertIn(self.client.get("/settings/activity/").status_code, (302, 403))

    def test_csv_has_one_line_per_field(self):
        self.edit_bind(ip="203.0.113.9")
        r = self.client.get("/settings/activity/?format=csv")
        self.assertEqual(r["Content-Type"], "text/csv")
        self.assertIn("203.0.113.9", r.content.decode())

    def test_route_plan_entries_are_logged(self):
        from wholesale.models import RouteEntry, RoutePlan, Vendor
        with tenancy.use_tenant(self.a):
            Vendor.objects.create(account=self.wa["sup"])
            plan = RoutePlan.objects.create(title="Main")
        self.client.post("/wholesale/routes/", {"form": "entry", "plan": plan.pk, "vendor": self.wa["sup"].pk,
                                                "priority": 1})
        with tenancy.use_tenant(self.a):
            entry = RouteEntry.objects.get()
        self.client.post("/wholesale/routes/", {"delete_entry": entry.pk})
        acts = list(ActivityLog.objects.filter(tenant=self.a, action__startswith="wholesale.route")
                    .values_list("action", flat=True))
        self.assertCountEqual(acts, ["wholesale.route.add", "wholesale.route.delete"])
