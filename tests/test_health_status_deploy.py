import json
from unittest.mock import patch

from django.test import RequestFactory, SimpleTestCase

from monitor.views import health_deploy, health_status


class DeployHealthTests(SimpleTestCase):
    def setUp(self):
        self.request = RequestFactory().get("/health/deploy/")
        self.db = self.enterContext(patch("monitor.views.connection"))
        self.executor = self.enterContext(patch("django.db.migrations.executor.MigrationExecutor"))
        self.executor.return_value.migration_plan.return_value = []
        self.components = self.enterContext(patch("monitor.views.engine.components"))
        self.components.return_value = [
            (name, name, True, None)
            for name in ("worker", "smpp", "router", "bindstatus", "alerts", "assistant", "statements")
        ]
        self.queues = self.enterContext(patch("monitor.views.engine.queues", return_value=[]))

    def test_stuck_queue_is_warning_only(self):
        self.queues.return_value = [("queue:forward", "Forward", False, "worker")]
        response = health_deploy(self.request)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content)["warnings"], ["queue:forward"])

    def test_pending_migration_fails(self):
        self.executor.return_value.migration_plan.return_value = [("pending", False)]
        response = health_deploy(self.request)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(json.loads(response.content)["checks"]["migrations"], "pending")

    def test_missing_service_fails(self):
        self.components.return_value = []
        response = health_deploy(self.request)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(json.loads(response.content)["checks"]["worker"], "stopped")

    def test_database_failure_fails(self):
        self.db.cursor.side_effect = RuntimeError("database unavailable")
        self.assertEqual(health_deploy(self.request).status_code, 503)

    def test_status_endpoint_keeps_its_contract(self):
        response = health_status(RequestFactory().get("/health/status/"))
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("warnings", json.loads(response.content))
        self.queues.assert_not_called()
        self.executor.assert_not_called()
