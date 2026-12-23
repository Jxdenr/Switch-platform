"""#362: the HTTP send API's messages-per-second limit is kept in each web process's memory
(wholesale.api._buckets). Live runs 3 gunicorn workers, so a key set to N per second really gets up to 3N:
each worker has its own full bucket. The limit must be shared by every process. Fails today: the fixing PR
removes the @expectedFailure line (and may keep or replace the _buckets/monotonic test hooks)."""
import unittest
from unittest import mock

from django.test import TestCase

from tests.base import PortalMixin
from tests.test_wholesale import world


class HttpThrottleSharedByAllWorkers(PortalMixin, TestCase):
    def setUp(self):
        from wholesale import api
        from wholesale.models import ApiKey
        world(self, balance="100")
        self.key = ApiKey.objects.create(account=self.cust_acc, title="live", tps=1)
        api._buckets.pop(self.key.pk, None)
        self.addCleanup(api._buckets.pop, self.key.pk, None)
        clock = mock.patch("wholesale.api.time.monotonic", return_value=1000.0)
        clock.start()
        self.addCleanup(clock.stop)

    def send(self):
        return self.client.post("/api/wholesale/send/", {"to": "447700900123", "from": "MyBank", "text": "hi"},
                                HTTP_X_API_KEY=self.key.key)

    @unittest.expectedFailure  # #362
    def test_second_worker_does_not_get_a_fresh_bucket(self):
        from wholesale import api
        self.assertEqual(self.send().status_code, 200)
        self.assertEqual(self.send().status_code, 429)   # same worker: limit holds
        api._buckets.clear()                              # the next request lands on another worker process
        self.assertEqual(self.send().status_code, 429, "another web process let a 1/s key send again at once")
