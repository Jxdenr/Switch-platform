"""#362: the HTTP send API's messages-per-second limit used to live in each web process's memory, so live's
3 gunicorn workers gave a key up to 3x its limit. The bucket is now a database row shared by every process."""
from unittest import mock

from django.db import DatabaseError
from django.db import connections
from django.test import TestCase, TransactionTestCase

from tests.base import PortalMixin
from tests.test_wholesale import world
from wholesale.models import ApiThrottle, OutboundMessage as M


class HttpThrottleSharedByAllWorkers(PortalMixin, TestCase):
    def setUp(self):
        from wholesale.models import ApiKey
        world(self, balance="100")
        self.key = ApiKey.objects.create(account=self.cust_acc, title="live", tps=1)
        clock = mock.patch("wholesale.api.time.monotonic", return_value=1000.0)
        clock.start()
        self.addCleanup(clock.stop)

    def send(self):
        return self.client.post("/api/wholesale/send/", {"to": "447700900123", "from": "MyBank", "text": "hi"},
                                HTTP_X_API_KEY=self.key.key)

    def test_second_worker_does_not_get_a_fresh_bucket(self):
        self.assertEqual(self.send().status_code, 200)
        self.assertEqual(self.send().status_code, 429)   # same worker: limit holds
        # The next request lands on another worker process: the bucket is in the database, so nothing in this
        # process's memory decides it.
        self.assertEqual(self.send().status_code, 429, "another web process let a 1/s key send again at once")
        self.assertEqual(ApiThrottle.objects.filter(key=self.key).count(), 1)

    def test_bucket_refills_with_time(self):
        from wholesale import api
        self.assertEqual(self.send().status_code, 200)
        api.time.monotonic.return_value = 1001.0
        self.assertEqual(self.send().status_code, 200)

    def test_store_failure_is_503_and_nothing_is_sent(self):
        with mock.patch("wholesale.api.ApiThrottle.objects.select_for_update", side_effect=DatabaseError("down")):
            r = self.send()
        self.assertEqual(r.status_code, 503)
        self.assertFalse(M.objects.exists())

    def test_store_failure_with_idempotency_key_releases_the_key(self):
        with mock.patch("wholesale.api.ApiThrottle.objects.select_for_update", side_effect=DatabaseError("down")):
            r = self.client.post("/api/wholesale/send/", {"to": "447700900123", "from": "MyBank", "text": "hi"},
                                 HTTP_X_API_KEY=self.key.key, HTTP_IDEMPOTENCY_KEY="retry-1")
        self.assertEqual(r.status_code, 503)
        r = self.client.post("/api/wholesale/send/", {"to": "447700900123", "from": "MyBank", "text": "hi"},
                             HTTP_X_API_KEY=self.key.key, HTTP_IDEMPOTENCY_KEY="retry-1")
        self.assertEqual(r.status_code, 200)


class ConcurrentCallers(PortalMixin, TransactionTestCase):
    """Separate database connections (like separate gunicorn workers and threads) share one bucket."""

    def setUp(self):
        from wholesale.models import ApiKey
        world(self, balance="100")
        self.key = ApiKey.objects.create(account=self.cust_acc, title="live", tps=2)
        clock = mock.patch("wholesale.api.time.monotonic", return_value=1000.0)
        clock.start()
        self.addCleanup(clock.stop)

    def test_sixteen_callers_one_full_bucket(self):
        from concurrent.futures import ThreadPoolExecutor
        from wholesale import api

        def take(_):
            try:
                return api._throttled(self.key, 2)
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=4) as pool:
            refused = list(pool.map(take, range(16)))
        self.assertEqual(refused.count(False), 1)
