from unittest import mock

from django.test import TestCase, override_settings

from crm.models import HttpEndpoint
from sms.models import Message
from sms import routing
from tests.base import PortalMixin
from tests.test_statements_binds import setup_world


@override_settings(INGEST_TOKEN="synthetic")
class JasminReplayTests(PortalMixin, TestCase):
    def setUp(self):
        super().setUp()
        setup_world(self)
        HttpEndpoint.objects.create(account=self.cli, title="Synthetic", method="POST",
                                    url="https://example.invalid/sms")

    def post_callback(self, mid, connector="one"):
        data = {"from": "Example", "to": "447700900100", "content": "Same text",
                "origin-connector": connector}
        if mid is not None:
            data["id"] = mid
        response = self.client.post("/ingest/jasmin/?token=synthetic", data)
        self.assertEqual((response.status_code, response.content), (200, b"ACK/Jasmin"))

    def test_retry_is_acknowledged_but_forwarded_once(self):
        self.post_callback("first")
        self.post_callback("first")
        with mock.patch("core.environment.outbound_allowed", return_value=True), \
                mock.patch("sms.routing.requests.post", return_value=mock.Mock(status_code=200)) as send:
            for message in Message.objects.filter(status=Message.RECEIVED):
                routing.forward(message)
            send.assert_called_once()
        self.post_callback("first")
        self.assertEqual(Message.objects.count(), 1)
        self.assertEqual(Message.objects.get().status, Message.FORWARDED)

    def test_different_ids_or_connectors_are_independent(self):
        self.post_callback("first")
        self.post_callback("second")
        self.post_callback("first", "two")
        self.assertEqual(Message.objects.filter(status=Message.RECEIVED).count(), 3)

    def test_missing_ids_do_not_collapse_identical_messages(self):
        self.post_callback(None)
        self.post_callback(None)
        self.assertEqual(Message.objects.count(), 2)
