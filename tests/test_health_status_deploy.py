from unittest.mock import patch

from django.test import RequestFactory, SimpleTestCase

from monitor.views import health_status


class DeployHealthTests(SimpleTestCase):
    def test_stuck_queue_fails_health_even_when_services_are_up(self):
        with patch("monitor.views.connection") as db, \
             patch("monitor.views.engine.components", return_value=[("worker", "Worker", True, None)]), \
             patch("monitor.views.engine.queues", return_value=[("queue:forward", "Forward", False, "worker")]):
            response = health_status(RequestFactory().get("/health/status/"))
        self.assertEqual(response.status_code, 503)
        self.assertJSONEqual(response.content, {
            "status": "problem",
            "checks": {"database": "ok", "worker": "ok", "queue:forward": "stuck"},
            "time": __import__("json").loads(response.content)["time"],
        })

    def test_healthy_services_and_queues_pass(self):
        with patch("monitor.views.connection"), \
             patch("monitor.views.engine.components", return_value=[("worker", "Worker", True, None)]), \
             patch("monitor.views.engine.queues", return_value=[("queue:forward", "Forward", True, "worker")]):
            response = health_status(RequestFactory().get("/health/status/"))
        self.assertEqual(response.status_code, 200)
