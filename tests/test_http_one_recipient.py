"""#392: the HTTP send API takes one recipient per request; a repeated `to` must not quietly send to one."""
import json
from decimal import Decimal

from django.test import TestCase

from tests.base import PortalMixin
from tests.test_wholesale import world
from wholesale.models import ApiKey, OutboundMessage


class OneRecipient(PortalMixin, TestCase):
    def setUp(self):
        super().setUp()
        world(self, balance="100")
        self.key = ApiKey.objects.create(account=self.cust_acc, title="Synthetic", tps=100)

    def post(self, data, **kw):
        return self.client.post("/api/wholesale/send/", data, HTTP_X_API_KEY=self.key.key, **kw)

    def balance(self):
        self.cust.refresh_from_db()
        return self.cust.balance

    def test_repeated_to_in_a_form_is_refused(self):
        r = self.post("to=447700900123&to=447700900124&from=Example&text=hi",
                      content_type="application/x-www-form-urlencoded")
        self.assertEqual(r.status_code, 400)
        self.assertIn("one recipient", r.json()["error"])
        self.assertFalse(OutboundMessage.objects.exists())
        self.assertEqual(self.balance(), Decimal("100"))

    def test_list_of_numbers_in_json_is_refused(self):
        r = self.post(json.dumps({"to": ["447700900123", "447700900124"], "from": "Example", "text": "hi"}),
                      content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertFalse(OutboundMessage.objects.exists())

    def test_one_recipient_still_goes(self):
        r = self.post({"to": "447700900123", "from": "Example", "text": "hi"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(OutboundMessage.objects.count(), 1)
