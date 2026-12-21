"""Money and change actions run once on a double click, a re-post or a second tab (issue #288)."""
import re
from decimal import Decimal
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase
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
