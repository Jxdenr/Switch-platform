"""Email: one sender for everything, provider picked in settings, failures recorded and shown."""
from unittest import mock

from django.contrib.auth.models import User
from django.core import mail
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from core import totp
from emails import sender
from emails.models import EmailLog
from tests.base import make_portal

OFF = override_settings(EMAIL_BACKEND=sender.CONSOLE)


class Sender(TestCase):
    def test_sent_is_logged(self):
        r = sender.send(EmailLog.TEST, "Hi", ["a@example.com"], "body", from_name="Alpha Ltd")
        self.assertTrue(r.ok)
        self.assertEqual(mail.outbox[0].from_email.split(" <")[0], "Alpha Ltd")
        self.assertEqual(EmailLog.objects.get().status, EmailLog.SENT)

    def test_failure_is_returned_and_logged_never_raised(self):
        with mock.patch("django.core.mail.EmailMultiAlternatives.send", side_effect=OSError("refused")):
            r = sender.send(EmailLog.INVITE, "Hi", ["a@example.com"], "body")
        self.assertFalse(r.ok)
        self.assertIn("refused", r.error)
        row = EmailLog.objects.get()
        self.assertEqual((row.status, row.kind), (EmailLog.FAILED, EmailLog.INVITE))

    @OFF
    def test_off_is_not_reported_as_sent(self):
        r = sender.send(EmailLog.TEST, "Hi", ["a@example.com"], "body")
        self.assertFalse(r.ok)
        self.assertEqual(EmailLog.objects.get().status, EmailLog.OFF)

    def test_no_recipient(self):
        self.assertFalse(sender.send(EmailLog.TEST, "Hi", [], "body").ok)

    @override_settings(DEFAULT_FROM_EMAIL="me@gmail.com")
    def test_warns_about_free_mail_from_address(self):
        self.assertTrue(any("gmail.com" in w for w in sender.status()["warnings"]))


class ProviderSettings(TestCase):
    """EMAIL_PROVIDER + EMAIL_API_KEY fill in the server details, so switching is config only."""

    def load(self, **env):
        import importlib
        import os

        import switch.settings as s
        keys = ["EMAIL_PROVIDER", "EMAIL_API_KEY", "EMAIL_HOST", "EMAIL_PORT", "EMAIL_HOST_USER",
                "EMAIL_HOST_PASSWORD", "EMAIL_USE_SSL", "EMAIL_USE_TLS", "EMAIL_REDIRECT_TO",
                "APP_ENV", "DEBUG", "SECRET_KEY", "INGEST_TOKEN"]
        # The live copy unless a test says otherwise: test copies never send to real recipients.
        live = {"APP_ENV": "production", "DEBUG": "0", "SECRET_KEY": "x" * 50, "INGEST_TOKEN": "t" * 30}
        with mock.patch.dict(os.environ, {k: "" for k in keys}):
            for k in keys:
                os.environ.pop(k)
            os.environ.update({**live, **env})
            return importlib.reload(s)

    def tearDown(self):
        import importlib

        import switch.settings as s
        importlib.reload(s)

    def test_postmark(self):
        s = self.load(EMAIL_PROVIDER="postmark", EMAIL_API_KEY="tok")
        self.assertEqual((s.EMAIL_HOST, s.EMAIL_PORT, s.EMAIL_HOST_USER, s.EMAIL_HOST_PASSWORD),
                         ("smtp.postmarkapp.com", 587, "tok", "tok"))
        self.assertTrue(s.EMAIL_BACKEND.endswith("smtp.EmailBackend"))

    def test_test_copy_redirects_or_prints_instead_of_sending(self):
        s = self.load(EMAIL_PROVIDER="postmark", EMAIL_API_KEY="tok", APP_ENV="staging")
        self.assertTrue(s.EMAIL_BACKEND.endswith("console.EmailBackend"))
        s = self.load(EMAIL_PROVIDER="postmark", EMAIL_API_KEY="tok", APP_ENV="staging",
                      EMAIL_REDIRECT_TO="inbox@example.test")
        self.assertEqual(s.EMAIL_BACKEND, "core.mail.RedirectEmailBackend")

    def test_resend(self):
        s = self.load(EMAIL_PROVIDER="Resend", EMAIL_API_KEY="re_x")
        self.assertEqual((s.EMAIL_HOST, s.EMAIL_HOST_USER, s.EMAIL_HOST_PASSWORD), ("smtp.resend.com", "resend", "re_x"))

    def test_old_env_with_only_host_still_works(self):
        s = self.load(EMAIL_HOST="mail.example.com", EMAIL_HOST_USER="u", EMAIL_HOST_PASSWORD="p")
        self.assertEqual((s.EMAIL_PROVIDER, s.EMAIL_HOST), ("smtp", "mail.example.com"))
        self.assertTrue(s.EMAIL_BACKEND.endswith("smtp.EmailBackend"))

    def test_nothing_set_is_off(self):
        s = self.load()
        self.assertEqual(s.EMAIL_PROVIDER, "off")
        self.assertEqual(s.EMAIL_BACKEND, sender.CONSOLE)

    def test_ssl_turns_tls_off(self):
        s = self.load(EMAIL_PROVIDER="resend", EMAIL_API_KEY="k", EMAIL_PORT="465", EMAIL_USE_SSL="1")
        self.assertEqual((s.EMAIL_PORT, s.EMAIL_USE_SSL, s.EMAIL_USE_TLS), (465, True, False))


