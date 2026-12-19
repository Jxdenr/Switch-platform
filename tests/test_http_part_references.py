"""HTTP multipart references must not collide across requests for one recipient."""
from unittest import mock

from django.test import TestCase

from tests.base import PortalMixin
from tests.test_wholesale import world
from wholesale import api
from wholesale.models import ApiKey, OutboundMessage


class HttpPartReferences(PortalMixin, TestCase):
    def setUp(self):
        super().setUp()
        world(self, balance="100")
        self.key = ApiKey.objects.create(account=self.cust_acc, title="Synthetic", tps=100)
        api._buckets.pop(self.key.pk, None)
        self.addCleanup(api._buckets.pop, self.key.pk, None)

    def test_ten_messages_have_distinct_references_in_records_and_headers(self):
        refs = set()
        with mock.patch("wholesale.api.random") as rng:
            rng.randint.return_value = 255  # force collisions and exercise wraparound
            for i in range(10):
                data = {"to": "447700900123", "from": "Example",
                        "text": ("x" * 200 if i % 2 else "界" * 90)}
                response = self.client.post("/api/wholesale/send/", data, HTTP_X_API_KEY=self.key.key)
                self.assertEqual(response.status_code, 200)
                rows = list(OutboundMessage.objects.filter(
                    message_id__in=response.json()["ids"]).order_by("part_num"))
                self.assertEqual(len(rows), 2)
                ref = rows[0].part_ref
                refs.add(ref)
                for n, row in enumerate(rows, 1):
                    self.assertEqual((row.part_ref, row.part_num, row.part_total), (ref, n, 2))
                    self.assertEqual(bytes(row.payload)[:6], bytes([5, 0, 3, ref, 2, n]))
        self.assertEqual(len(refs), 10)
