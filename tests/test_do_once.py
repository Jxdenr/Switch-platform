"""Money and change actions run once on a double click, a re-post or a second tab (issue #288)."""
import re
import threading
from decimal import Decimal
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from crm.models import Account, HttpEndpoint
from imports import engine
from imports.models import ImportBatch
from sms.models import Message
from tests.base import PortalMixin, make_login
from tests.test_imports import MESSY, xlsx
from wholesale.models import Customer, LedgerEntry


class TopUpOnce(PortalMixin, TestCase):
    def setUp(self):
        self.client.force_login(make_login("boss", self.tenant))
        self.acc = Account.objects.create(title="Buyer")
        self.url = f"/wholesale/accounts/{self.acc.pk}/"
        self.client.post(self.url, {"action": "enable_customer"})

    def token(self):
        page = self.client.get(self.url).content.decode()
        return re.search(r'name="once" value="([0-9a-f-]{36})"', page).group(1)

    def test_same_form_posted_twice_adds_once(self):
        once = self.token()
        for _ in range(2):
            self.client.post(self.url, {"action": "topup", "amount": "25", "note": "Wire", "once": once})
        self.assertEqual(Customer.objects.get(account=self.acc).balance, Decimal("25"))
        self.assertEqual(LedgerEntry.objects.count(), 1)

    def test_each_new_form_is_its_own_top_up(self):
        for _ in range(2):
            self.client.post(self.url, {"action": "topup", "amount": "10", "once": self.token()})
        self.assertEqual(Customer.objects.get(account=self.acc).balance, Decimal("20"))

    def test_form_without_token_still_works(self):
        self.client.post(self.url, {"action": "topup", "amount": "5"})
        self.client.post(self.url, {"action": "topup", "amount": "5"})
        self.assertEqual(Customer.objects.get(account=self.acc).balance, Decimal("10"))


class ResendOnce(PortalMixin, TestCase):
    def setUp(self):
        self.client.force_login(make_login("boss", self.tenant))
        cli = Account.objects.create(title="Client", is_client=True)
        sup = Account.objects.create(title="Supplier", is_supplier=True)
        ep = HttpEndpoint.objects.create(account=cli, title="hook", url="https://client.example.com/sms")
        self.m = Message.objects.create(received_at=timezone.now(), supplier=sup, client=cli, http_endpoint=ep,
                                        source="447700900001", destination="447700900002", body="hi",
                                        status=Message.FAILED)

    def test_second_click_while_first_ran_does_not_send_again(self):
        with patch("sms.views.routing.forward", return_value=False) as fwd:
            self.client.post(f"/sms/{self.m.pk}/resend/")
            self.client.post(f"/sms/{self.m.pk}/resend/")
        self.assertEqual(fwd.call_count, 1)

    def test_failed_again_later_can_be_resent(self):
        Message.objects.filter(pk=self.m.pk).update(last_attempt_at=timezone.now() - timezone.timedelta(minutes=5))
        with patch("sms.views.routing.forward", return_value=False) as fwd:
            self.client.post(f"/sms/{self.m.pk}/resend/")
        self.assertEqual(fwd.call_count, 1)

    def test_forwarded_sms_is_not_resent(self):
        Message.objects.filter(pk=self.m.pk).update(status=Message.FORWARDED)
        with patch("sms.views.routing.forward", return_value=True) as fwd:
            self.client.post(f"/sms/{self.m.pk}/resend/")
        self.assertEqual(fwd.call_count, 0)


