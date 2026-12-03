"""Local, test and live copies: the TEST/LIVE marks, and the guard that stops a test copy reaching
real carriers, client endpoints or inboxes (core/environment.py)."""
from io import StringIO
from unittest import mock

from django.core import mail
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from core import tenancy
from core.environment import outbound_allowed
from core.mail import RedirectEmailBackend
from crm.models import Account, HttpEndpoint, Smsc
from sms.models import Message
from sms.routing import forward
from tests.base import PortalMixin, make_login
from tests.test_smpp_limits_and_smsc_push import FakeJCli


class OutboundAllowedTests(SimpleTestCase):
    @override_settings(APP_ENV="production", OUTBOUND_ALLOW_HOSTS=[])
    def test_live_copy_connects_anywhere(self):
        self.assertTrue(outbound_allowed("smpp.realcarrier.com"))
        self.assertTrue(outbound_allowed("https://client.co.uk/hook"))

    @override_settings(APP_ENV="staging", OUTBOUND_ALLOW_HOSTS=["httpbin.org", ".sandbox.vendor.net"])
    def test_test_copy_only_reaches_safe_or_listed_hosts(self):
        allowed = ["localhost", "127.0.0.1", "::1", "10.0.0.1", "192.168.1.5", "jasmin", "web:8000",
                   "http://web:8000/ingest/", "https://httpbin.org/post", "smsc.carrier.test",
                   "a.sandbox.vendor.net", "sandbox.vendor.net"]
        refused = ["smpp.realcarrier.com", "https://client.co.uk/hook", "15.235.120.18", "8.8.8.8",
                   "httpbin.org.evil.com", "notsandbox.vendor.net", "", "http://[2607:5300::1]/x"]
        for h in allowed:
            self.assertTrue(outbound_allowed(h), h)
        for h in refused:
            self.assertFalse(outbound_allowed(h), h)


@override_settings(APP_ENV="staging", OUTBOUND_ALLOW_HOSTS=[])
class TestCopyGuardTests(PortalMixin, TestCase):
    def test_sms_to_a_real_client_endpoint_is_not_sent(self):
        acc = Account.objects.create(title="Cust", is_client=True)
        ep = HttpEndpoint.objects.create(account=acc, title="hook", url="https://client.co.uk/hook")
        msg = Message.objects.create(received_at=timezone.now(), source="Bank", destination="447700900100",
                                     body="hi", client=acc, http_endpoint=ep)
        with mock.patch("sms.routing.requests.post") as post:
            self.assertFalse(forward(msg))
        post.assert_not_called()
        msg.refresh_from_db()
        self.assertEqual(msg.status, Message.FAILED)
        self.assertIn("TEST copy: not sent to 'client.co.uk'", msg.last_error)

    @mock.patch("sms.management.commands.sync_jasmin.JCli", FakeJCli)
    def test_real_carrier_smsc_is_never_pushed_to_jasmin(self):
        FakeJCli.connectors, FakeJCli.log = {"smsc999": "BOUND_TRX"}, []
        acc = Account.objects.create(title="Core", is_supplier=True)
        real = Smsc.objects.create(account=acc, title="Real", ip="15.235.1.1", port=2775, username="core",
                                   password="abcdefgh", enabled=True)
        lab = Smsc.objects.create(account=acc, title="Lab", ip="10.0.0.7", port=2775, username="lab",
                                  password="abcdefgh", enabled=True)
        FakeJCli.connectors[real.connector_id] = "BOUND_TRX"  # e.g. copied over from live
        err = StringIO()
        with tenancy.all_tenants():
            call_command("sync_jasmin", stdout=StringIO(), stderr=err)
        pushed = [e[1].get("cid") or e[0].split()[-1] for e in FakeJCli.log if isinstance(e, tuple)]
        self.assertIn(lab.connector_id, pushed)
        self.assertNotIn(real.connector_id, pushed)
        self.assertIn(f"smppccm -0 {real.connector_id}", FakeJCli.log)  # stopped, not bound
        self.assertIn("Skipped", err.getvalue())

    def test_demo_data_and_test_passwords_are_allowed(self):
        call_command("create_portal", "Lab", "lab@example.test", test_password="lab-pass-12345",
                     stdout=StringIO())
        self.assertTrue(self.client.login(username="lab@example.test", password="lab-pass-12345"))


@override_settings(APP_ENV="production")
class LiveCopyRefusalsTests(TestCase):
    def test_fake_demo_data_is_refused_on_live(self):
        for cmd in ("demo_data", "demo_wholesale"):
            with self.assertRaisesMessage(CommandError, "live copy"):
                call_command(cmd, stdout=StringIO())

    def test_test_password_shortcut_is_refused_on_live(self):
        with self.assertRaisesMessage(CommandError, "live copy"):
            call_command("create_portal", "X", "x@example.test", test_password="whatever-123", stdout=StringIO())


@override_settings(EMAIL_REDIRECT_TO="inbox@example.test")
class RedirectEmailTests(SimpleTestCase):
    def test_every_recipient_is_replaced_by_the_test_inbox(self):
        sent = []
        with mock.patch("django.core.mail.backends.smtp.EmailBackend.send_messages",
                        side_effect=lambda msgs: sent.extend(msgs) or len(msgs)):
            backend = RedirectEmailBackend()
            m = mail.EmailMessage("Invoice", "body", "from@example.test", ["client@real.co.uk"],
                                  cc=["boss@real.co.uk"], bcc=["x@real.co.uk"], connection=backend)
            m.send()
        self.assertEqual((sent[0].to, sent[0].cc, sent[0].bcc), (["inbox@example.test"], [], []))
        self.assertIn("client@real.co.uk", sent[0].subject)


class MarksTests(PortalMixin, TestCase):
    def setUp(self):
        self.client.force_login(make_login("owner", self.tenant))

    @override_settings(APP_ENV="staging")
    def test_test_copy_shows_the_stripe_and_test_mark(self):
        r = self.client.get("/")
        self.assertContains(r, 'class="envbanner"')
        self.assertContains(r, ">TEST</span>")
        self.assertContains(r, "<title>[TEST] ")

    @override_settings(APP_ENV="production")
    def test_live_copy_shows_live_mark_and_no_stripe(self):
        r = self.client.get("/")
        self.assertNotContains(r, 'class="envbanner"')
        self.assertContains(r, ">LIVE</span>")

    @override_settings(APP_ENV="staging")
    def test_sign_in_page_shows_the_stripe_too(self):
        self.client.logout()
        self.assertContains(self.client.get("/login/"), 'class="envbanner"')
