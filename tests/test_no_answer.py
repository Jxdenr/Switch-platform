"""When a vendor never answers a submit_sm: the customer chooses between trying more vendors (may duplicate)
and an honest UNKNOWN receipt (no resend)."""
from decimal import Decimal

from django.test import TestCase

from tests.base import PortalMixin, make_login
from tests.test_wholesale import fields, world
from wholesale import engine
from wholesale.models import Customer, OutboundMessage as M


class NoAnswerTests(PortalMixin, TestCase):
    def setUp(self):
        world(self)
        self.m = engine.accept(self.cust_acc, fields()).message

    def silent(self, vendor, bind, code="net:noresp"):
        engine.vendor_silent(self.m.pk, vendor.pk, bind.pk, "No answer from vendor (TimeoutError)", code,
                             Decimal("0.01"))
        self.m.refresh_from_db()

    def test_default_is_no_resend_and_an_unknown_receipt(self):
        self.assertEqual(self.cust.no_answer_retries, 0)
        self.silent(self.v1, self.b1)
        m = self.m
        self.assertEqual((m.status, m.stat, m.no_receipt, m.vendor, m.vendor_code),
                         (M.UNKNOWN, "UNKNOWN", True, self.v1, "net:noresp"))
        self.assertEqual(m.dlr_state, M.DLR_PENDING)  # the customer is told
        self.assertIsNone(m.next_attempt_at)
        self.assertIn("didn't answer", m.reason)

    def test_one_more_vendor_then_stop(self):
        Customer.objects.filter(pk=self.cust.pk).update(no_answer_retries=1)
        self.silent(self.v1, self.b1)
        self.assertEqual(self.m.status, M.QUEUED)  # will go to the next vendor
        self.assertEqual(engine.tried_vendors(self.m), [self.v1.pk])
        self.silent(self.v2, self.b2, code="net:disconnect")
        self.assertEqual((self.m.status, self.m.vendor), (M.UNKNOWN, self.v2))

    def test_refusals_still_fail_over_whatever_the_setting(self):
        engine.vendor_failed(self.m.pk, self.v1.pk, self.b1.pk, "Vendor refused 0x08", code="smpp:0x08")
        self.m.refresh_from_db()
        self.assertEqual(self.m.status, M.QUEUED)

    def test_setting_is_on_the_customer_form(self):
        self.client.force_login(make_login("boss", self.tenant))
        r = self.client.get(f"/wholesale/accounts/{self.cust_acc.pk}/")
        self.assertContains(r, "If a vendor doesn")
        self.assertContains(r, "Try up to 2 more vendors")
