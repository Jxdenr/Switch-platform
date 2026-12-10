"""Things found walking the portal as each kind of user before onboarding customers (Dec 2026)."""
import json

from django.test import TestCase

from core.models import PaymentTerms, Profile
from crm.models import Account
from wholesale.models import ApiKey, OutboundMessage as M

from .base import PortalMixin, make_login
from .test_wholesale import world


class LimitedLoginTests(PortalMixin, TestCase):
    def setUp(self):
        self.acc = Account.objects.create(title="Supplier One", is_supplier=True)

    def login(self, name, **profile):
        make_login(name, self.tenant, role=Profile.ROLE_MEMBER, **profile)
        self.client.login(username=name, password="pass-12345678")

    def test_finance_only_login_reaches_statements_and_stats(self):
        self.login("fin", sections=["money"], can_edit=False)
        r = self.client.get("/suppliers/")
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "+ New supplier")
        r = self.client.get(f"/accounts/{self.acc.pk}/")  # lands on the statement, not the binds
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Statement")
        self.assertNotContains(r, "?tab=connections")
        self.assertNotContains(r, "Edit account")
        self.assertEqual(self.client.get("/sms/stats/").status_code, 200)
        self.assertEqual(self.client.get("/voice/stats/").status_code, 200)
        r = self.client.get("/")
        for blocked in ("/sms/records/", "/numbers/allocate/", "/numbers/?status=free"):
            self.assertNotContains(r, f'href="{blocked}')

    def test_view_only_numbers_login_gets_no_change_buttons(self):
        self.login("viewer", sections=["numbers"], can_edit=False)
        r = self.client.get("/billing-groups/")
        self.assertNotContains(r, "+ New billing group")
        r = self.client.get("/numbers/")
        self.assertNotContains(r, 'value="delete"')

    def test_blocked_page_explains_instead_of_bare_forbidden(self):
        self.login("noc", sections=["sms"])
        r = self.client.get("/billing-groups/")
        self.assertEqual(r.status_code, 403)
        self.assertContains(r, "isn't part of your login", status_code=403)
        self.assertContains(r, "Logins page", status_code=403)


class PlainWordsTests(PortalMixin, TestCase):
    def test_payment_terms_say_what_they_mean(self):
        t = PaymentTerms.objects.create(title="30/45", interval_2=45)
        self.assertEqual(str(t), "30/45: invoiced monthly, pay within 45 days")

    def test_no_dashes_in_dropdowns(self):
        make_login("own", self.tenant)
        self.client.login(username="own", password="pass-12345678")
        r = self.client.get("/accounts/new/?kind=client")
        self.assertNotContains(r, "---------")


class JsonApiTests(PortalMixin, TestCase):
    def setUp(self):
        world(self)
        self.key = ApiKey.objects.create(account=self.cust_acc, title="live")

    def post(self, body, ctype="application/json"):
        return self.client.post("/api/wholesale/send/", body, content_type=ctype, HTTP_X_API_KEY=self.key.key)

    def test_json_body_is_accepted(self):
        r = self.post(json.dumps({"to": "447700900123", "from": "MyBank", "text": "hi"}))
        self.assertEqual(r.json()["status"], "accepted")
        self.assertEqual(M.objects.count(), 1)

    def test_bad_json_is_a_clear_400(self):
        self.assertEqual(self.post("{not json").status_code, 400)
        self.assertEqual(self.post("[1, 2]").status_code, 400)
