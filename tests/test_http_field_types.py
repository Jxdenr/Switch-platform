"""#414: reject invalid send fields before creating or charging for a message."""
import json
from decimal import Decimal

from django.test import TestCase

from tests.base import PortalMixin
from tests.test_wholesale import world
from wholesale.models import ApiKey, OutboundMessage


class HttpFieldTypes(PortalMixin, TestCase):
    def setUp(self):
        super().setUp()
        world(self, balance="100")
        self.key = ApiKey.objects.create(account=self.cust_acc, title="Synthetic", tps=100)

    def post(self, data, **kw):
        return self.client.post("/api/wholesale/send/", data, HTTP_X_API_KEY=self.key.key, **kw)

    def balance(self):
        self.cust.refresh_from_db()
        return self.cust.balance

    def send_json(self, data):
        return self.post(json.dumps(data), content_type="application/json")

    def assert_refused(self, response, error):
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], error)
        self.assertFalse(OutboundMessage.objects.exists())
        self.assertEqual(self.balance(), Decimal("100"))

    def test_invalid_json_fields(self):
        for field in ("to", "from", "text", "message"):
            address = field in ("to", "from")
            invalid = [None, True, False, 1.5, {"a": 1}]
            if not address:
                invalid.append(5)
            for value in invalid:
                with self.subTest(field=field, value=value):
                    data = {"to": "447700900123", "from": "Example", "text": "hi"}
                    if field == "message":
                        del data["text"]
                    data[field] = value
                    reason = "text or a number" if address else "text"
                    self.assert_refused(self.send_json(data), f"`{field}` must be {reason}")

    def test_json_lists_keep_the_one_recipient_error(self):
        for field in ("to", "from", "text", "message"):
            for values in ([], ["447700900123", "447700900124"]):
                with self.subTest(field=field, count=len(values)):
                    data = {"to": "447700900123", "from": "Example", "text": "hi"}
                    data[field] = values
                    self.assert_refused(
                        self.send_json(data),
                        f"Send one recipient per request: `{field}` was given {len(values)} times",
                    )

    def test_integer_addresses_and_message_alias(self):
        response = self.send_json({"to": 447700900123, "from": 12345, "message": "hi"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(OutboundMessage.objects.get().source, "12345")

    def test_sender_limit_on_both_encodings(self):
        for length in (21, 22):
            data = {"to": "447700900123", "from": "A" * length, "text": "hi"}
            for send in (self.post, self.send_json):
                with self.subTest(length=length, encoding=send.__name__):
                    self.assert_refused(send(data), "`from` is too long: at most 20 characters")

    def test_maximum_smpp_sender_is_accepted_intact(self):
        data = {"to": "447700900123", "from": "A" * 20, "text": "hi"}
        self.assertEqual(self.send_json(data).status_code, 200)
        self.assertEqual(OutboundMessage.objects.get().source, data["from"])