class ImportOnce(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.client.force_login(make_login("owner", self.tenant))

    def upload(self):
        self.client.post("/import/", {"file": SimpleUploadedFile("x.xlsx", xlsx(MESSY)), "existing": "skip",
                                      "connections": "off"})
        return ImportBatch.objects.latest("pk")

    def test_second_import_click_imports_nothing_more(self):
        batch = self.upload()
        with patch("imports.views.engine.import_now", wraps=engine.import_now) as run:
            self.client.post(f"/import/{batch.pk}/", {"action": "import"})
            self.client.post(f"/import/{batch.pk}/", {"action": "import"})
        self.assertEqual(run.call_count, 1)

    def test_other_tab_finishing_first_is_seen_under_the_lock(self):
        batch = self.upload()

        def other_tab_finished(b, post):
            # The other click imported while this request was past its first check.
            ImportBatch.objects.filter(pk=b.pk).update(status=ImportBatch.IMPORTED)

        with patch("imports.views._apply_post", side_effect=other_tab_finished), \
                patch("imports.views.engine.import_now") as run:
            self.client.post(f"/import/{batch.pk}/", {"action": "import"})
        run.assert_not_called()


class TopUpReplayChecks(PortalMixin, TestCase):
    def setUp(self):
        self.client.force_login(make_login("boss", self.tenant))
        self.acc = Account.objects.create(title="Buyer")
        self.url = f"/wholesale/accounts/{self.acc.pk}/"
        self.client.post(self.url, {"action": "enable_customer"})

    def test_same_token_different_amount_is_refused_not_reported_as_added(self):
        once = "11111111-1111-1111-1111-111111111111"
        self.client.post(self.url, {"action": "topup", "amount": "25", "once": once})
        r = self.client.post(self.url, {"action": "topup", "amount": "99", "once": once}, follow=True)
        self.assertContains(r, "already used for a different change")
        self.assertEqual(Customer.objects.get(account=self.acc).balance, Decimal("25"))

    def test_unrelated_database_error_is_not_hidden(self):
        from django.db import IntegrityError
        with patch("wholesale.views.LedgerEntry.objects.create", side_effect=IntegrityError("other")):
            with self.assertRaises(IntegrityError):
                self.client.post(self.url, {"action": "topup", "amount": "5",
                                            "once": "22222222-2222-2222-2222-222222222222"})
        self.assertEqual(Customer.objects.get(account=self.acc).balance, Decimal("0"))


class ConcurrentOnce(PortalMixin, TransactionTestCase):
    """Two tabs submitting at the same moment, each on its own PostgreSQL connection."""

    def race(self, url, data, n=2):
        from django.db import connection
        from django.test import Client
        gate, errors, statuses = threading.Barrier(n), [], []

        def go():
            try:
                c = Client()
                c.force_login(self.user)
                gate.wait(timeout=10)
                statuses.append(c.post(url, data).status_code)
            except Exception as e:  # surfaced by the assertion below
                errors.append(e)
            finally:
                connection.close()

        threads = [threading.Thread(target=go) for _ in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        self.assertFalse(any(t.is_alive() for t in threads), "a request was still running")
        self.assertEqual(errors, [])
        # Both requests reached the view and finished normally (a redirect back), not a silent 403/404.
        self.assertEqual(statuses, [302] * n)

    def test_two_tabs_same_top_up_add_once(self):
        self.user = make_login("boss", self.tenant)
        acc = Account.objects.create(title="Buyer")
        Customer.objects.create(account=acc)
        self.race(f"/wholesale/accounts/{acc.pk}/", {"action": "topup", "amount": "25",
                                                     "once": "33333333-3333-3333-3333-333333333333"})
        self.assertEqual(Customer.objects.get(account=acc).balance, Decimal("25"))
        self.assertEqual(LedgerEntry.objects.count(), 1)

    def test_two_tabs_confirm_the_same_ai_change_once(self):
        from datetime import timedelta

        from assistant.models import ChangeRequest
        from core.models import ActivityLog
        from crm.models import SmppUser
        self.tenant.assistant_enabled = True
        self.tenant.save()
        self.user = make_login("owner", self.tenant)
        sup = Account.objects.create(title="Acme Supplier", is_supplier=True)
        bind = SmppUser.objects.create(account=sup, title="Acme main", username="acme01", password="pw", enabled=False)
        c = ChangeRequest.objects.create(requested_by=self.user, kind="set_bind_enabled",
                                         params={"bind_type": "smpp_user", "id": bind.pk, "after": {"enabled": True}},
                                         before={"enabled": False}, summary="x",
                                         expires_at=timezone.now() + timedelta(minutes=10))
        self.race(f"/help/changes/{c.pk}/", {"action": "approve"})
        c.refresh_from_db()
        self.assertEqual(c.status, ChangeRequest.APPLIED)
        self.assertEqual(ActivityLog.objects.filter(action="assistant.set_bind_enabled").count(), 1)


class ExternalSendsOnce(PortalMixin, TestCase):
    """Actions that send something outside run once on a double click or a second tab (#325)."""

    def setUp(self):
        from datetime import timedelta
        from crm import statements as st
        from sms.routing import receive
        from tests.test_statements_binds import setup_world
        setup_world(self)
        self.client.force_login(make_login("boss", self.tenant))
        first, last = st.month_bounds(None)
        when = timezone.make_aware(timezone.datetime.combine(first + timedelta(days=3), timezone.datetime.min.time()))
        receive(source="Bank", destination="447700900100", body="x", received_at=when)
        self.send = {"kind": "invoice", "period": st.period_key(first, last)}

    def invoice_emails(self):
        from django.core import mail
        return [m for m in mail.outbox if "INV" in m.subject]

    def test_email_now_twice_sends_one_email(self):
        url = f"/accounts/{self.sup.pk}/documents/send/"
        self.client.post(url, {**self.send, "resend": "1"})
        self.client.post(url, {**self.send, "resend": "1"})
        self.assertEqual(len(self.invoice_emails()), 1)

    def test_resend_later_still_sends_again(self):
        from datetime import timedelta
        from crm.models import Document
        url = f"/accounts/{self.sup.pk}/documents/send/"
        self.client.post(url, self.send)
        Document.objects.update(sent_at=timezone.now() - timedelta(minutes=5))
        self.client.post(url, {**self.send, "resend": "1"})
        self.assertEqual(len(self.invoice_emails()), 2)

    def test_test_sms_double_click_sends_once(self):
        from unittest import mock
        from routetests.models import RouteTest
        ep = HttpEndpoint.objects.create(account=self.cli, title="hook", url="https://example.com/h")
        url = f"/tests/new/http-endpoint/{ep.pk}/"
        form = {"destination": "447378195842", "source": "Bank", "text": "Hi"}
        with mock.patch("core.environment.outbound_allowed", return_value=True), \
                mock.patch("routetests.service.requests.post", return_value=mock.Mock(status_code=200, text="ok")) as post:
            r1 = self.client.post(url, form)
            r2 = self.client.post(url, form)
        self.assertEqual(post.call_count, 1)
        self.assertEqual(RouteTest.objects.count(), 1)
        self.assertEqual((r1.status_code, r2.status_code), (302, 302))
        self.assertEqual(r1["Location"], r2["Location"])

    def test_same_test_to_a_changed_address_is_sent(self):
        from unittest import mock
        from routetests import service
        ep = HttpEndpoint.objects.create(account=self.cli, title="hook", url="https://example.com/h")
        with mock.patch("core.environment.outbound_allowed", return_value=True), \
                mock.patch("routetests.service.requests.post", return_value=mock.Mock(status_code=200, text="ok")) as post:
            first = service.start(None, "http-endpoint", ep, "447378195842", "Bank", "Hi")
            ep.url = "https://example.com/other"   # not saved, as route_test_call --target does
            second = service.start(None, "http-endpoint", ep, "447378195842", "Bank", "Hi")
        self.assertEqual(post.call_count, 2)
        self.assertNotEqual(first.pk, second.pk)
        self.assertFalse(second.duplicate)


class TestCallOnce(PortalMixin, TestCase):
    """Test calls: one form = one call, however late the replay; a changed hold time is a new call (#325)."""

    def setUp(self):
        import tempfile, shutil
        from crm.models import TerminationIp
        self.client.force_login(make_login("boss", self.tenant))
        cli = Account.objects.create(title="Client", is_client=True)
        self.tip = TerminationIp.objects.create(account=cli, title="SBC", ip="203.0.113.20:5080")
        self.url = f"/tests/new/termination-ip/{self.tip.pk}/"
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def form(self, **extra):
        page = self.client.get(self.url).content.decode()
        once = re.search(r'name="once" value="([0-9a-f-]{36})"', page).group(1)
        return {"destination": "447378195842", "source": "447700900123", "hold_seconds": "10", "once": once, **extra}

    def jobs(self):
        from pathlib import Path
        return len(list(Path(self.dir, "jobs").glob("*.job")))

    def test_delayed_replay_of_the_same_form_places_no_second_call(self):
        from datetime import timedelta
        from routetests.models import RouteTest
        with self.settings(APP_ENV="production", CALLTEST_DIR=self.dir):
            form = self.form()
            self.client.post(self.url, form)
            RouteTest.objects.update(created_at=timezone.now() - timedelta(hours=1))
            r = self.client.post(self.url, form)
        self.assertEqual(RouteTest.objects.count(), 1)
        self.assertEqual(self.jobs(), 1)
        self.assertEqual(r.status_code, 302)

    def test_new_form_with_a_different_hold_time_is_its_own_call(self):
        from routetests.models import RouteTest
        with self.settings(APP_ENV="production", CALLTEST_DIR=self.dir):
            self.client.post(self.url, self.form(hold_seconds="10"))
            self.client.post(self.url, self.form(hold_seconds="30"))
        self.assertEqual(sorted(RouteTest.objects.values_list("hold_seconds", flat=True)), [10, 30])
        self.assertEqual(self.jobs(), 2)

    def test_without_a_token_a_different_hold_time_is_not_a_duplicate(self):
        from routetests import service
        with self.settings(APP_ENV="production", CALLTEST_DIR=self.dir):
            a = service.start(None, "termination-ip", self.tip, "447378195842", "447700900123", hold_seconds=10)
            b = service.start(None, "termination-ip", self.tip, "447378195842", "447700900123", hold_seconds=30)
        self.assertNotEqual(a.pk, b.pk)
        self.assertFalse(b.duplicate)
