"""Fake staff + correspondence for test portals, and the AI look-ups that read them."""
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from assistant import tools
from core import tenancy
from core.models import Profile
from crm.models import Account
from tests.base import PortalMixin, make_login, make_portal
from workplace.lookups import _mask
from workplace.models import Correspondence, StaffMember


class DemoWorkplaceTests(PortalMixin, TestCase):
    def setUp(self):
        self.owner = make_login("boss", self.tenant)
        self.kestrel = Account.objects.create(title="Kestrel Messaging", is_supplier=True)
        Account.objects.create(title="Tamarind Telecom", is_supplier=True)

    def fill(self):
        call_command("demo_workplace", "--portal", self.tenant.name, stdout=open("/dev/null", "w"))

    def test_fills_staff_logins_and_threads_and_can_run_again(self):
        self.fill()
        self.assertEqual(StaffMember.objects.count(), 5)
        first = Correspondence.objects.count()
        self.assertGreater(first, 30)
        self.fill()  # refresh: same people, messages replaced not doubled
        self.assertEqual(StaffMember.objects.count(), 5)
        self.assertEqual(Correspondence.objects.count(), first)
        leah = StaffMember.objects.get(name="Leah Moretti")
        self.assertEqual(leah.reports_to.name, "Sarah Okafor")
        self.assertFalse(leah.login.has_usable_password())
        self.assertEqual(leah.login.profile.role, Profile.ROLE_MEMBER)
        self.kestrel.refresh_from_db()
        self.assertEqual(self.kestrel.account_manager, leah.login)
        self.assertTrue(Correspondence.objects.filter(account=self.kestrel, thread__icontains="overdue").exists())
        # A prospect with no account still loads, unlinked.
        self.assertTrue(Correspondence.objects.filter(company="Harbourline Mobile", account=None).exists())
        self.assertTrue(set(Correspondence.objects.values_list("channel", flat=True)) >= {"email", "teams", "whatsapp"})

    @override_settings(APP_ENV="production")
    def test_refused_on_live(self):
        with self.assertRaises(CommandError):
            self.fill()

    def test_owner_searches_member_cannot(self):
        self.fill()
        out = tools.run(tools.Ctx(self.owner), "search_correspondence", {"query": "Nigeria"})[0]
        self.assertGreater(out["found"], 0)
        self.assertIn("0.0470", " ".join(m["text"] for m in out["messages"]))  # rates stay readable
        out = tools.run(tools.Ctx(self.owner), "search_correspondence", {"account_id": self.kestrel.pk})[0]
        self.assertTrue(all(m["company"] == "Kestrel Messaging" for m in out["messages"]))
        member = make_login("helper", self.tenant, role=Profile.ROLE_MEMBER)
        res, err = tools.run(tools.Ctx(member), "search_correspondence", {})
        self.assertTrue(err)
        staff = tools.run(tools.Ctx(member), "list_staff", {})[0]["staff"]
        leah = next(s for s in staff if s["name"] == "Leah Moretti")
        self.assertIn("Kestrel Messaging", leah["accounts_managed"])

    def test_other_portal_sees_nothing(self):
        self.fill()
        other = make_portal("Other portal")
        with tenancy.use_tenant(other):
            boss = make_login("otherboss", other)
            out = tools.run(tools.Ctx(boss), "search_correspondence", {})[0]
            self.assertEqual(out["found"], 0)
            self.assertEqual(tools.run(tools.Ctx(boss), "list_staff", {})[0]["staff"], [])

    def test_mask_hides_long_numbers_keeps_rates(self):
        self.assertEqual(_mask("rate 0.0420, call 447700900461"), "rate 0.0420, call ############")
