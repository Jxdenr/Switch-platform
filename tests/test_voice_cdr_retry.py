"""Synthetic competing FreeSWITCH deliveries. No switch or network required."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from django.db import IntegrityError, connections
from django.test import Client, TransactionTestCase, override_settings

from crm.models import Account, OriginationIp
from tests.base import PortalMixin
from voice.billing import record_call
from voice.models import Call


@override_settings(INGEST_TOKEN="synthetic-cdr")
class ConcurrentCdrTests(PortalMixin, TransactionTestCase):
    def setUp(self):
        supplier = Account.objects.create(title="Synthetic", is_supplier=True, record_sent_back=True)
        OriginationIp.objects.create(account=supplier, title="Test", ip="203.0.113.8")

    @staticmethod
    def post():
        response = Client().post(
            "/ingest/freeswitch/?token=synthetic-cdr",
            {"variables": {"uuid": "duplicate-330", "start_epoch": "1700000000",
                           "destination_number": "447700900123", "sip_network_ip": "203.0.113.8"}},
            content_type="application/json",
        )
        return response.status_code, response.content

    def test_simultaneous_retries_acknowledge_one_record(self):
        ready = Barrier(2, timeout=15)

        def together(**kwargs):
            ready.wait()
            return record_call(**kwargs)

        def deliver():
            try:
                return self.post()
            finally:
                connections.close_all()

        with patch("voice.views.record_call", together), ThreadPoolExecutor(max_workers=2) as pool:
            requests = [pool.submit(deliver) for _ in range(2)]
            self.assertEqual([r.result() for r in requests], [(200, b"ok")] * 2)
        self.assertEqual(Call.objects.filter(uuid="duplicate-330").count(), 1)

    def test_other_integrity_errors_propagate_even_if_a_record_exists(self):
        def unrelated(**kwargs):
            record_call(**kwargs)
            raise IntegrityError("unrelated failure")

        with patch("voice.views.record_call", unrelated), self.assertRaisesRegex(IntegrityError, "unrelated"):
            self.post()
