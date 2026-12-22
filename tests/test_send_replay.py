"""HTTP replay tests with synthetic accounts, no router or external sends."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier
from unittest.mock import patch

from django.db import connections
from django.test import Client, TransactionTestCase
from django.utils import timezone

from crm.models import Account
from tests.base import PortalMixin
from tests.test_wholesale import world
from wholesale.models import ApiKey, Customer, OutboundMessage, SellRate, SendReplay


class SendReplayTests(PortalMixin, TransactionTestCase):
    def setUp(self):
        world(self)
        self.key = ApiKey.objects.create(account=self.cust_acc, title="Synthetic", tps=1000)

    def send(self, token="retry", key=None, **fields):
        data = {"to": "447700900123", "from": "MyBank", "text": "hello", **fields}
        headers = {"HTTP_X_API_KEY": (key or self.key).key}
        if token is not None:
            headers["HTTP_IDEMPOTENCY_KEY"] = token
        response = Client().post("/api/wholesale/send/", data, **headers)
        return response.status_code, response.content

    def assert_charges(self, count):
        self.cust.refresh_from_db()
        self.assertEqual(self.cust.balance, Decimal("10") - count * Decimal("0.030"))
        self.assertEqual(OutboundMessage.objects.filter(customer=self.cust_acc).count(), count)

    def test_replay_across_keys_and_conflicts(self):
        first = self.send()
        self.assertEqual(first[0], 200)
        second = ApiKey.objects.create(account=self.cust_acc, title="Other key")
        with patch("wholesale.api._throttled", return_value=True):
            self.assertEqual(self.send(None, second, idempotency_key="retry"), first)
        for changed in ({"to": "447700900124"}, {"from": "Other"}, {"text": "different"}):
            status, body = self.send(**changed)
            self.assertEqual(status, 409)
            self.assertEqual(json.loads(body), {
                "status": "error", "error": "Idempotency-Key already used for a different message",
            })
        self.assert_charges(1)

    def test_multipart(self):
        first = self.send(text="x" * 200)
        self.assertEqual(first[0], 200)
        self.assertEqual(self.send(text="x" * 200), first)
        self.assert_charges(2)

    def test_concurrent(self):
        ready = Barrier(2, timeout=15)

        def submit():
            try:
                ready.wait()
                return self.send()
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            pair = [pool.submit(submit) for _ in range(2)]
            a, b = [future.result() for future in pair]
        self.assertEqual(a[0], 200)
        self.assertEqual(a, b)
        self.assert_charges(1)

    def test_account_scope(self):
        account = Account.objects.create(title="Another buyer")
        Customer.objects.create(account=account, balance=Decimal("10"))
        SellRate.objects.create(account=account, country=self.uk, rate=Decimal("0.030"))
        other = ApiKey.objects.create(account=account, title="Other")
        a, b = self.send(), self.send(key=other)
        self.assertEqual((a[0], b[0]), (200, 200))
        self.assertNotEqual(a, b)
        self.assertEqual(OutboundMessage.objects.count(), 2)

    def test_expiry_and_unkeyed(self):
        first = self.send()
        SendReplay.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertNotEqual(self.send(), first)
        self.assertNotEqual(self.send(None), self.send(None))
        self.assert_charges(4)

    def test_refusals_do_not_claim_key(self):
        for bad in ("", "x" * 65, "bad\tkey"):
            self.assertEqual(self.send(bad)[0], 400)
        with patch("wholesale.api._throttled", return_value=True):
            self.assertEqual(self.send()[0], 429)
        self.assertGreaterEqual(self.send(to="1")[0], 400)
        self.assertFalse(SendReplay.objects.exists())
        self.assertEqual(self.send()[0], 200)

    def test_answer_storage_failure_rolls_back_all_parts_before_retry(self):
        original = SendReplay.save

        def fail_on_answer(row, *args, **kwargs):
            if row.answer:
                raise RuntimeError("synthetic answer write failure")
            return original(row, *args, **kwargs)

        with patch.object(SendReplay, "save", fail_on_answer):
            with self.assertRaisesRegex(RuntimeError, "synthetic answer write failure"):
                self.send(text="x" * 200)
        self.assertFalse(SendReplay.objects.exists())
        self.assert_charges(0)
        self.assertEqual(self.send(text="x" * 200)[0], 200)
        self.assert_charges(2)

    def test_json_field_replays_header_at_length_limit(self):
        token = "k" * 64
        first = self.send(token)
        self.assertEqual(first[0], 200)
        data = {"to": "447700900123", "from": "MyBank", "text": "hello", "idempotency_key": token}
        response = Client().post("/api/wholesale/send/", data, content_type="application/json",
                                 HTTP_X_API_KEY=self.key.key)
        self.assertEqual((response.status_code, response.content), first)
        self.assert_charges(1)

    def test_test_and_live_keys_replay_only_within_their_mode(self):
        sandbox = ApiKey.objects.create(account=self.cust_acc, title="Sandbox", test_mode=True, tps=1000)
        rotated = ApiKey.objects.create(account=self.cust_acc, title="Rotated test", test_mode=True, tps=1000)
        for token, order in (("test-first", [sandbox, self.key]), ("live-first", [self.key, sandbox])):
            with self.subTest(token=token):
                answers = {key.test_mode: self.send(token, key) for key in order}
                self.assertEqual([answer[0] for answer in answers.values()], [200, 200])
                self.assertNotEqual(answers[True], answers[False])
                self.assertEqual(self.send(token, rotated), answers[True])
                self.assertEqual(self.send(token, self.key), answers[False])
                for mode, (_, body) in answers.items():
                    message = OutboundMessage.objects.get(message_id=json.loads(body)["ids"][0])
                    self.assertEqual(message.test, mode)
        self.assertEqual(OutboundMessage.objects.count(), 4)
        self.cust.refresh_from_db()
        self.assertEqual(self.cust.balance, Decimal("9.940"))
