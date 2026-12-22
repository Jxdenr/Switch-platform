"""A client login on an Outbound SMS customer sees every SMS it sent, its replies, balance, keys and
invoices, and nothing of other accounts or of vendors. Plus the Terms step on first sign-in."""
from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from core.models import Profile
from core.terms import VERSION, needs_terms
from crm.models import Account
from wholesale.models import ApiKey, OutboundMessage as M

from .base import PortalMixin, make_login
from .test_wholesale import world


def msg(customer, **kw):
    kw.setdefault("destination", "447700900123")
    return M.objects.create(customer=customer, created_at=timezone.now(), source="MyBank", body="hi", **kw)


class SenderViewTests(PortalMixin, TestCase):
    def setUp(self):
        world(self)
        self.key = ApiKey.objects.create(account=self.cust_acc, title="live")
        self.other = Account.objects.create(title="Someone Else")
        msg(self.cust_acc, status=M.DELIVERED, stat="DELIVRD", err="000", vendor=self.v1, buy_rate="0.01")
        msg(self.cust_acc, status=M.UNDELIVERED, stat="UNDELIV",
            err="001", vendor=self.v1)
        msg(self.other, destination="447700900999")
        make_login("sender", self.tenant, role=Profile.ROLE_CLIENT, account=self.cust_acc)
        self.client.login(username="sender", password="pass-12345678")

    def test_sees_own_sent_sms_with_codes_and_no_vendor(self):
        r = self.client.get("/my/sent/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context["page"].paginator.count, 2)
        self.assertContains(r, "DELIVRD")
        self.assertNotContains(r, "447700900999")
        self.assertNotContains(r, "Cheap Vendor")
        self.assertContains(r, 'class="thf"')
        r = self.client.get("/my/sent/?status=undelivered")
        self.assertEqual(r.context["page"].paginator.count, 1)
        self.assertEqual([a["label"] for a in r.context["hb"]["active"]], ["Status"])
        csv = self.client.get("/my/sent/?export=csv").content.decode()
        self.assertIn("UNDELIV", csv)
        self.assertNotIn("Cheap Vendor", csv)

    def test_setup_shows_key_balance_and_send_example(self):
        r = self.client.get("/my/setup/")
        self.assertContains(r, self.key.key)
        self.assertContains(r, "/api/wholesale/send/")
        self.assertContains(r, "Balance")

    def test_nav_and_dashboard_for_a_send_only_account(self):
        r = self.client.get("/")
        self.assertRedirects(r, "/my/setup/", fetch_redirect_response=False)
        r = self.client.get("/my/sent/")
        self.assertContains(r, 'href="/my/replies/"')
        self.assertNotContains(r, 'href="/sms/ticker/"')  # inbound pages hidden: nothing would ever show

    def test_team_and_inbound_clients_cannot_open_sender_pages(self):
        inbound = Account.objects.create(title="Inbound Only", is_client=True)
        make_login("inb", self.tenant, role=Profile.ROLE_CLIENT, account=inbound)
        self.client.login(username="inb", password="pass-12345678")
        self.assertEqual(self.client.get("/my/sent/").status_code, 403)
        make_login("own", self.tenant)
        self.client.login(username="own", password="pass-12345678")
        self.assertEqual(self.client.get("/my/setup/").status_code, 403)

    def test_logins_form_offers_outbound_customers(self):
        make_login("own2", self.tenant)
        self.client.login(username="own2", password="pass-12345678")
        self.assertContains(self.client.get("/team/new/"), "Buyer Ltd")


class TermsTests(PortalMixin, TestCase):
    def test_first_sign_in_asks_once_and_records_it(self):
        u = make_login("new", self.tenant, terms_version="")
        self.client.login(username="new", password="pass-12345678")
        self.assertRedirects(self.client.get("/sms/records/"), "/terms/?next=/sms/records/",
                             fetch_redirect_response=False)
        r = self.client.post("/terms/", {"next": "/sms/records/"})
        self.assertContains(r, "Tick the box")
        r = self.client.post("/terms/", {"agree": "1", "next": "/sms/records/"})
        self.assertRedirects(r, "/sms/records/", fetch_redirect_response=False)
        u.profile.refresh_from_db()
        self.assertEqual(u.profile.terms_version, VERSION)
        self.assertIsNotNone(u.profile.terms_accepted_at)
        self.assertEqual(self.client.get("/sms/records/").status_code, 200)

    def test_terms_page_is_public_and_api_is_not_blocked(self):
        self.assertContains(self.client.get("/terms/"), "You may not send")
        make_login("api", self.tenant, terms_version="")
        self.client.login(username="api", password="pass-12345678")
        r = self.client.post("/api/wholesale/send/", {"to": "1"})
        self.assertNotEqual(r.status_code, 302)

    def test_offsite_next_is_ignored(self):
        make_login("n2", self.tenant, terms_version="")
        self.client.login(username="n2", password="pass-12345678")
        r = self.client.post("/terms/", {"agree": "1", "next": "https://evil.example/"})
        self.assertRedirects(r, "/", fetch_redirect_response=False)

    def test_platform_admin_is_not_asked(self):
        User.objects.create_superuser("boss", "b@example.com", "pass-12345678")
        self.assertFalse(needs_terms(User.objects.get(username="boss")))
