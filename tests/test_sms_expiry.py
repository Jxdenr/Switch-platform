"""SMS for a Client that never takes them (server down, never binds) used to wait for ever: nothing
final in the records and no answer to the Supplier. Now they're given up after
SMS_DELIVERY_TIMEOUT_HOURS and the Supplier gets an EXPIRED receipt."""
from datetime import timedelta

from django.conf import settings
from django.test import TestCase, override_settings
from django.utils import timezone

from crm.models import SmppUser
from sms import receipts
from sms.expiry import expire_waiting
from sms.models import Message
from tests.base import PortalMixin
from tests.test_client_push import world


@override_settings(SMS_DELIVERY_TIMEOUT_HOURS=24)
class WaitingSmsAreGivenUp(PortalMixin, TestCase):
    def setUp(self):
        world(self)
        self.sup.send_receipts = True
        self.sup.save()
        self.login = SmppUser.objects.get(username="supbind")
        now = timezone.now()

        def sms(age, **kw):
            return Message.objects.create(
                received_at=now - age, source="447700900001", destination="447378195842", body="hi",
                client=self.cust, supplier=self.sup, client_bind=self.their_login, smpp_user=self.login,
                registered_delivery=True, supplier_code="smpp:0x00", **{"status": Message.RECEIVED, **kw})
        self.old = sms(timedelta(hours=25))
        self.old_failed = sms(timedelta(hours=30), status=Message.FAILED, forward_attempts=2,
                              last_attempt_at=now - timedelta(hours=20), client_code="net:refused")
        self.young = sms(timedelta(hours=2))
        self.done = sms(timedelta(hours=26), status=Message.FORWARDED)
        self.nobind = sms(timedelta(hours=26), status=Message.FAILED, client_code="net:nobind")

    def test_old_waiting_sms_are_given_up_and_the_supplier_gets_expired(self):
        self.assertEqual(expire_waiting(force=True), 2)
        for m in (self.old, self.old_failed):
            m.refresh_from_db()
            self.assertEqual((m.status, m.client_code, m.forward_attempts),
                             (Message.FAILED, "net:expired", settings.FORWARD_MAX_ATTEMPTS))
            self.assertIn("24 hours", m.last_error)
        for m, status in ((self.young, Message.RECEIVED), (self.done, Message.FORWARDED)):
            m.refresh_from_db()
            self.assertEqual(m.status, status)
        self.nobind.refresh_from_db()
        self.assertEqual(self.nobind.client_code, "net:nobind")  # already final, keeps its own reason
        sent = dict(receipts.claim(self.login.pk))
        self.assertIn(b"stat:EXPIRED", sent[self.old.pk])
        self.assertIn(b"stat:EXPIRED", sent[self.old_failed.pk])
        self.assertIn(b"stat:UNDELIV", sent[self.nobind.pk])
        self.assertNotIn(self.young.pk, sent)

    def test_runs_once_a_minute_and_can_be_switched_off(self):
        expire_waiting(force=True)
        Message.objects.filter(pk=self.young.pk).update(received_at=timezone.now() - timedelta(hours=40))
        self.assertEqual(expire_waiting(), 0)  # swept a moment ago
        with override_settings(SMS_DELIVERY_TIMEOUT_HOURS=0):
            self.assertEqual(expire_waiting(force=True), 0)
        self.assertEqual(expire_waiting(force=True), 1)
