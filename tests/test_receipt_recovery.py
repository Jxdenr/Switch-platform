from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from crm.models import Account, SmppUser
from sms import receipts
from sms.models import Message
from tests.base import PortalMixin


class ReceiptRecoveryTests(PortalMixin, TestCase):
    def setUp(self):
        super().setUp()
        supplier = Account.objects.create(title="Synthetic Supplier", is_supplier=True, send_receipts=True)
        self.user = SmppUser.objects.create(account=supplier, title="rx", username="testrx", password="test")
        self.now = timezone.now()
        self.msg = Message.objects.create(supplier=supplier, smpp_user=self.user, registered_delivery=True,
                                          supplier_code="smpp:0x00", received_at=self.now, source="Example",
                                          destination="447700900001", body="Test", status=Message.FORWARDED)

    def poll(self, seconds):
        with patch("sms.receipts.timezone.now", return_value=self.now + timedelta(seconds=seconds)):
            return [pk for pk, body in receipts.claim(self.user.pk)]

    def test_worker_dies_without_result(self):
        self.assertEqual(self.poll(0), [self.msg.pk])
        self.assertEqual(self.poll(59), [])
        self.assertEqual(self.poll(61), [self.msg.pk])
        self.assertEqual(self.poll(61), [])
        receipts.result(self.msg.pk, True)
        self.assertEqual(self.poll(125), [])
        self.msg.refresh_from_db()
        self.assertEqual((self.msg.receipt_state, self.msg.receipt_attempts), ("sent", 2))

    def test_abandoned_final_attempt_is_terminal(self):
        for attempt in range(receipts.MAX_ATTEMPTS):
            self.assertEqual(self.poll(61 * attempt), [self.msg.pk])
        self.assertEqual(self.poll(61 * receipts.MAX_ATTEMPTS), [])
        self.msg.refresh_from_db()
        self.assertEqual(self.msg.receipt_state, "failed")

    def test_legacy_claim_without_timestamp_is_recoverable(self):
        Message.objects.filter(pk=self.msg.pk).update(receipt_state="sending", receipt_attempts=1)
        self.assertEqual(self.poll(0), [self.msg.pk])
        self.assertEqual(self.poll(1), [])
