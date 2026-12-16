"""Account manager is optional: hidden for one-person portals, folded away for teams."""
from django.core.management import call_command
from django.test import TestCase

from tests.base import PortalMixin, make_login
from crm.models import Account


class AccountManagerTests(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.owner = make_login("owner", self.tenant)
        self.client.force_login(self.owner)

    def test_solo_portal_hides_field_and_saves_without_it(self):
        r = self.client.get("/accounts/new/?kind=supplier")
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "Account manager")
        r = self.client.post("/accounts/new/?kind=supplier", {"title": "Solo Sup", "is_supplier": "on",
                                                              "process_insights": "on", "active": "on"})
        self.assertEqual(r.status_code, 302)
        acc = Account.objects.get(title="Solo Sup")
        self.assertIsNone(acc.account_manager)
        for tab in ("connections", "statement", "details"):
            self.assertEqual(self.client.get(f"/accounts/{acc.pk}/?tab={tab}").status_code, 200)

    def test_solo_portal_keeps_existing_manager_on_save(self):
        acc = Account.objects.create(title="Old", is_client=True, account_manager=self.owner)
        r = self.client.post(f"/accounts/{acc.pk}/edit/", {"title": "Old", "is_client": "on", "active": "on"})
        self.assertEqual(r.status_code, 302)
        acc.refresh_from_db()
        self.assertEqual(acc.account_manager, self.owner)
        self.assertNotContains(self.client.get(f"/accounts/{acc.pk}/"), "<dt>Managed by</dt>")

    def test_team_portal_shows_optional_folded_field(self):
        mate = make_login("mate", self.tenant, role="member")
        r = self.client.get("/accounts/new/?kind=client")
        self.assertContains(r, "Account manager")
        self.assertContains(r, '<details class="fold advanced">')  # folded when empty
        self.assertContains(r, ">None<")
        r = self.client.post("/accounts/new/?kind=client", {"title": "No mgr", "is_client": "on", "active": "on",
                                                            "account_manager": ""})
        self.assertEqual(r.status_code, 302)
        self.assertIsNone(Account.objects.get(title="No mgr").account_manager)
        acc = Account.objects.create(title="With mgr", is_client=True, account_manager=mate)
        r = self.client.get(f"/accounts/{acc.pk}/edit/")
        self.assertContains(r, '<details class="fold advanced" open>')
        self.assertContains(self.client.get(f"/accounts/{acc.pk}/"), "<dt>Managed by</dt><dd>mate</dd>", html=False)

    def test_every_field_explained_and_unused_field_gone(self):
        r = self.client.get("/accounts/new/?kind=supplier")
        self.assertNotContains(r, "Process insights")
        for f in ("title", "is_supplier", "is_client", "currency", "payment_terms", "billing_email",
                  "auto_statements", "tags", "active", "notes"):
            self.assertTrue(r.context["form"].fields[f].help_text, f)