class AdminPage(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("platform", "p@example.com", "a-long-platform-pass")
        p = self.admin.profile
        p.totp_secret, p.totp_enabled = totp.new_secret(), True
        p.save()
        self.client.force_login(self.admin)

    def test_send_test_email(self):
        r = self.client.post("/platform/email/", {"to": "check@example.com"}, follow=True)
        self.assertContains(r, "Test email sent to check@example.com")
        self.assertEqual(mail.outbox[-1].to, ["check@example.com"])
        self.assertContains(r, "Test email")  # in the recent list

    def test_failure_shows_on_page_and_overview(self):
        EmailLog.objects.create(kind=EmailLog.INVOICE, status=EmailLog.FAILED, to="x@example.com",
                                subject="Invoice", error="SMTPAuthenticationError: bad key")
        self.assertContains(self.client.get("/platform/email/"), "bad key")
        self.assertContains(self.client.get("/platform/"), "1 email failed to send in 24 hours")

    @OFF
    def test_off_says_so(self):
        self.assertContains(self.client.get("/platform/"), "Email is off")
        r = self.client.post("/platform/email/", {"to": "check@example.com"}, follow=True)
        self.assertContains(r, "Not sent: Email isn&#x27;t set up")

    def test_portal_logins_cant_open_it(self):
        from tests.base import make_login
        self.client.force_login(make_login("owner", make_portal()))
        self.assertIn(self.client.get("/platform/email/").status_code, (302, 403))


class Command(TestCase):
    def test_send_test_email(self):
        call_command("send_test_email", "c@example.com", stdout=open("/dev/null", "w"))
        self.assertEqual(mail.outbox[-1].to, ["c@example.com"])

    @OFF
    def test_off_fails_loudly(self):
        with self.assertRaises(CommandError):
            call_command("send_test_email", "c@example.com", stdout=open("/dev/null", "w"))


class PasswordResetGoesThroughSender(TestCase):
    def test_reset_is_logged(self):
        t = make_portal()
        from tests.base import make_login
        make_login("someone", t)
        self.client.post("/password/forgot/", {"email": "someone@example.com"})
        self.assertEqual(EmailLog.objects.get().kind, EmailLog.RESET)
        self.assertIn("/password/set/", mail.outbox[-1].body)


class AlertsGoThroughSender(TestCase):
    def test_alert_email_is_logged_with_alert_address(self):
        from monitor import notify
        cfg = mock.Mock(send_recovered=True, enabled=True, webhook_url="", telegram_bot_token="", telegram_chat_id="",
                        addresses=lambda: ["ops@example.com"])
        ev = mock.Mock(kind="down", tenant_id=None, tenant=None, label="Core bind", detail="closed",
                       get_kind_display=lambda: "Down")
        with override_settings(ALERT_FROM_EMAIL="Alerts <alerts@example.net>"):
            sent, errors = notify.deliver(cfg, [ev])
        self.assertEqual((sent, errors), (["ops@example.com"], []))
        self.assertEqual(mail.outbox[-1].from_email, "Alerts <alerts@example.net>")
        self.assertEqual(EmailLog.objects.get().kind, EmailLog.ALERT)
